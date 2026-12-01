"""Schema bootstrap for a fresh Compose volume, with additive column upgrades."""
from sqlalchemy import inspect, text

from src.models.account import Account
from src.models.audit import Event
from src.models.correction import Correction
from src.models.dataset import Dataset
from src.models.review import Review
from src.models.run import Run

SCHEMA = (Account, Dataset, Run, Review, Event, Correction)

# 已有部署卷上的增量补列定义：列名 -> 建列 DDL 片段
RUN_ADDED_COLUMNS = {
    "lineage_id": "VARCHAR(36)",
    "lineage_version": "INTEGER DEFAULT 1",
    "is_current": "BOOLEAN DEFAULT TRUE",
    "mode": "VARCHAR(20) DEFAULT 'full'",
    "fixed_channels": "JSON",
}


def _upgrade_run_columns(engine):
    inspector = inspect(engine)
    if "runs" not in inspector.get_table_names():
        return
    existing = {column["name"] for column in inspector.get_columns("runs")}
    dialect = engine.dialect.name
    json_type = "JSON" if dialect != "sqlite" else "JSON"
    with engine.begin() as connection:
        for name, ddl_type in RUN_ADDED_COLUMNS.items():
            if name in existing:
                continue
            column_type = json_type if ddl_type == "JSON" else ddl_type
            connection.execute(text(f"ALTER TABLE runs ADD COLUMN {name} {column_type}"))
        # 老数据回填：历史计算单各自成链、均为当前版本、完整拟合
        connection.execute(text(
            "UPDATE runs SET lineage_id = id, lineage_version = 1, is_current = TRUE, mode = 'full' "
            "WHERE lineage_id IS NULL"
        ))


def migrate(engine):
    tables = [model.__table__ for model in SCHEMA]
    Account.metadata.create_all(engine, tables=tables)
    _upgrade_run_columns(engine)
