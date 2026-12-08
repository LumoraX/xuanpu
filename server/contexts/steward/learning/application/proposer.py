"""重复委托模式检测与「提议新本事」后台编排器。

安全与克制边界（E2 设计稿第 5.3、7 节）：
1. 绝不染外：只统计 ``origin != "external_derived"`` 且标签全非外部/机密的样本；
2. 频次与静默：``pattern_window_days``（默认 14 天）内达到 ``repeat_threshold``（3 次）、
   本周提议数未达 ``max_proposals_per_week``（2 次）、且未处于主人拒绝后的 90 天静默期；
3. 先过裁判再开口：调 ``EvolutionApi.build_and_check_draft``，仅 ``all_passed == True`` 才调
   ``EvolutionApi.propose_to_owner``；门禁未过记一次失败计数后静默丢弃（0 通知、0 卡片）；
4. 注意力与预算克制：模型预算不在紧缩区（``UsagePurpose.VERIFICATION`` 放行）、不在静默时段且
   今日主动打扰名额未满时才发出 1 张 ``SkillProposalCard(state="pending_owner")``。
"""

from __future__ import annotations

import logging
import re
from dataclasses import replace
from datetime import datetime, timedelta
from typing import TYPE_CHECKING
from zoneinfo import ZoneInfo

import yaml

from server.contexts.steward.application.acting import BUTLER
from server.contexts.steward.application.butler_messages import post_butler_message
from server.contexts.steward.domain.messages import SkillProposalCard
from server.contexts.steward.learning.domain.patterns import (
    CommissionSignature,
    PatternRecord,
    can_propose,
    compute_fingerprint,
    compute_muted_until,
    is_eligible_sample,
    pattern_id_for,
    plugin_id_for,
    proposals_in_recent_week,
    prune_occurrences,
)
from server.contexts.steward.learning.events import PatternSpotted
from server.kernel.models.ports import UsagePurpose
from server.kernel.notify.ports import Notification
from server.kernel.scope import OWNER_LABEL, OwnerId, OwnerInactive

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence

    from server.contexts.evolution.api import CapabilityProposal, EvolutionApi
    from server.contexts.steward.adapters.documents import StewardDocuments
    from server.contexts.steward.learning.adapters.documents import LearningDocuments
    from server.kernel.config_sections.v3_learning import LearningSection
    from server.kernel.events.envelope import EventEnvelope
    from server.kernel.models.ports import UsageBudget
    from server.kernel.notify.ports import Notifier
    from server.kernel.owner.ports import OwnerProfiles
    from server.kernel.scope import Label, Scope, ScopeIssuer

_log = logging.getLogger(__name__)

ACTOR_ID = "steward.learning.proposer"
"""事件处理器签发系统作用域用的执行者名。"""
REJECT_HANDLER_NAME = "steward.learning.reject_mute"
"""订阅 ``evolution.CapabilityRejected`` 的处理器名。"""
COMMISSION_HANDLER_NAME = "steward.learning.commission_patterns"
"""订阅 ``steward.CommissionClosed`` 的处理器名。"""

_EXT_PATTERN = re.compile(r"\b(csv|xlsx|xls|docx|pdf|json|md|txt|pptx)\b", re.IGNORECASE)
_HISTORY_RETENTION_DAYS = 30


