from sqlalchemy import select

from src.config.settings import Session
from src.constants.workflow import Stage
from src.models.correction import Correction
from src.models.run import Run
from tests.conftest import unique_label
from tests.worker_sync import drain


def _queue_run(client, headers, parameter=20):
    body = {"dataset_id": client.dataset_id, "label": unique_label("run"), "parameter": parameter}
    response = client.post("/api/runs", json=body, headers=headers)
    assert response.status_code == 202, response.text
    return response.json()["id"]


def _succeeded_run(client, headers):
    run_id = _queue_run(client, headers)
    drain()
    detail = client.get(f"/api/runs/{run_id}", headers=headers).json()
    assert detail["status"] == Stage.SUCCEEDED.value, detail
    assert detail["is_current"] is True
    assert detail["lineage_id"] == run_id
    assert detail["lineage_version"] == 1
    return detail


def _blind_sample(client, headers):
    dataset = client.get(f"/api/datasets/{client.dataset_id}", headers=headers).json()
    return next(row["sample_id"] for row in dataset["rows"] if row["split"] == "盲测")


def _modeling_sample(client, headers):
    dataset = client.get(f"/api/datasets/{client.dataset_id}", headers=headers).json()
    return next(row["sample_id"] for row in dataset["rows"] if row["split"] == "建模")


def _correction_body(run_id, sample_id, flex=12.0):
    return {"run_id": run_id, "items": [{"sample_id": sample_id, "laser_flex": flex}],
            "note": "激光尺复标后补交挠度更正。"}


# 规则 1：混入不属于原批的编号，整份退回
def test_foreign_sample_rejects_whole_correction(client, analyst_headers):
    run = _succeeded_run(client, analyst_headers)
    blind = _blind_sample(client, analyst_headers)
    body = {
        "run_id": run["id"],
        "items": [
            {"sample_id": blind, "laser_flex": 11.0},
            {"sample_id": "LW-99-99", "laser_flex": 11.0},
        ],
        "note": "夹带外批编号的整份更正。",
    }
    response = client.post("/api/corrections", json=body, headers=analyst_headers)
    assert response.status_code == 422
    assert "整份退回" in response.json()["detail"]
    with Session() as db:
        assert db.scalar(select(Correction)) is None
        runs = db.scalars(select(Run).where(Run.lineage_id == run["lineage_id"])).all()
        assert len(runs) == 1  # 没有产生任何新版本计算单


# 规则 2a：只改盲测批 -> revalidation，沿用原模型版本的通道组合
def test_blind_only_correction_revalidates_with_fixed_channels(client, analyst_headers):
    run = _succeeded_run(client, analyst_headers)
    chosen_before = [r["sample_id"] for r in run["result"]["recipe"]["rows"] if r["candidate"]]
    blind = _blind_sample(client, analyst_headers)

    response = client.post("/api/corrections", json=_correction_body(run["id"], blind), headers=analyst_headers)
    assert response.status_code == 202, response.text
    payload = response.json()
    assert payload["outcome"] == "accepted"
    assert payload["scope"] == "blind_only"

    new_run_id = payload["new_run_id"]
    # 重算未完成即可受理期间，新版本处于排队态
    pending = client.get(f"/api/runs/{new_run_id}", headers=analyst_headers).json()
    assert pending["status"] == Stage.QUEUED.value

    drain()
    new_run = client.get(f"/api/runs/{new_run_id}", headers=analyst_headers).json()
    assert new_run["status"] == Stage.SUCCEEDED.value
    assert new_run["mode"] == "revalidation"
    assert new_run["lineage_id"] == run["lineage_id"]
    assert new_run["lineage_version"] == 2
    assert new_run["is_current"] is True
    chosen_after = [r["sample_id"] for r in new_run["result"]["recipe"]["rows"] if r["candidate"]]
    assert chosen_after == chosen_before  # 通道组合原样沿用，未重新选通道

    old = client.get(f"/api/runs/{run['id']}", headers=analyst_headers).json()
    assert old["is_current"] is False  # 规则 6：只认最新一版
    # 规则 3：旧结论照原单回读，旧产物仍可导出
    assert old["status"] == Stage.SUCCEEDED.value and old["result"] is not None
    csv_resp = client.get(f"/api/runs/{run['id']}/csv", headers=analyst_headers)
    assert csv_resp.status_code == 200


