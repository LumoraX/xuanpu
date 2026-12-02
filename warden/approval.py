"""L0 内核切流的人工批准（红线 7：内核改动要人工审批与蓝绿）。

候选版本由「平台提交、内核提交、迁移号」三者唯一确定，取其 SHA-256 作为候选摘要。
批准人必须针对这个摘要签字；切流的唯一出口 ``KernelReleaseLedger.promote`` 先核对批准，
缺少批准或摘要对不上一律拒绝，账本不动。回退到已验证节点不需要批准。
"""

from __future__ import annotations

import hashlib
from datetime import datetime  # noqa: TC003 —— pydantic 运行期要解析字段类型
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field, StringConstraints


def candidate_digest(platform_commit: str, kernel_commit: str, migration_version: int) -> str:
    """计算候选版本摘要：平台提交、内核提交、迁移号逐行拼接后的 SHA-256 十六进制串。"""
    raw = f"{platform_commit}\n{kernel_commit}\n{migration_version}"
    return hashlib.sha256(raw.encode()).hexdigest()


class HumanApproval(BaseModel):
    """一次针对具体候选版本的人工批准。"""

    model_config = ConfigDict(frozen=True, extra="forbid")
    approver: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]
    candidate_digest: str = Field(pattern=r"^[0-9a-f]{64}$")
    approved_at: datetime
    note: str = ""


class ApprovalError(RuntimeError):
    """缺少人工批准，或批准与候选版本对不上。"""


def verify_approval(
    approval: HumanApproval | None,
    *,
    platform_commit: str,
    kernel_commit: str,
    migration_version: int,
) -> HumanApproval:
    """核对批准是否存在且与候选版本摘要一致；不通过时抛 ``ApprovalError``。"""
    if approval is None:
        raise ApprovalError("内核切流需要人工批准")
    expected = candidate_digest(platform_commit, kernel_commit, migration_version)
    if approval.candidate_digest != expected:
        raise ApprovalError("批准与候选版本对不上")
    return approval
