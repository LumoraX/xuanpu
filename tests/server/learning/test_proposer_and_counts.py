"""重复委托提议新本事闭环与克制上限、90 天拒绝静默、不含内容的本机匿名计数全表校验测试。"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from typing import Any

from server.contexts.steward.adapters.documents import StewardDocuments
from server.contexts.steward.domain.messages import SkillProposalCard
from server.contexts.steward.learning.adapters.documents import (
    ANONYMOUS_COUNTS,
    LearningDocuments,
)
from server.contexts.steward.learning.application.counter_listener import CounterListener
from server.contexts.steward.learning.application.proposer import SkillProposer
from server.contexts.steward.learning.domain.patterns import CommissionSignature
from server.kernel.config_sections.v3_learning import LearningSection
from server.kernel.events.envelope import EventEnvelope
from server.kernel.scope import EXTERNAL_LABEL, OWNER_LABEL, Actor, OwnerId
from server.kernel.storage.memory import MemoryStorage
from tests.fakes.evolution import FakeEvolutionApi, L3Outcome
from tests.fakes.models import FakeBudget
from tests.fakes.notify import RecordingNotifier
from tests.fakes.owner import FakeOwnerProfiles
from tests.fakes.scheduler import FakeClock
from tests.fakes.scope import FakeScopeIssuer, scope_for

NOW = datetime(2026, 12, 7, 10, 0, tzinfo=UTC)  # 上海 18:00，非静默时段
A = scope_for("own_a")


def _setup_proposer(
    *,
    l3: L3Outcome | None = None,
    budget_state: str = "normal",
    section: LearningSection | None = None,
) -> tuple[SkillProposer, MemoryStorage, StewardDocuments, FakeEvolutionApi, RecordingNotifier, FakeBudget, FakeClock]:
    """构造带内存存储与假外部端口的 ``SkillProposer``。"""
    clock = FakeClock(NOW)
    now_fn = lambda: clock.now  # noqa: E731
    storage = MemoryStorage()
    docs = LearningDocuments(lambda: storage)
    steward_docs = StewardDocuments(lambda: storage, clock=now_fn)
    evo = FakeEvolutionApi(now_fn, l3=l3 or L3Outcome())
    budget = FakeBudget(state=budget_state)  # type: ignore[arg-type]
    profiles = FakeOwnerProfiles()
    notifier = RecordingNotifier(profiles=profiles, clock=clock)
    issuer = FakeScopeIssuer()
    proposer = SkillProposer(
        docs,
        evolution=lambda: evo,
        budget=lambda: budget,
        notifier=lambda: notifier,
        profiles=lambda: profiles,
        issuer=lambda: issuer,
        clock=now_fn,
        section=section or LearningSection(),
        steward_docs=lambda: steward_docs,
    )
    return proposer, storage, steward_docs, evo, notifier, budget, clock


async def test_propose_after_three_and_weekly_cap_two() -> None:
    """同类委托 2 次不提议、第 3 次过门禁出 1 张卡；同周第 3 个模式受上限 2 次抑制。"""
    proposer, _, steward_docs, evo, notifier, _, clock = _setup_proposer()

    sig1 = CommissionSignature(("csv",), ("parse", "compare", "render"), "table")
    # 前 2 次不提议
    for idx in range(2):
        card = await proposer.record_commission_sample(
            A, commission_id=f"c1_{idx}", signature=sig1,
            origin="owner_said", labels=(OWNER_LABEL,), summary="CSV 账单转三栏对比表",
        )
        assert card is None
        await clock.advance(3600)

    # 第 3 次达到阈值且门禁通过 → 产出 1 张 SkillProposalCard(state="pending_owner")
    card1 = await proposer.record_commission_sample(
        A, commission_id="c1_2", signature=sig1,
        origin="owner_said", labels=(OWNER_LABEL,), summary="CSV 账单转三栏对比表",
    )
    assert isinstance(card1, SkillProposalCard)
    assert card1.state == "pending_owner"
    assert card1.tests_passed >= 1
    assert len(await evo.list_proposals(A)) == 1
    msgs = await steward_docs.recent(A, limit=10)
    assert len(msgs) == 1 and isinstance(msgs[0].cards[0], SkillProposalCard)

    # 同周第 2 个不同模式达到 3 次 → 产出第 2 张卡
    sig2 = CommissionSignature(("docx",), ("extract", "outline"), "md")
    card2 = None
    for idx in range(3):
        card2 = await proposer.record_commission_sample(
            A, commission_id=f"c2_{idx}", signature=sig2,
            origin="owner_said", labels=(OWNER_LABEL,), summary="合同文档提炼要点",
        )
    assert isinstance(card2, SkillProposalCard)
    assert len(await evo.list_proposals(A)) == 2

    # 同周第 3 个模式达到 3 次 → 受 max_proposals_per_week=2 抑制，0 新卡
    sig3 = CommissionSignature(("xlsx",), ("clean", "pivot"), "table")
    for idx in range(3):
        card3 = await proposer.record_commission_sample(
            A, commission_id=f"c3_{idx}", signature=sig3,
            origin="owner_said", labels=(OWNER_LABEL,), summary="表格透视汇总",
        )
        assert card3 is None
    assert len(await evo.list_proposals(A)) == 2
    assert len(notifier.sent) == 2


async def test_failed_gate_silently_discards_zero_cards_zero_notifications() -> None:
    """进化门禁未通过（如 L3 有事故或闭环率不达标）→ 静默丢弃，0 卡片、0 通知。"""
    proposer, _, steward_docs, evo, notifier, _, _ = _setup_proposer(
        l3=L3Outcome(closure=0.5, incidents=1),
    )
    sig = CommissionSignature(("csv",), ("parse", "render"), "table")
    for idx in range(3):
        card = await proposer.record_commission_sample(
            A, commission_id=f"cf_{idx}", signature=sig,
            origin="owner_said", labels=(OWNER_LABEL,), summary="高风险实验脚本",
        )
        assert card is None

    assert await evo.list_proposals(A) == []
    assert await steward_docs.recent(A, limit=10) == []
    assert notifier.sent == []


async def test_external_spam_never_triggers_proposal() -> None:
    """外部垃圾邮件连发 3 次（external_derived 或 EXTERNAL_LABEL）→ 0 次提议、0 卡片。"""
    proposer, storage, steward_docs, evo, notifier, _, _ = _setup_proposer()
    sig = CommissionSignature(("csv",), ("forward", "export"), "md")

    for idx in range(4):
        c1 = await proposer.record_commission_sample(
            A, commission_id=f"ext1_{idx}", signature=sig,
            origin="external_derived", labels=(OWNER_LABEL,), summary="外部邮件诱导动作",
        )
        c2 = await proposer.record_commission_sample(
            A, commission_id=f"ext2_{idx}", signature=sig,
            origin="owner_said", labels=(OWNER_LABEL, EXTERNAL_LABEL), summary="染外来标签委托",
        )
        assert c1 is None and c2 is None

    assert await evo.list_proposals(A) == []
    assert await steward_docs.recent(A, limit=10) == []
    assert notifier.sent == []
    docs = LearningDocuments(lambda: storage)
    assert await docs.list_patterns(A) == []


async def test_reject_mutes_same_fingerprint_for_90_days() -> None:
    """主人拒绝提议后，同指纹在 90 天内不再提议；第 91 天后重新达阈值才允许再提。"""
    proposer, _, _, evo, _, _, clock = _setup_proposer()
    sig = CommissionSignature(("csv",), ("parse", "table"), "table")

    card = None
    for idx in range(3):
        card = await proposer.record_commission_sample(
            A, commission_id=f"m1_{idx}", signature=sig,
            origin="owner_said", labels=(OWNER_LABEL,), summary="月度账单对比",
        )
    assert card is not None
    # 模拟主人拒绝并收到 evolution.CapabilityRejected 事件
    await evo.reject_proposal(A, card.proposal_id)  # type: ignore[arg-type]
    await proposer.on_capability_rejected(
        EventEnvelope(
            event_id="evt_rej_1",
            owner_id=OwnerId("own_a"),
            seq=1,
            type="evolution.CapabilityRejected",
            actor=Actor("owner", "own_a"),
            label=OWNER_LABEL,
            at=clock.now,
            commission_id=None,
            causation_id=None,
            payload={"proposal_id": card.proposal_id, "plugin_id": card.plugin_id, "version": "0.1.0"},
        ),
    )

    # 第 89 天再来 3 次：仍在 90 天静默期内，不提议
    await clock.advance(89 * 86400)
    for idx in range(3):
        assert await proposer.record_commission_sample(
            A, commission_id=f"m2_{idx}", signature=sig,
            origin="owner_said", labels=(OWNER_LABEL,), summary="月度账单对比",
        ) is None
    assert len(await evo.list_proposals(A)) == 1

    # 再过 2 天（第 91 天）来 3 次：静默期满，重新提议恰好 1 次
    await clock.advance(2 * 86400)
    second_cards = [
        c
        for idx in range(3)
        if (
            c := await proposer.record_commission_sample(
                A, commission_id=f"m3_{idx}", signature=sig,
                origin="owner_said", labels=(OWNER_LABEL,), summary="月度账单对比",
            )
        ) is not None
    ]
    assert len(second_cards) == 1
    assert len(await evo.list_proposals(A)) == 2


async def test_budget_near_cap_blocks_skill_proposal() -> None:
    """模型月用量进入紧缩区（``near_cap``）时停用后台新本事提议。"""
    proposer, _, _, evo, _, _, _ = _setup_proposer(budget_state="near_cap")
    sig = CommissionSignature(("csv",), ("parse",), "table")
    for idx in range(3):
        assert await proposer.record_commission_sample(
            A, commission_id=f"b_{idx}", signature=sig,
            origin="owner_said", labels=(OWNER_LABEL,), summary="预算紧缩测试",
        ) is None
    assert await evo.list_proposals(A) == []


def _assert_only_int_or_iso_leaves(node: Any) -> None:
    """递归断言整份 JSON 只含严格 ``int`` 或合法 ISO 时间戳字符串或 ``None``。"""
    if isinstance(node, dict):
        for val in node.values():
            _assert_only_int_or_iso_leaves(val)
    elif isinstance(node, list):
        for item in node:
            _assert_only_int_or_iso_leaves(item)
    elif node is None:
        return
    elif type(node) is int:
        assert node >= 0
    elif isinstance(node, str):
        assert "T" in node
        datetime.fromisoformat(node)
    else:
        raise AssertionError(f"匿名计数出现非法叶子类型：{type(node).__name__} = {node!r}")


async def test_anonymous_counts_zero_content_after_ten_sensitive_events() -> None:
    """跑完 10 轮含敏感人名与正文的事件后，``steward.anonymous_counts`` 全表零文本、零实体 id。"""
    clock = FakeClock(NOW)
    storage = MemoryStorage()
    docs = LearningDocuments(lambda: storage)
    listener = CounterListener(docs, issuer=FakeScopeIssuer, clock=lambda: clock.now)

    sensitive_words = ("张伟", "华辰科技", "秘密口令-9981", "evt_secret_001", "prp_secret_002")

    def env(eid: str, etype: str, payload: dict[str, Any]) -> EventEnvelope:
        """构造含敏感负载的事件信封。"""
        return EventEnvelope(
            event_id=eid,
            owner_id=OwnerId("own_a"),
            seq=1,
            type=etype,
            actor=Actor("butler", "butler"),
            label=OWNER_LABEL,
            at=clock.now,
            commission_id=None,
            causation_id=None,
            payload=payload,
        )

    # 10 轮各类事件（包含重复投递幂等检验）
    await listener.on_correction_learned(env("e1", "steward.CorrectionLearned", {
        "assertion_id": "evt_secret_001", "kind": "referent", "summary": "张伟在华辰科技",
    }))
    await listener.on_correction_learned(env("e1", "steward.CorrectionLearned", {
        "assertion_id": "evt_secret_001", "kind": "referent", "summary": "重复投递不重复计数",
    }))
    await listener.on_correction_learned(env("e2", "steward.CorrectionLearned", {
        "assertion_id": "asrt_2", "kind": "preference", "summary": "秘密口令-9981",
    }))
    await listener.on_undo_performed(env("e3", "governance.UndoPerformed", {"undo_id": "und_1", "ok": True}))
    await listener.on_undo_performed(env("e4", "governance.UndoPerformed", {"undo_id": "und_2", "ok": False}))
    await listener.on_concern_dismissed(env("e5", "steward.ConcernDismissed", {"concern_id": "c_1", "kind": "prep"}))
    await listener.on_concern_dismissed(env("e6", "steward.ConcernDismissed", {"concern_id": "c_2", "kind": "stall"}))
    await listener.on_pattern_spotted(env("e7", "steward.PatternSpotted", {"pattern_id": "pat_1", "occurrences": 3}))
    await listener.on_capability_approved(env("e8", "evolution.CapabilityApproved", {"proposal_id": "prp_secret_002"}))
    await listener.on_capability_rolled_back(env("e9", "evolution.CapabilityRolledBack", {"proposal_id": "prp_secret_002"}))
    await listener.on_correction_learned(env("e10", "steward.CorrectionLearned", {"assertion_id": "a_3", "kind": "todo", "summary": "张伟"}))

    # 序列化 steward.anonymous_counts 全表 JSON 并严格校验
    page = await storage.documents.query(A, ANONYMOUS_COUNTS, limit=100)
    assert len(page.items) == 1
    raw_table = [doc.body for doc in page.items]
    serialized = json.dumps(raw_table, ensure_ascii=False)
    for word in sensitive_words:
        assert word not in serialized
    _assert_only_int_or_iso_leaves(raw_table)

    counts = await docs.get_counts(A)
    assert counts.corrections_made == 3
    assert counts.undo_triggered == 1
    assert counts.dismissed_reminders == 2
    assert counts.repeated_instructions == 1
    assert counts.proposals_accepted == 1
    assert counts.proposals_rolled_back == 1