# 规则 2b：更正涉及建模批 -> full，重新选通道并拟合
def test_modeling_correction_refits_channels(client, analyst_headers):
    run = _succeeded_run(client, analyst_headers)
    modeling = _modeling_sample(client, analyst_headers)
    response = client.post("/api/corrections", json=_correction_body(run["id"], modeling), headers=analyst_headers)
    assert response.status_code == 202, response.text
    payload = response.json()
    assert payload["scope"] == "modeling"
    drain()
    new_run = client.get(f"/api/runs/{payload['new_run_id']}", headers=analyst_headers).json()
    assert new_run["status"] == Stage.SUCCEEDED.value
    assert new_run["mode"] == "full"
    assert new_run["fixed_channels"] is None
    assert new_run["lineage_version"] == 2 and new_run["is_current"] is True


# 规则 4：更正受理后受影响计算单暂停签发；其他单照常
def test_suspension_blocks_lineage_but_not_other_runs(client, analyst_headers, reviewer_headers):
    affected = _succeeded_run(client, analyst_headers)
    unaffected = _succeeded_run(client, analyst_headers)
    blind = _blind_sample(client, analyst_headers)
    client.post("/api/corrections", json=_correction_body(affected["id"], blind), headers=analyst_headers)

    review_body = {"decision": "approve", "samples": ["A1", "A2"], "note": "尝试在暂停期签发。"}
    blocked = client.post(f"/api/runs/{affected['id']}/review", json=review_body, headers=reviewer_headers)
    assert blocked.status_code == 409
    assert "暂停签发" in blocked.json()["detail"] or "取代" in blocked.json()["detail"]

    # 另一条版本链不受影响，照常签发
    ok = client.post(f"/api/runs/{unaffected['id']}/review", json=review_body, headers=reviewer_headers)
    assert ok.status_code == 201, ok.text


# 规则 5 + 6：重算没完也能再收更正；乱序只认最新一版
def test_multiple_corrections_while_pending_keep_only_latest_current(client, analyst_headers):
    run = _succeeded_run(client, analyst_headers)
    dataset = client.get(f"/api/datasets/{client.dataset_id}", headers=analyst_headers).json()
    blind_samples = [row["sample_id"] for row in dataset["rows"] if row["split"] == "盲测"][:2]

    first = client.post("/api/corrections", json=_correction_body(run["id"], blind_samples[0]),
                        headers=analyst_headers).json()
    # 第一次重算尚未 drain，立即再收第二份更正
    second = client.post("/api/corrections", json=_correction_body(run["id"], blind_samples[1], 13.0),
                         headers=analyst_headers).json()
    assert first["new_run_id"] != second["new_run_id"]
    drain()

    with Session() as db:
        lineage = db.scalars(select(Run).where(Run.lineage_id == run["lineage_id"])
                             .order_by(Run.lineage_version)).all()
        assert [r.lineage_version for r in lineage] == [1, 2, 3]
        currents = [r for r in lineage if r.is_current]
        assert len(currents) == 1 and currents[0].id == second["new_run_id"]


# 规则 7：验过现行误差线才恢复签发（最新版本成功后可签）
def test_signing_resumes_after_latest_revalidation(client, analyst_headers, reviewer_headers):
    run = _succeeded_run(client, analyst_headers)
    blind = _blind_sample(client, analyst_headers)
    correction = client.post("/api/corrections", json=_correction_body(run["id"], blind),
                             headers=analyst_headers).json()
    drain()
    latest_id = correction["new_run_id"]
    review_body = {"decision": "approve", "samples": ["A1", "A2"], "note": "重验过线后恢复签发。"}
    response = client.post(f"/api/runs/{latest_id}/review", json=review_body, headers=reviewer_headers)
    assert response.status_code == 201, response.text

    # 旧版本仍永久不可签发
    stale = client.post(f"/api/runs/{run['id']}/review",
                        json={"decision": "approve", "samples": ["A1"], "note": "旧单试图补签。"},
                        headers=reviewer_headers)
    assert stale.status_code == 409 and "取代" in stale.json()["detail"]


