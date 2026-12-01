"""激光尺复标后的挠度更正受理与版本化重验。"""
import json
import hashlib

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from src.business.sensors import SENSORS
from src.config.settings import Session, redis
from src.constants.workflow import CorrectionResult, CorrectionScope, RunMode, Stage
from src.models.correction import Correction
from src.models.dataset import Dataset
from src.models.run import Run
from src.schemas.resources import correction_view
from src.services import datasets, runs
from src.services.audit import record

WAKE_KEY = "workbench:wake"
PORT_TO_INDEX = {sensor.port: index for index, sensor in enumerate(SENSORS)}


def _digest_items(items):
    payload = json.dumps(items, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return hashlib.sha256(payload.encode()).hexdigest()


def chosen_channels(run):
    """从计算单结果中还原建模版本确定的候选通道索引。"""
    rows = run.result["recipe"]["rows"]
    ports = [row["sample_id"] for row in rows if row["candidate"]]
    return [PORT_TO_INDEX[port] for port in ports]


def latest_succeeded_model(db, lineage_id):
    """版本链上最近一个已有结论的计算单，用于沿用其建模版本的通道组合。"""
    return db.scalar(
        select(Run).where(
            Run.lineage_id == lineage_id,
            Run.status == Stage.SUCCEEDED.value,
            Run.result.is_not(None),
        ).order_by(Run.lineage_version.desc()).limit(1)
    )


def _wake(run_id):
    try:
        with redis.pipeline() as commands:
            commands.lpush(WAKE_KEY, run_id)
            commands.ltrim(WAKE_KEY, 0, 99)
            commands.execute()
    except Exception:
        # Redis 不可用时 worker 仍会轮询数据库，不阻断受理
        pass


def submit_correction(body, actor):
    with Session.begin() as db:
        requested = runs.require(db, body.run_id)
        # 若锚定的是已被取代的旧单，自动落到该版本链当前版本（最新数据与结论）
        origin = db.scalar(
            select(Run).where(Run.lineage_id == requested.lineage_id, Run.is_current.is_(True))
        ) or requested
        dataset = db.get(Dataset, origin.dataset_id)
        rows_by_sample = {row["sample_id"]: row for row in dataset.rows}

        # 规则 1：混入不属于原批的编号，整份退回（不落地、不出单）
        foreign = [item.sample_id for item in body.items if item.sample_id not in rows_by_sample]
        if foreign:
            raise HTTPException(422, f"更正测次不属于原批，整份退回：{', '.join(foreign)}")

        items = [{"sample_id": item.sample_id, "laser_flex": item.laser_flex} for item in body.items]
        items_key = _digest_items(items)

        # 规则 8：同一份更正重试幂等，不新增计算单（按版本链 + 内容哈希识别）
        duplicate = db.scalar(
            select(Correction)
            .join(Run, Run.id == Correction.run_id)
            .where(Run.lineage_id == origin.lineage_id, Correction.items_key == items_key)
        )
        if duplicate is not None:
            latest = db.get(Run, duplicate.new_run_id)
            outcome = CorrectionResult.EXISTING.value
            if latest is not None and latest.status == Stage.FAILED.value:
                # 重验失败后的同份重试：重新入队原单，仍不新增计算单
                latest.status = Stage.QUEUED.value
                latest.error = None
                latest.attempts = 0
                latest.lease = None
                latest.started_at = None
                latest.finished_at = None
                record(db, actor, "correction_requeued", latest.id)
                outcome = CorrectionResult.REQUEUED.value
                _wake(latest.id)
            return correction_view(duplicate, outcome)

        # 规则 2：按测次所在批的分组决定重验路径
        corrected_lots = {rows_by_sample[item["sample_id"]]["lot"] for item in items}
        lot_splits = {rows_by_sample[sample]["lot"]: rows_by_sample[sample]["split"] for sample in rows_by_sample}
        touches_modeling = any(lot_splits[lot] == "建模" for lot in corrected_lots)
        scope = CorrectionScope.MODELING.value if touches_modeling else CorrectionScope.BLIND_ONLY.value

        # 生成更正后的数据版本（新数据集，旧版本保留以供旧结论回读）
        corrected_rows = [dict(row) for row in dataset.rows]
        flex_by_sample = {item["sample_id"]: item["laser_flex"] for item in items}
        for row in corrected_rows:
            if row["sample_id"] in flex_by_sample:
                row["laser_flex"] = flex_by_sample[row["sample_id"]]
        new_dataset, _ = datasets.save_in(
            db, f"{dataset.name}｜挠度更正", corrected_rows, actor, audit=True
        )

        # 规则 5：同版本链上挂新版本；旧单保留可读，当前指针切到新单（规则 6）
        lineage_id = origin.lineage_id
        next_version = db.scalar(
            select(Run.lineage_version).where(Run.lineage_id == lineage_id)
            .order_by(Run.lineage_version.desc()).limit(1)
        ) + 1
        db.execute(
            Run.__table__.update().where(Run.lineage_id == lineage_id, Run.is_current.is_(True))
            .values(is_current=False)
        )

        if touches_modeling:
            # 涉及建模批：重新选通道并完整拟合
            mode = RunMode.FULL.value
            fixed_channels = None
        else:
            # 仅盲测批：沿用对应建模版本的模型（候选通道组合）重验。
            # 当前版本仍在重验时，回退到链上最近一个已成功版本的模型。
            model_run = origin if origin.result is not None else latest_succeeded_model(db, lineage_id)
            if model_run is None:
                raise HTTPException(409, "版本链上尚无可沿用的建模版本，请等待首版重验完成或按建模批更正处理。")
            mode = RunMode.REVALIDATION.value
            fixed_channels = chosen_channels(model_run)

        new_run = Run(
            dataset_id=new_dataset.id,
            label=f"{origin.label}｜挠度更正 v{next_version}",
            parameter=origin.parameter,
            actor=actor,
            status=Stage.QUEUED.value,
            lineage_id=lineage_id,
            lineage_version=next_version,
            is_current=True,
            mode=mode,
            fixed_channels=fixed_channels,
        )
        db.add(new_run)
        db.flush()

        correction = Correction(
            run_id=origin.id,
            dataset_id=new_dataset.id,
            new_run_id=new_run.id,
            scope=scope,
            items=items,
            items_key=items_key,
            note=body.note,
            actor=actor,
        )
        db.add(correction)
        try:
            db.flush()
        except IntegrityError as exc:
            raise HTTPException(409, "同一份挠度更正正在受理，请勿重复提交。") from exc
        record(db, actor, "correction_accepted", correction.id)
        record(db, actor, "run_queued", new_run.id)
        response = correction_view(correction, CorrectionResult.ACCEPTED.value)
        wake_id = new_run.id
    _wake(wake_id)
    return response


def list_corrections():
    with Session() as db:
        items = db.scalars(select(Correction).order_by(Correction.accepted_at.desc(), Correction.id.desc()))
        return [correction_view(item) for item in items]
