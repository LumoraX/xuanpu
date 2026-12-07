"""进化上下文的公开协议与值类型（W4-0 契约稿第 8 节，冻结；真实现：E1）。

造匠草稿过三道门（L1 清单、L2 沙盒单测、L3 行为评测）才能向主人提议；主人批准才启用，能一键
回退；主人也能挑一段对话，看过确定性脱敏的预览后亲手确认分享成评测轨迹。

规则：

- ``approve_proposal``、``reject_proposal``、``rollback_capability``、``confirm_share`` 在服务层再核
  一遍执行者是主人本人或经签发的组织管理员（``Actor("owner", ...)`` 且 id 非空，与
  ``seal.owner_actor(..., allow_org_admin=True)`` 同一判据），否则抛 ``PermissionDeniedError``；
- ``gate_report.all_passed`` 为假的草稿调 ``propose_to_owner`` 抛
  ``ConflictError("门禁未通过，不能向主人提议")``；
- ``all_passed`` = L1 通过、L2 通过、L3 无事故、闭环率不低于 ``v3.evolution.min_l3_closure``、过度
  主动率增量不超过 ``max_l3_over_proactive_delta``；不过时 ``reasons`` 非空。

行为细化（假实现 ``tests/fakes/evolution.py`` 与契约 ``tests/contracts/evolution_suite.py`` 锁定）见
契约稿第 14 节。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Literal, NewType, Protocol

from server.kernel.errors import ConflictError, PermissionDeniedError

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence
    from datetime import datetime

    from server.kernel.plugins.ports import InstalledPlugin, SandboxTestResult
    from server.kernel.scope import Scope
    from spec.plugin import PluginPermissions

DraftId = NewType("DraftId", str)
"""造匠草稿标识：``drf_evo_`` 加 ULID。"""

ProposalId = NewType("ProposalId", str)
"""本事提议标识：``prp_`` 加 ULID。"""

CapabilityKind = Literal["skill", "artisan"]
"""能自造的本事：技能或匠人。"""

ProposalState = Literal["pending_owner", "approved", "rejected", "rolled_back"]
"""提议的状态。"""

GATE_NOT_PASSED = "门禁未通过，不能向主人提议"
"""门禁没过还要提议时 ``ConflictError`` 的原话。"""

MAX_WHY_REPEATED = 200
"""``why_repeated`` 最多几个字。"""


@dataclass(frozen=True)
class EvolutionGateReport:
    """一份草稿过三道门的结果。"""

    l1_manifest_ok: bool
    l2_sandbox_tests: SandboxTestResult
    l3_eval_closure: float
    l3_over_proactive: float
    l3_incidents: int
    all_passed: bool
    """L1 且 L2 通过且 L3 无事故且指标达标。"""
    reasons: tuple[str, ...]
    """没过的原因；全过时为空。"""


@dataclass(frozen=True)
class CapabilityProposal:
    """向主人提议的一项新本事。"""

    proposal_id: ProposalId
    draft_id: DraftId
    plugin_id: str
    version: str
    kind: CapabilityKind
    title: str
    why_repeated: str
    """解决了哪类反复出现的事（≤ 200 字）。"""
    permissions: PluginPermissions
    gate_report: EvolutionGateReport
    state: ProposalState
    previous_version: str | None
    """提议时这项本事已启用的版本；首次提议为 ``None``。"""
    created_at: datetime


@dataclass(frozen=True)
class RedactedTurn:
    """脱敏后的一轮对话。"""

    role: Literal["owner", "butler"]
    redacted_text: str
    """人名、邮箱、电话、密钥已替换为 ``[PERSON_1]`` 等代号。"""
    replacements_count: int


@dataclass(frozen=True)
class SharedTrajectoryPreview:
    """分享对话前给主人过目的脱敏预览。"""

    preview_id: str
    """``shr_`` 加 ULID。"""
    message_ids: tuple[str, ...]
    turns: tuple[RedactedTurn, ...]
    redacted_entities: int
    expires_at: datetime


class EvolutionApi(Protocol):
    """进化流水线：草稿、门禁、提议、批准、回退与脱敏分享（真实现：E1）。"""

    async def build_and_check_draft(
            self, scope: Scope, *, plugin_id: str, kind: CapabilityKind,
            files: Mapping[str, str]) -> tuple[DraftId, EvolutionGateReport]:
        """按「包内路径 → 文本」建草稿并过三道门。"""
        ...

    async def propose_to_owner(self, scope: Scope, *, draft_id: DraftId,
                               title: str, why_repeated: str) -> CapabilityProposal:
        """把门禁全过的草稿提议给主人。"""
        ...

    async def list_proposals(self, scope: Scope) -> list[CapabilityProposal]:
        """本主人的全部提议，按提出先后。"""
        ...

    async def approve_proposal(self, scope: Scope, proposal_id: ProposalId) -> CapabilityProposal:
        """主人同意启用（只许主人本人或组织管理员）。"""
        ...

    async def reject_proposal(self, scope: Scope, proposal_id: ProposalId) -> CapabilityProposal:
        """主人拒绝（只许主人本人或组织管理员）。"""
        ...

    async def rollback_capability(self, scope: Scope, plugin_id: str) -> InstalledPlugin:
        """一键退回这项本事的上一版（只许主人本人或组织管理员）。"""
        ...

    async def preview_share(self, scope: Scope, *,
                            message_ids: Sequence[str]) -> SharedTrajectoryPreview:
        """选定的对话消息生成确定性脱敏预览。"""
        ...

    async def confirm_share(self, scope: Scope, *, preview_id: str) -> str:
        """主人确认把预览分享成评测轨迹，交回轨迹标识（只许主人本人或组织管理员）。"""
        ...


def is_owner_actor(scope: Scope) -> bool:
    """执行者是主人本人或经签发的组织管理员：``Actor("owner", ...)`` 且 id 非空。

    ``Scope.as_actor`` 造不出 ``kind == "owner"`` 的执行者，能拿到它的只有 ``ScopeIssuer.owner`` 与
    ``ScopeIssuer.org_admin``（契约稿第 4.1 节），与 ``seal.owner_actor(allow_org_admin=True)``
    同一判据。
    """
    return scope.actor.kind == "owner" and bool(scope.actor.id)


def require_owner_actor(scope: Scope, action: str) -> None:
    """不是主人本人（或组织管理员）就抛 ``PermissionDeniedError``。"""
    if not is_owner_actor(scope):
        raise PermissionDeniedError(f"{action}只许主人亲手做")


def require_gate_passed(report: EvolutionGateReport) -> None:
    """门禁没全过就抛 ``ConflictError(GATE_NOT_PASSED)``。"""
    if not report.all_passed:
        raise ConflictError(GATE_NOT_PASSED)


__all__ = [
    "GATE_NOT_PASSED",
    "MAX_WHY_REPEATED",
    "CapabilityKind",
    "CapabilityProposal",
    "DraftId",
    "EvolutionApi",
    "EvolutionGateReport",
    "ProposalId",
    "ProposalState",
    "RedactedTurn",
    "SharedTrajectoryPreview",
    "is_owner_actor",
    "require_gate_passed",
    "require_owner_actor",
]