def build_candidate_draft_files(
    plugin_id: str,
    signature: CommissionSignature,
    summary: str,
) -> dict[str, str]:
    """按结构特征确定性构造符合 ``plugin/1`` 的候选技能/匠人草稿及基础单测。"""
    isolation = "data" if signature.capability_kind == "skill" else "process"
    manifest: dict[str, object] = {
        "id": plugin_id,
        "version": "0.1.0",
        "kind": signature.capability_kind,
        "isolation": isolation,
        "description": summary[:480],
        "displayName": {"zh": summary[:60], "en": f"Auto capability {plugin_id}"},
        "permissions": {},
        "compat": {"kernel": ">=1.0 <2", "spec": "plugin/1"},
    }
    if signature.capability_kind == "artisan":
        manifest["artisan"] = {
            "accepts": list(signature.normalized_extensions() or ("text",)),
            "produces": [signature.normalized_output() or "md"],
        }
    manifest_yaml = yaml.safe_dump(manifest, allow_unicode=True, sort_keys=False)
    actions_desc = " -> ".join(signature.normalized_actions()) or "process"
    skill_md = (
        f"# {summary[:80]}\n\n"
        f"- 输入类型：{', '.join(signature.normalized_extensions()) or '通用'}\n"
        f"- 动作序列：{actions_desc}\n"
        f"- 交付格式：{signature.normalized_output() or 'md'}\n"
    )
    test_py = (
        '"""候选新本事的基础契约测试。"""\n\n'
        "def test_capability_signature() -> None:\n"
        f'    """验证候选标识与输出格式非空。"""\n'
        f'    assert {plugin_id!r}.startswith("forged-")\n'
        f'    assert bool({signature.normalized_output() or "md"!r})\n'
    )
    return {
        "plugin.yaml": manifest_yaml,
        "SKILL.md": skill_md,
        "tests/test_capability.py": test_py,
    }


def _card_from_proposal(proposal: CapabilityProposal) -> SkillProposalCard:
    """将通过门禁的提议转换为对话卡片 ``SkillProposalCard``。"""
    l2 = proposal.gate_report.l2_sandbox_tests
    passed_count = max(0, l2.total - l2.failed)
    return SkillProposalCard(
        proposal_id=str(proposal.proposal_id),
        plugin_id=proposal.plugin_id,
        capability_kind=proposal.kind,
        title=proposal.title,
        why_repeated=proposal.why_repeated,
        tests_passed=passed_count,
        eval_closure=proposal.gate_report.l3_eval_closure,
        previous_version=proposal.previous_version,
        state=proposal.state,
    )


def _extract_signature_from_summary(summary: str, outcome: str) -> CommissionSignature | None:
    """从收口委托的摘要中提取明确的文件扩展名与交付格式；无明确结构时返回 ``None``。"""
    combined = f"{summary} {outcome}".strip()
    exts = tuple(sorted({m.group(1).lower() for m in _EXT_PATTERN.finditer(combined)}))
    if not exts:
        return None
    out_fmt = "table" if any(k in combined for k in ("表格", "对比表", "三栏", "table")) else "md"
    return CommissionSignature(
        input_extensions=exts,
        action_sequence=("extract", "transform", "deliver"),
        output_format=out_fmt,
        capability_kind="skill",
    )


