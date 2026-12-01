from datetime import datetime

from sqlalchemy import JSON, ForeignKey, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from src.models.base import Base, new_id, utcnow


class Correction(Base):
    """激光尺复标后的挠度更正单。

    一份更正锚定一条计算单（run_id），按测次号补交激光挠度。
    受理后生成新版本计算单；同内容重试幂等，不新增计算单。
    """

    __tablename__ = "corrections"
    __table_args__ = (UniqueConstraint("run_id", "items_key", name="one_correction_per_content"),)
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    run_id: Mapped[str] = mapped_column(ForeignKey("runs.id"), index=True)
    dataset_id: Mapped[str] = mapped_column(ForeignKey("datasets.id"), index=True)
    new_run_id: Mapped[str | None] = mapped_column(ForeignKey("runs.id"), nullable=True)
    scope: Mapped[str] = mapped_column(String(20))
    items: Mapped[list] = mapped_column(JSON)
    items_key: Mapped[str] = mapped_column(String(64), index=True)
    note: Mapped[str] = mapped_column(Text)
    actor: Mapped[str] = mapped_column(String(160))
    accepted_at: Mapped[datetime] = mapped_column(default=utcnow)