# 规则 8：同一份更正重试不新增计算单；失败单重试则重新入队
def test_identical_correction_is_idempotent(client, analyst_headers):
    run = _succeeded_run(client, analyst_headers)
    blind = _blind_sample(client, analyst_headers)
    body = _correction_body(run["id"], blind)
    first = client.post("/api/corrections", json=body, headers=analyst_headers).json()
    drain()
    second = client.post("/api/corrections", json=body, headers=analyst_headers).json()
    assert second["outcome"] == "existing"
    assert second["id"] == first["id"] and second["new_run_id"] == first["new_run_id"]
    with Session() as db:
        corrections = db.scalars(select(Correction).where(Correction.run_id == run["id"])).all()
        assert len(corrections) == 1
        assert len(db.scalars(select(Run).where(Run.lineage_id == run["lineage_id"])).all()) == 2


def test_failed_revalidation_requeues_without_new_run(client, analyst_headers, monkeypatch):
    run = _succeeded_run(client, analyst_headers)
    blind = _blind_sample(client, analyst_headers)
    correction = client.post("/api/corrections", json=_correction_body(run["id"], blind),
                             headers=analyst_headers).json()
    new_run_id = correction["new_run_id"]

    # 让重验第一次失败
    import src.services.executor as executor_module
    from src.business import algorithm

    def boom(rows, channels):
        raise ValueError("模拟重验失败：盲测批不足。")

    monkeypatch.setattr(executor_module, "revalidate", boom)
    # MAX_ATTEMPTS=3，排空到失败终态
    for _ in range(4):
        drain()
    failed = client.get(f"/api/runs/{new_run_id}", headers=analyst_headers).json()
    assert failed["status"] == Stage.FAILED.value
    monkeypatch.undo()

    # 同份更正重试：不新增计算单，原单重新入队
    retry = client.post("/api/corrections", json=_correction_body(run["id"], blind),
                        headers=analyst_headers).json()
    assert retry["outcome"] == "requeued"
    assert retry["new_run_id"] == new_run_id
    queued = client.get(f"/api/runs/{new_run_id}", headers=analyst_headers).json()
    assert queued["status"] == Stage.QUEUED.value and queued["attempts"] == 0

    drain()
    recovered = client.get(f"/api/runs/{new_run_id}", headers=analyst_headers).json()
    assert recovered["status"] == Stage.SUCCEEDED.value
    with Session() as db:
        assert len(db.scalars(select(Run).where(Run.lineage_id == run["lineage_id"])).all()) == 2


def test_failed_current_run_keeps_lineage_suspended(client, analyst_headers, reviewer_headers, monkeypatch):
    run = _succeeded_run(client, analyst_headers)
    blind = _blind_sample(client, analyst_headers)
    correction = client.post("/api/corrections", json=_correction_body(run["id"], blind),
                             headers=analyst_headers).json()
    import src.services.executor as executor_module
    monkeypatch.setattr(executor_module, "revalidate", lambda rows, channels: (_ for _ in ()).throw(
        ValueError("模拟重验失败。")))
    for _ in range(4):
        drain()
    monkeypatch.undo()

    # 最新版本停在 failed：整条链仍暂停签发
    blocked = client.post(f"/api/runs/{correction['new_run_id']}/review",
                          json={"decision": "approve", "samples": ["A1"], "note": "失败态试图签发。"},
                          headers=reviewer_headers)
    assert blocked.status_code == 409 and "暂停签发" in blocked.json()["detail"]


def test_correction_requires_analyst_role(client, reviewer_headers):
    response = client.post("/api/corrections",
                           json={"run_id": "x" * 36, "items": [{"sample_id": "a", "laser_flex": 1.0}],
                                 "note": "权限测试。"},
                           headers=reviewer_headers)
    assert response.status_code == 403


