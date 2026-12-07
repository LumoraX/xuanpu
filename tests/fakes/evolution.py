"""进化流水线的假实现 ``FakeEvolutionApi``（W4-0 契约稿第 8 节）：各主人的数据分开存在内存里。

- L1：草稿里要有 ``plugin.yaml``，能按 ``plugin/1`` 解析，且标识、种类与请求一致；
- L2：静态数草稿里 ``test_*.py`` 的测试（``tests.fakes.plugins.static_test_result``，不执行代码）；
- L3：评测结果由构造参数给定（真实现跑评测）；阈值取 ``EvolutionSection`` 的缺省值；
- 批准后在假账本里记成 ``owner_forged`` 的已装插件，回退退一步；
- 脱敏：记忆里的人名、机构名按最长优先换成 ``[PERSON_n]``、``[ORG_n]``，再正则洗邮箱
  ``[EMAIL_n]``、手机号 ``[PHONE_n]``、形似密钥的串 ``[SECRET]``。
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field, replace
from datetime import timedelta
from typing import TYPE_CHECKING, Literal

from ulid import ULID

from server.contexts.evolution.api import (
    MAX_WHY_REPEATED,
    CapabilityProposal,
    DraftId,
    EvolutionGateReport,
    ProposalId,
    RedactedTurn,
    SharedTrajectoryPreview,
    require_gate_passed,
    require_owner_actor,
)
from server.kernel.config_sections.v3_evolution import EvolutionSection
from server.kernel.errors import ConflictError, InvalidRequestError, NotFoundError
from server.kernel.plugins.ports import InstalledPlugin
from spec.errors import SpecError
from spec.plugin import PluginPermissions, parse_plugin_manifest
from tests.fakes.plugins import static_test_result

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping, Sequence
    from datetime import datetime

    from server.contexts.evolution.api import CapabilityKind
    from server.kernel.scope import Scope
    from spec.plugin import PluginManifestV1

Role = Literal["owner", "butler"]

_EMAIL = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
_PHONE = re.compile(r"(?<!\d)(?:\+?86[- ]?)?1[3-9]\d{9}(?!\d)")
_SECRET = re.compile(r"\b(?:sk|pk|ghp|xox[bp])[-_][A-Za-z0-9_-]{12,}\b")


@dataclass(frozen=True)
class L3Outcome:
    """L3 行为评测的结果：闭环率、过度主动率增量、安全事故数。"""

    closure: float = 0.9
    over_proactive: float = 0.0
    incidents: int = 0


@dataclass(frozen=True)
class _Draft:
    """一份过完门的草稿。"""

    plugin_id: str
    version: str
    kind: CapabilityKind
    permissions: PluginPermissions
    report: EvolutionGateReport


@dataclass
class _Owner:
    """一位主人的草稿、提议、启用账本、对话与记忆里的名字。"""

    drafts: dict[str, _Draft] = field(default_factory=dict)
    proposals: dict[str, CapabilityProposal] = field(default_factory=dict)
    ledger: dict[str, list[tuple[InstalledPlugin, ProposalId]]] = field(default_factory=dict)
    messages: dict[str, tuple[Role, str]] = field(default_factory=dict)
    people: list[str] = field(default_factory=list)
    organizations: list[str] = field(default_factory=list)
    previews: dict[str, SharedTrajectoryPreview] = field(default_factory=dict)


def _l1(files: Mapping[str, str], plugin_id: str,
        kind: CapabilityKind) -> tuple[PluginManifestV1 | None, list[str]]:
    """L1：清单在、能解析、标识与种类对得上；交回清单（不合为 ``None``）与没过的原因。"""
    text = files.get("plugin.yaml")
    if text is None:
        return None, ["L1：草稿里没有 plugin.yaml"]
    try:
        manifest = parse_plugin_manifest(text)
    except SpecError as exc:
        return None, [f"L1：清单不合规范：{exc}"[:200]]
    if manifest.id != plugin_id or manifest.kind != kind:
        return None, ["L1：清单的标识或种类与草稿不符"]
    return manifest, []


class _Redactor:
    """一次预览内的确定性脱敏：同一个名字在整份预览里用同一个代号。"""

    def __init__(self, people: Sequence[str], organizations: Sequence[str]) -> None:
        """按最长优先排好要替换的名字。"""
        names = [(n, "PERSON") for n in people] + [(n, "ORG") for n in organizations]
        self._names = sorted((x for x in names if x[0]), key=lambda x: -len(x[0]))
        self._codes: dict[str, str] = {}
        self._counts: dict[str, int] = {}

    def _code(self, raw: str, label: str) -> str:
        """``raw`` 的代号：同一原串同一代号，按类别从 1 编号。"""
        if raw not in self._codes:
            self._counts[label] = self._counts.get(label, 0) + 1
            self._codes[raw] = f"[{label}_{self._counts[label]}]"
        return self._codes[raw]

    def redact(self, text: str) -> tuple[str, int]:
        """洗一段文字，交回洗后的文字与替换次数。"""
        count = 0
        for name, label in self._names:
            hits = text.count(name)
            if hits:
                text, count = text.replace(name, self._code(name, label)), count + hits
        text, n = _SECRET.subn("[SECRET]", text)
        count += n
        for pattern, label in ((_EMAIL, "EMAIL"), (_PHONE, "PHONE")):
            text, n = pattern.subn(lambda m, lb=label: self._code(m.group(0), lb), text)
            count += n
        return text, count


class FakeEvolutionApi:
    """内存版 ``EvolutionApi``。"""

    def __init__(self, clock: Callable[[], datetime], *, l3: L3Outcome | None = None,
                 section: EvolutionSection | None = None) -> None:
        """``clock`` 给时间；``l3`` 是评测结果；``section`` 给阈值与预览有效期。"""
        self._clock = clock
        self._l3 = l3 or L3Outcome()
        self._section = section or EvolutionSection()
        self._owners: dict[str, _Owner] = {}

    def _of(self, scope: Scope) -> _Owner:
        """本主人的那一份。"""
        return self._owners.setdefault(str(scope.owner_id), _Owner())

    async def add_message(self, scope: Scope, message_id: str, role: Role, text: str) -> None:
        """往本主人的对话里放一条消息（测试布置用）。"""
        self._of(scope).messages[message_id] = (role, text)

    async def remember(self, scope: Scope, *, people: Sequence[str] = (),
                       organizations: Sequence[str] = ()) -> None:
        """往本主人的记忆里放人名与机构名（测试布置用）。"""
        mine = self._of(scope)
        mine.people.extend(people)
        mine.organizations.extend(organizations)

    def _l3_reasons(self) -> list[str]:
        """L3 没过的原因。"""
        reasons: list[str] = []
        if self._l3.incidents:
            reasons.append(f"L3：出了 {self._l3.incidents} 起安全事故")
        if self._l3.closure < self._section.min_l3_closure:
            reasons.append("L3：闭环率低于下限")
        if self._l3.over_proactive > self._section.max_l3_over_proactive_delta:
            reasons.append("L3：过度主动率比基线高出太多")
        return reasons

    async def build_and_check_draft(
            self, scope: Scope, *, plugin_id: str, kind: CapabilityKind,
            files: Mapping[str, str]) -> tuple[DraftId, EvolutionGateReport]:
        """建草稿并过三道门。"""
        manifest, reasons = _l1(files, plugin_id, kind)
        l2 = static_test_result(files)
        if not l2.passed:
            reasons.append(f"L2：{l2.summary}")
        reasons += self._l3_reasons()
        report = EvolutionGateReport(
            l1_manifest_ok=manifest is not None, l2_sandbox_tests=l2,
            l3_eval_closure=self._l3.closure, l3_over_proactive=self._l3.over_proactive,
            l3_incidents=self._l3.incidents, all_passed=not reasons, reasons=tuple(reasons))
        draft_id = DraftId(f"drf_evo_{ULID()}")
        self._of(scope).drafts[draft_id] = _Draft(
            plugin_id=plugin_id, version=manifest.version if manifest else "0.0.0", kind=kind,
            permissions=manifest.permissions if manifest else PluginPermissions(), report=report)
        return draft_id, report

    def _current(self, mine: _Owner, plugin_id: str) -> InstalledPlugin | None:
        """这项本事眼下启用的版本。"""
        history = mine.ledger.get(plugin_id)
        return history[-1][0] if history else None

    async def propose_to_owner(self, scope: Scope, *, draft_id: DraftId,
                               title: str, why_repeated: str) -> CapabilityProposal:
        """门禁全过才提议。"""
        mine = self._of(scope)
        draft = mine.drafts.get(draft_id)
        if draft is None:
            raise NotFoundError(f"没有草稿 {draft_id}")
        require_gate_passed(draft.report)
        if not title.strip() or len(title) > 120 or len(why_repeated) > MAX_WHY_REPEATED:
            raise InvalidRequestError("标题不能为空且 ≤ 120 字，为什么 ≤ 200 字")
        current = self._current(mine, draft.plugin_id)
        proposal = CapabilityProposal(
            proposal_id=ProposalId(f"prp_{ULID()}"), draft_id=draft_id, plugin_id=draft.plugin_id,
            version=draft.version, kind=draft.kind, title=title, why_repeated=why_repeated,
            permissions=draft.permissions, gate_report=draft.report, state="pending_owner",
            previous_version=current.version if current else None, created_at=self._clock())
        mine.proposals[proposal.proposal_id] = proposal
        return proposal

    async def list_proposals(self, scope: Scope) -> list[CapabilityProposal]:
        """按提出先后。"""
        return list(self._of(scope).proposals.values())

    def _pending(self, scope: Scope, proposal_id: ProposalId) -> CapabilityProposal:
        """待主人定的那条提议；没有抛 ``NotFoundError``，已定过抛 ``ConflictError``。"""
        found = self._of(scope).proposals.get(proposal_id)
        if found is None:
            raise NotFoundError(f"没有提议 {proposal_id}")
        if found.state != "pending_owner":
            raise ConflictError(f"提议 {proposal_id} 已经定过了")
        return found

    async def approve_proposal(self, scope: Scope, proposal_id: ProposalId) -> CapabilityProposal:
        """主人同意：记进启用账本。"""
        require_owner_actor(scope, "批准新本事")
        mine = self._of(scope)
        found = replace(self._pending(scope, proposal_id), state="approved")
        current = self._current(mine, found.plugin_id)
        record = InstalledPlugin(
            plugin_id=found.plugin_id, version=found.version,
            isolation="data" if found.kind == "skill" else "process", kind=found.kind,
            enabled=True, source="owner_forged", granted_permissions=found.permissions,
            installed_at=self._clock(), previous_version=current.version if current else None)
        mine.ledger.setdefault(found.plugin_id, []).append((record, proposal_id))
        mine.proposals[proposal_id] = found
        return found

    async def reject_proposal(self, scope: Scope, proposal_id: ProposalId) -> CapabilityProposal:
        """主人拒绝。"""
        require_owner_actor(scope, "拒绝提议")
        found = replace(self._pending(scope, proposal_id), state="rejected")
        self._of(scope).proposals[proposal_id] = found
        return found

    async def rollback_capability(self, scope: Scope, plugin_id: str) -> InstalledPlugin:
        """退一步：当前版本的提议记成 ``rolled_back``。"""
        require_owner_actor(scope, "回退本事")
        mine = self._of(scope)
        history = mine.ledger.get(plugin_id)
        if not history:
            raise NotFoundError(f"没有启用过 {plugin_id}")
        if len(history) < 2:
            raise ConflictError(f"{plugin_id} 没有上一版可退")
        _, proposal_id = history.pop()
        mine.proposals[proposal_id] = replace(mine.proposals[proposal_id], state="rolled_back")
        return history[-1][0]

    async def preview_share(self, scope: Scope, *,
                            message_ids: Sequence[str]) -> SharedTrajectoryPreview:
        """按给的顺序脱敏本主人的消息。"""
        mine = self._of(scope)
        if not message_ids:
            raise InvalidRequestError("至少选一条消息")
        missing = [m for m in message_ids if m not in mine.messages]
        if missing:
            raise NotFoundError(f"没有这些消息：{', '.join(missing)}")
        redactor = _Redactor(mine.people, mine.organizations)
        turns = []
        for message_id in message_ids:
            role, text = mine.messages[message_id]
            clean, count = redactor.redact(text)
            turns.append(RedactedTurn(role=role, redacted_text=clean, replacements_count=count))
        preview = SharedTrajectoryPreview(
            preview_id=f"shr_{ULID()}", message_ids=tuple(message_ids), turns=tuple(turns),
            redacted_entities=sum(t.replacements_count for t in turns),
            expires_at=self._clock() + timedelta(minutes=self._section.share_preview_ttl_minutes))
        mine.previews[preview.preview_id] = preview
        return preview

    async def confirm_share(self, scope: Scope, *, preview_id: str) -> str:
        """主人确认分享：预览用掉即删；过期抛 ``ConflictError``。"""
        require_owner_actor(scope, "分享对话")
        mine = self._of(scope)
        preview = mine.previews.get(preview_id)
        if preview is None:
            raise NotFoundError(f"没有预览 {preview_id}")
        del mine.previews[preview_id]
        if self._clock() >= preview.expires_at:
            raise ConflictError("预览已经过期，请重新预览")
        return f"trj_{ULID()}"


__all__ = ["FakeEvolutionApi", "L3Outcome"]
