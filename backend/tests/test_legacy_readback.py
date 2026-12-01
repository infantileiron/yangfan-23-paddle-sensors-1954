"""旧结论回读与旧交接单在更正后仍保持可用的回归测试。"""
from sqlalchemy import select

from src.config.settings import Session
from src.models.run import Run
from tests.worker_sync import drain
from tests.test_corrections import _blind_sample, _correction_body, _succeeded_run


def test_signed_handoff_remains_readable_after_supersede(client, analyst_headers, reviewer_headers):
    run = _succeeded_run(client, analyst_headers)
    samples = [row["sample_id"] for row in run["result"]["recipe"]["rows"]]
    review = client.post(
        f"/api/runs/{run['id']}/review",
        json={"decision": "approve", "samples": samples, "note": "更正前已完整签发。"},
        headers=reviewer_headers,
    )
    assert review.status_code == 201, review.text

    # 旧交接单在更正前可下载
    before = client.get(f"/api/runs/{run['id']}/handoff.csv", headers=reviewer_headers)
    assert before.status_code == 200

    # 更正受理并完成重验，旧单被取代
    blind = _blind_sample(client, analyst_headers)
    correction = client.post("/api/corrections", json=_correction_body(run["id"], blind),
                             headers=analyst_headers).json()
    drain()

    old = client.get(f"/api/runs/{run['id']}", headers=analyst_headers).json()
    assert old["is_current"] is False
    # 旧结论、旧签发记录原样回读
    assert old["review"] is not None and old["review"]["decision"] == "approve"
    handoff = client.get(f"/api/runs/{run['id']}/handoff.csv", headers=reviewer_headers)
    assert handoff.status_code == 200 and "reviewer" in handoff.text

    # 领域接口明确标记为被取代
    recipe = client.get(f"/api/domain/rig-refit/{run['id']}", headers=analyst_headers).json()
    assert recipe["release"] == "已被更正新版本取代"

    # 新单尚未签发时不是已签发状态，但可正常读取换线单
    latest_recipe = client.get(f"/api/domain/rig-refit/{correction['new_run_id']}",
                               headers=analyst_headers).json()
    assert latest_recipe["is_current"] is True
    assert latest_recipe["release"] in {"待签", "维持全采"}

    with Session() as db:
        lineage = db.scalars(select(Run).where(Run.lineage_id == run["lineage_id"])
                             .order_by(Run.lineage_version)).all()
        assert [r.lineage_version for r in lineage] == [1, 2]
        assert lineage[0].is_current is False and lineage[1].is_current is True
