from enum import Enum


class Role(str, Enum):
    ANALYST = "analyst"
    REVIEWER = "reviewer"
    VIEWER = "viewer"


class Stage(str, Enum):
    QUEUED = "queued"
    RUNNING = "running"
    SUCCEEDED = "succeeded"
    FAILED = "failed"


class Decision(str, Enum):
    APPROVE = "approve"
    HOLD = "hold"


class RunMode(str, Enum):
    FULL = "full"            # 完整重选通道并拟合
    REVALIDATION = "revalidation"  # 沿用建模版本的通道组合重验


class CorrectionScope(str, Enum):
    BLIND_ONLY = "blind_only"  # 更正仅涉及盲测批
    MODELING = "modeling"      # 更正涉及建模批


class CorrectionResult(str, Enum):
    ACCEPTED = "accepted"  # 受理并生成新版本计算单
    EXISTING = "existing"  # 同一份更正重试，沿用既有计算单
    REQUEUED = "requeued"  # 既有重验单失败，重新入队
