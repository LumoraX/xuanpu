"""L0 内核切流的人工批准（红线 7：内核改动要人工审批与蓝绿；ADR 0038）。

候选版本由「平台提交、内核提交、迁移号」及可选的「随版评测报告 SHA-256」唯一确定，取其 SHA-256
作为候选摘要。批准人必须针对这个摘要签字；切流的唯一出口 ``KernelReleaseLedger.promote`` 先核对
批准与评测报告文件完整性，缺少批准、摘要对不上或报告被篡改一律拒绝，账本不动。回退到已验证节点不
需要批准。
"""

from __future__ import annotations

import hashlib
import re
from datetime import datetime  # noqa: TC003 —— pydantic 运行期要解析字段类型
from typing import TYPE_CHECKING, Annotated

from pydantic import BaseModel, ConfigDict, Field, StringConstraints

if TYPE_CHECKING:
    from pathlib import Path

_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")


def candidate_digest(
    platform_commit: str,
    kernel_commit: str,
    migration_version: int,
    *,
    report_sha256: str | None = None,
) -> str:
    """计算候选版本摘要：平台提交、内核提交、迁移号（及可选报告摘要）逐行拼接后的 SHA-256。

    ``report_sha256`` 为 ``None`` 时与旧三元组摘要逐字节兼容；提供时将其一并纳入摘要，防止重跑或篡改
    随版评测报告后仍复用旧批准。
    """
    parts = [platform_commit, kernel_commit, str(migration_version)]
    if report_sha256 is not None:
        if not _SHA256_RE.match(report_sha256):
            raise ApprovalError("评测报告摘要格式非法，须为 64 位小写十六进制 SHA-256")
        parts.append(report_sha256)
    return hashlib.sha256("\n".join(parts).encode("utf-8")).hexdigest()


class HumanApproval(BaseModel):
    """一次针对具体候选版本的人工批准。"""

    model_config = ConfigDict(frozen=True, extra="forbid")
    approver: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]
    candidate_digest: str = Field(pattern=r"^[0-9a-f]{64}$")
    approved_at: datetime
    note: str = ""
    report_sha256: str | None = Field(default=None, pattern=r"^[0-9a-f]{64}$")


class ApprovalError(RuntimeError):
    """缺少人工批准、批准与候选版本对不上，或随版评测报告被篡改。"""


def verify_report_file(report_path: Path, expected_sha256: str) -> None:
    """核对落盘的随版评测报告文件与预期 SHA-256 一致；缺失或被篡改时抛 ``ApprovalError``。"""
    if not _SHA256_RE.match(expected_sha256):
        raise ApprovalError("评测报告预期摘要格式非法")
    if not report_path.is_file():
        raise ApprovalError(f"随版评测报告文件不存在：{report_path}")
    actual = hashlib.sha256(report_path.read_bytes()).hexdigest()
    if actual != expected_sha256:
        raise ApprovalError("随版评测报告内容已被篡改，摘要与批准记录不匹配")


def verify_approval(
    approval: HumanApproval | None,
    *,
    platform_commit: str,
    kernel_commit: str,
    migration_version: int,
    report_sha256: str | None = None,
) -> HumanApproval:
    """核对批准是否存在且与候选版本（及可选评测报告摘要）一致；不通过时抛 ``ApprovalError``。"""
    if approval is None:
        raise ApprovalError("内核切流需要人工批准")
    if report_sha256 is not None and approval.report_sha256 is not None:
        if approval.report_sha256 != report_sha256:
            raise ApprovalError("批准绑定的评测报告摘要与当前报告不符")
    expected = candidate_digest(
        platform_commit,
        kernel_commit,
        migration_version,
        report_sha256=report_sha256,
    )
    if approval.candidate_digest != expected:
        raise ApprovalError("批准与候选版本对不上")
    return approval