def test_correction_value_range_enforced(client, analyst_headers):
    run = _succeeded_run(client, analyst_headers)
    blind = _blind_sample(client, analyst_headers)
    response = client.post("/api/corrections",
                           json={"run_id": run["id"],
                                 "items": [{"sample_id": blind, "laser_flex": 99.0}],
                                 "note": "超量程的挠度值。"},
                           headers=analyst_headers)
    assert response.status_code == 422


def test_audit_trail_records_correction_lifecycle(client, analyst_headers):
    run = _succeeded_run(client, analyst_headers)
    blind = _blind_sample(client, analyst_headers)
    client.post("/api/corrections", json=_correction_body(run["id"], blind), headers=analyst_headers)
    drain()
    events = client.get("/api/audit", headers=analyst_headers).json()
    actions = {event["action"] for event in events}
    assert "correction_accepted" in actions
    assert "run_queued" in actions
    assert "run_succeeded" in actions


def test_corrections_listing(client, analyst_headers):
    run = _succeeded_run(client, analyst_headers)
    blind = _blind_sample(client, analyst_headers)
    client.post("/api/corrections", json=_correction_body(run["id"], blind), headers=analyst_headers)
    listing = client.get("/api/corrections", headers=analyst_headers)
    assert listing.status_code == 200
    assert len(listing.json()) >= 1
    assert listing.json()[0]["items"][0]["sample_id"] == blind


def test_consecutive_blind_corrections_keep_original_channels(client, analyst_headers):
    run = _succeeded_run(client, analyst_headers)
    chosen_ports = [r["sample_id"] for r in run["result"]["recipe"]["rows"] if r["candidate"]]
    dataset = client.get(f"/api/datasets/{client.dataset_id}", headers=analyst_headers).json()
    blind_samples = [row["sample_id"] for row in dataset["rows"] if row["split"] == "盲测"][:3]

    current_id = run["id"]
    for index, sample in enumerate(blind_samples, start=2):
        payload = client.post("/api/corrections",
                              json=_correction_body(current_id, sample, 10.0 + index),
                              headers=analyst_headers).json()
        assert payload["scope"] == "blind_only"
        current_id = payload["new_run_id"]
        # 全程不 drain，模拟重算未完成即连续受理
    drain()

    with Session() as db:
        lineage = db.scalars(select(Run).where(Run.lineage_id == run["lineage_id"])
                             .order_by(Run.lineage_version)).all()
        assert [r.lineage_version for r in lineage] == [1, 2, 3, 4]
        assert [r.mode for r in lineage[1:]] == ["revalidation", "revalidation", "revalidation"]
        latest = db.get(Run, current_id)
        assert latest.is_current is True and latest.status == Stage.SUCCEEDED.value
    latest_view = client.get(f"/api/runs/{current_id}", headers=analyst_headers).json()
    latest_ports = [r["sample_id"] for r in latest_view["result"]["recipe"]["rows"] if r["candidate"]]
    assert latest_ports == chosen_ports


def test_correction_on_superseded_run_anchors_to_current(client, analyst_headers):
    run = _succeeded_run(client, analyst_headers)
    dataset = client.get(f"/api/datasets/{client.dataset_id}", headers=analyst_headers).json()
    blind_samples = [row["sample_id"] for row in dataset["rows"] if row["split"] == "盲测"][:2]

    first = client.post("/api/corrections", json=_correction_body(run["id"], blind_samples[0]),
                        headers=analyst_headers).json()
    drain()
    # 用旧 run_id 再提更正：应锚定当前版本（v2），生成 v3 而非另起一条链
    second = client.post("/api/corrections",
                         json=_correction_body(run["id"], blind_samples[1], 14.0),
                         headers=analyst_headers).json()
    drain()
    assert second["run_id"] == first["new_run_id"]
    with Session() as db:
        lineage = db.scalars(select(Run).where(Run.lineage_id == run["lineage_id"])
                             .order_by(Run.lineage_version)).all()
        assert [r.lineage_version for r in lineage] == [1, 2, 3]
        assert lineage[-1].is_current is True
