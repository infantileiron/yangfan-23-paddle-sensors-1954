from fastapi import APIRouter, HTTPException

from src.config.settings import Session
from src.constants.workflow import Decision, Stage
from src.models.run import Run
from src.services.reviews import lookup
from src.services.runs import require
from sqlalchemy import select

router = APIRouter()


@router.get("/domain/rig-refit/{run_id}", summary="读取台架换线单、盲测证据和签发状态")
def read_recipe(run_id: str):
    with Session() as db:
        run = require(db, run_id)
        if run.status != Stage.SUCCEEDED.value or run.result is None:
            raise HTTPException(409, "计算成功后才能读取台架换线单。")
        plan = run.result["recipe"]
        review = lookup(db, run_id)
        reviewed = review.samples if review and review.decision == Decision.APPROVE.value else []
        all_channels = {row["sample_id"] for row in plan["rows"]}
        if not plan["admissible"]:
            release = "维持全采"
        elif review is None:
            release = "待签"
        elif review.decision != Decision.APPROVE.value:
            release = "复核退回"
        elif set(reviewed) != all_channels:
            release = "签发未覆盖全通道"
        else:
            release = "签发完整"
        # 挠度更正版本链状态（旧结论保留回读，但暂停或取代后不能再签发）
        superseded = not run.is_current
        pending_current = db.scalar(
            select(Run.id).where(
                Run.lineage_id == run.lineage_id,
                Run.is_current.is_(True),
                Run.status.in_([Stage.QUEUED.value, Stage.RUNNING.value, Stage.FAILED.value]),
            )
        )
        if superseded:
            release = "已被更正新版本取代"
        elif pending_current is not None and review is None:
            release = "更正重验中，暂停签发"
        elif pending_current is not None:
            release = f"{release}（更正重验中，暂停再签发）"
        return {
            "run_id": run.id, "release": release, "budget_seconds": run.parameter,
            "lineage_id": run.lineage_id, "lineage_version": run.lineage_version,
            "is_current": run.is_current, "mode": run.mode,
            **plan, "reviewed_channels": reviewed,
        }