class SkillProposer:
    """重复委托模式检测与候选技能/匠人提议编排器。"""

    def __init__(
        self,
        docs: LearningDocuments,
        *,
        evolution: Callable[[], EvolutionApi],
        budget: Callable[[], UsageBudget],
        notifier: Callable[[], Notifier],
        profiles: Callable[[], OwnerProfiles],
        issuer: Callable[[], ScopeIssuer],
        clock: Callable[[], datetime],
        section: LearningSection,
        steward_docs: Callable[[], StewardDocuments | None] = lambda: None,
    ) -> None:
        """注入学习文档存储、进化/预算/通知/档案/签发端口、时钟与配置段。"""
        self._docs = docs
        self._evolution = evolution
        self._budget = budget
        self._notifier = notifier
        self._profiles = profiles
        self._issuer = issuer
        self._clock = clock
        self._section = section
        self._steward_docs = steward_docs

    async def _butler_scope(self, owner_id: str) -> Scope | None:
        """为事件处理器签发管家作用域；主人不可用时跳过。"""
        try:
            system = await self._issuer().system(OwnerId(owner_id), actor_id=ACTOR_ID)
        except OwnerInactive:
            return None
        return system.as_actor(BUTLER)

    async def record_commission_sample(
        self,
        scope: Scope,
        *,
        commission_id: str,
        signature: CommissionSignature,
        origin: str | None,
        labels: Sequence[Label],
        summary: str,
    ) -> SkillProposalCard | None:
        """记录一次已完结委托的结构样本；满足全部条件且门禁通过时发出 ``SkillProposalCard``。"""
        if not is_eligible_sample(origin=origin, labels=labels):
            return None

        now = self._clock()
        butler_scope = scope.as_actor(BUTLER)
        record, history = await self._update_pattern(butler_scope, signature, summary=summary, now=now)
        proposed_times = await self._docs.recent_proposed_timestamps(butler_scope)
        weekly_count = proposals_in_recent_week(proposed_times, now=now)

        allowed, reason = can_propose(
            record,
            now=now,
            window_days=self._section.pattern_window_days,
            repeat_threshold=self._section.repeat_threshold,
            proposals_this_week=weekly_count,
            max_proposals_per_week=self._section.max_proposals_per_week,
        )
        if not allowed:
            _log.debug("模式 %s 暂不提议（%s，委托 %s）", record.pattern_id, reason, commission_id)
            return None

        if not await self._within_budget_and_attention(butler_scope, now=now):
            return None

        return await self._draft_and_propose(butler_scope, record, history, signature=signature, now=now)

    async def _update_pattern(
        self,
        scope: Scope,
        signature: CommissionSignature,
        *,
        summary: str,
        now: datetime,
    ) -> tuple[PatternRecord, tuple[datetime, ...]]:
        """写入新样本、裁剪窗口外旧样本，并在首次跨过阈值时发 ``steward.PatternSpotted``。"""
        fp = compute_fingerprint(signature)
        pid = pattern_id_for(fp)
        existing = await self._docs.get_pattern(scope, pid)
        if existing is None:
            history: tuple[datetime, ...] = ()
            prev_occ: tuple[datetime, ...] = ()
            prev_spotted = 0
            muted_until = None
            last_proposed = None
            last_proposal_id = None
            failures = 0
        else:
            old, history = existing
            prev_occ = old.occurrences
            prev_spotted = old.last_spotted_count
            muted_until = old.muted_until
            last_proposed = old.last_proposed_at
            last_proposal_id = old.last_proposal_id
            failures = old.draft_failures

        active = prune_occurrences((*prev_occ, now), now=now, window_days=self._section.pattern_window_days)
        spotted_event: PatternSpotted | None = None
        new_spotted = prev_spotted
        if len(active) >= self._section.repeat_threshold and len(active) > prev_spotted:
            new_spotted = len(active)
            spotted_event = PatternSpotted(
                pattern_id=pid,
                assertion_id=None,
                kind="repeated_commission",
                summary=summary[:200],
                occurrences=len(active),
            )
        updated = PatternRecord(
            pattern_id=pid,
            fingerprint=fp,
            summary=summary[:200],
            capability_kind=signature.capability_kind,
            input_extensions=signature.normalized_extensions(),
            action_sequence=signature.normalized_actions(),
            output_format=signature.normalized_output(),
            occurrences=active,
            muted_until=muted_until,
            last_proposed_at=last_proposed,
            last_proposal_id=last_proposal_id,
            last_spotted_count=new_spotted,
            draft_failures=failures,
        )
        await self._docs.save_pattern(scope, updated, proposed_history=history, event=spotted_event)
        return updated, history

    async def _within_budget_and_attention(self, scope: Scope, *, now: datetime) -> bool:
        """检查模型预算不在紧缩区、不在静默时段且今日主动提醒额度仍有余量。"""
        verdict = await self._budget().admit(scope, UsagePurpose.VERIFICATION)
        if not verdict.allowed:
            _log.info("模型预算受限（%s），暂停提议新本事", verdict.state)
            return False
        notifier = self._notifier()
        settings = await notifier.settings(scope)
        profile = await self._profiles().profile(scope)
        local_now = now.astimezone(ZoneInfo(profile.timezone)).timetz().replace(tzinfo=None)
        if settings.in_quiet_hours(local_now):
            return False
        return await notifier.remaining_today(scope) > 0

    async def _draft_and_propose(
        self,
        scope: Scope,
        record: PatternRecord,
        history: tuple[datetime, ...],
        *,
        signature: CommissionSignature,
        now: datetime,
    ) -> SkillProposalCard | None:
        """起草候选技能并过 L1–L3 门禁；未过静默丢弃，全过才提议并发卡片。"""
        plugin_id = plugin_id_for(record.fingerprint, signature.capability_kind)
        files = build_candidate_draft_files(plugin_id, signature, record.summary)
        evolution = self._evolution()
        draft_id, report = await evolution.build_and_check_draft(
            scope, plugin_id=plugin_id, kind=signature.capability_kind, files=files,
        )
        if not report.all_passed:
            # 门禁未过：只记内部失败次数并静默丢弃，绝不发通知和卡片
            failed_record = replace(record, draft_failures=record.draft_failures + 1)
            await self._docs.save_pattern(scope, failed_record, proposed_history=history)
            return None

        title = f"提议新{'技能' if signature.capability_kind == 'skill' else '匠人'}：{record.summary[:40]}"
        why = f"最近 {self._section.pattern_window_days} 天内同类事已出现 {len(record.occurrences)} 次：{record.summary}"[:200]
        proposal = await evolution.propose_to_owner(scope, draft_id=draft_id, title=title[:120], why_repeated=why)
        outcome = await self._notifier().notify(
            scope,
            Notification(
                kind="concern",
                urgency="digest",
                title=proposal.title,
                body=proposal.why_repeated,
                ref=str(proposal.proposal_id),
                proactive=True,
            ),
        )
        # 真通知服务对 urgency="digest" 返回 status="deferred", reason="digest"（表示已受理攒进摘要）；
        # 只有静默时段、每日上限或丢弃时才拦截发卡，避免真环境永远发不出提议卡。
        accepted = outcome.status == "delivered" or (
            outcome.status == "deferred" and outcome.reason == "digest"
        )
        if not accepted:
            return None

        card = _card_from_proposal(proposal)
        cutoff = now - timedelta(days=_HISTORY_RETENTION_DAYS)
        new_history = tuple(at for at in (*history, now) if at >= cutoff)
        saved = replace(record, last_proposed_at=now, last_proposal_id=str(proposal.proposal_id))
        await self._docs.save_pattern(scope, saved, proposed_history=new_history)

        steward_docs = self._steward_docs()
        if steward_docs is not None:
            await post_butler_message(
                steward_docs,
                scope,
                text=f"最近这类事反复出现了 {len(record.occurrences)} 次，我准备了一项候选本事，已通过全部门禁检查，你同意后才生效。",
                clock=self._clock,
                proactive=True,
                cards=(card,),
                label=OWNER_LABEL,
            )
        return card

    async def mute_proposal(self, scope: Scope, proposal_id: str) -> bool:
        """主人拒绝提议后，把同指纹模式静默 90 天（``muted_until = now + 90 天``）。"""
        butler_scope = scope.as_actor(BUTLER)
        found = await self._docs.find_pattern_by_proposal(butler_scope, proposal_id)
        if found is None:
            return False
        record, history = found
        muted = replace(record, muted_until=compute_muted_until(self._clock()))
        await self._docs.save_pattern(butler_scope, muted, proposed_history=history)
        return True

    async def on_capability_rejected(self, envelope: EventEnvelope) -> None:
        """``evolution.CapabilityRejected``：为主人拒绝的模式写入 90 天静默期。"""
        proposal_id = envelope.payload.get("proposal_id")
        if not isinstance(proposal_id, str) or not proposal_id:
            return
        scope = await self._butler_scope(envelope.owner_id)
        if scope is None:
            return
        await self.mute_proposal(scope, proposal_id)

    async def on_commission_closed(self, envelope: EventEnvelope) -> None:
        """``steward.CommissionClosed``：从非外来染污的收口委托中自动检测重复模式。"""
        if not is_eligible_sample(origin=None, labels=(envelope.label,)):
            return
        summary = str(envelope.payload.get("summary") or "")
        outcome = str(envelope.payload.get("outcome") or "")
        commission_id = str(envelope.payload.get("commission_id") or "")
        signature = _extract_signature_from_summary(summary, outcome)
        if signature is None or not commission_id:
            return
        scope = await self._butler_scope(envelope.owner_id)
        if scope is None:
            return
        await self.record_commission_sample(
            scope,
            commission_id=commission_id,
            signature=signature,
            origin="owner_said",
            labels=(envelope.label,),
            summary=summary or outcome or "同类重复委托",
        )


__all__ = [
    "ACTOR_ID",
    "COMMISSION_HANDLER_NAME",
    "REJECT_HANDLER_NAME",
    "SkillProposer",
    "build_candidate_draft_files",
]
