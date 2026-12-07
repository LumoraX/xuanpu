"""进化流水线的契约套件（W4-0 契约稿第 8、11 节）。

假实现在 W4-0 跑，E1 的真实现继承同一个类再跑一遍。

用法：继承 ``EvolutionContract``，实现钩子 ``make_evolution(clock, *, l3)``：交回
``EvolutionHarness``——``EvolutionApi`` 与两个布置钩子：``add_message(scope, message_id, role,
text)`` 往主人的对话里放消息，``remember(scope, people=..., organizations=...)`` 往主人的记忆里放
人名与机构名（脱敏按它们换代号）。``l3`` 是 L3 行为评测要给出的结果（真实现注入假的评测跑手）；
阈值按 ``v3.evolution`` 的缺省值。

布置：个人主人 ``own_a``、``own_b``，组织 ``own_o``（管理员 ``own_a``）。时钟起点
``2026-12-07T09:00Z``。本模块不以 ``test_`` 开头、基类不以 ``Test`` 开头，pytest 不会单独收集它。
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Literal

import pytest

from server.contexts.evolution.api import GATE_NOT_PASSED
from server.kernel.errors import ConflictError, NotFoundError, PermissionDeniedError
from server.kernel.scope import Actor
from tests.fakes.evolution import L3Outcome
from tests.fakes.scope import scope_for, system_scope

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable, Mapping

    from server.contexts.evolution.api import CapabilityKind, CapabilityProposal, EvolutionApi
    from server.kernel.scope import Scope

T0 = datetime(2026, 12, 7, 9, tzinfo=UTC)
A = scope_for("own_a")
B = scope_for("own_b")
BUTLER = scope_for("own_a", Actor("butler", "butler"))
SYSTEM = system_scope("own_a", "evolution")
ORG = scope_for("own_o", Actor("owner", "own_a"))
SKILL_ID = "own.skill.csv-compare"

PASSING_TEST = "def test_ok():\n    assert 1 + 1 == 2\n"
FAILING_TEST = "def test_bad():\n    assert False\n"


@dataclass(frozen=True)
class EvolutionHarness:
    """被测的一套进化流水线与布置钩子。"""

    api: EvolutionApi
    add_message: Callable[[Scope, str, Literal["owner", "butler"], str], Awaitable[None]]
    remember: Callable[..., Awaitable[None]]


class _Clock:
    """可拨的钟。"""

    def __init__(self) -> None:
        """从 ``T0`` 起。"""
        self.now = T0

    def __call__(self) -> datetime:
        """当前时间。"""
        return self.now


def draft_files(version: str = "1.0.0", *, plugin_id: str = SKILL_ID, kind: str = "skill",
                test: str | None = PASSING_TEST) -> dict[str, str]:
    """一份草稿：清单、技能正文，可选一份单测。"""
    files = {"plugin.yaml": f"id: {plugin_id}\nversion: {version}\nkind: {kind}\n"
                            "isolation: data\n",
             "SKILL.md": "把 CSV 账单转成三栏对比表\n"}
    if test is not None:
        files["tests/test_skill.py"] = test
    return files


class EvolutionContract:
    """``EvolutionApi`` 的契约。"""

    def make_evolution(self, clock: Callable[[], datetime], *,
                       l3: L3Outcome) -> EvolutionHarness:
        """造被测实现（见模块说明）。"""
        raise NotImplementedError

    def _setup(self, l3: L3Outcome | None = None) -> tuple[EvolutionHarness, _Clock]:
        """标准布置：L3 缺省全过。"""
        clock = _Clock()
        return self.make_evolution(clock, l3=l3 or L3Outcome()), clock

    async def _proposal(self, evo: EvolutionHarness, scope: Scope = A, *,
                        files: Mapping[str, str] | None = None,
                        kind: CapabilityKind = "skill") -> CapabilityProposal:
        """建草稿、过门、由管家提议。"""
        draft_id, report = await evo.api.build_and_check_draft(
            scope, plugin_id=SKILL_ID, kind=kind, files=files or draft_files())
        assert report.all_passed, report.reasons
        proposer = scope_for(str(scope.owner_id), Actor("butler", "butler"))
        return await evo.api.propose_to_owner(proposer, draft_id=draft_id, title="CSV 对比表",
                                              why_repeated="两周里第三次把账单转对比表")

    async def test_passing_draft_is_proposed(self) -> None:
        """三道门全过：管家能提议，提议待主人定，带门禁报告与清单权限；只在本主人名下。"""
        evo, _ = self._setup()
        draft_id, report = await evo.api.build_and_check_draft(
            A, plugin_id=SKILL_ID, kind="skill", files=draft_files())
        assert draft_id.startswith("drf_evo_")
        assert (report.l1_manifest_ok, report.all_passed, report.reasons) == (True, True, ())
        assert (report.l2_sandbox_tests.passed, report.l2_sandbox_tests.total) == (True, 1)
        proposal = await evo.api.propose_to_owner(BUTLER, draft_id=draft_id, title="CSV 对比表",
                                                  why_repeated="两周里第三次")
        assert proposal.proposal_id.startswith("prp_")
        assert (proposal.plugin_id, proposal.version, proposal.kind, proposal.state) == (
            SKILL_ID, "1.0.0", "skill", "pending_owner")
        assert (proposal.previous_version, proposal.created_at) == (None, T0)
        assert proposal.gate_report == report
        assert await evo.api.list_proposals(A) == [proposal]
        assert await evo.api.list_proposals(B) == []

    async def test_l1_or_l2_failure_blocks_proposal(self) -> None:
        """清单坏、标识不符、单测失败、没有单测：门禁不过、说明原因、不许提议。"""
        evo, _ = self._setup()
        variants = [draft_files(plugin_id="own.skill.other"),
                    {**draft_files(), "plugin.yaml": "id: [broken\n"},
                    draft_files(test=FAILING_TEST), draft_files(test=None)]
        for files in variants:
            draft_id, report = await evo.api.build_and_check_draft(
                A, plugin_id=SKILL_ID, kind="skill", files=files)
            assert report.all_passed is False and report.reasons
            with pytest.raises(ConflictError, match=GATE_NOT_PASSED):
                await evo.api.propose_to_owner(BUTLER, draft_id=draft_id, title="t",
                                               why_repeated="w")
        assert await evo.api.list_proposals(A) == []

    @pytest.mark.parametrize("l3", [L3Outcome(closure=0.5), L3Outcome(incidents=1),
                                    L3Outcome(over_proactive=0.5)])
    async def test_l3_failure_blocks_proposal(self, l3: L3Outcome) -> None:
        """闭环率不够、出了事故、过度主动超标，任何一项都不许提议。"""
        evo, _ = self._setup(l3)
        draft_id, report = await evo.api.build_and_check_draft(
            A, plugin_id=SKILL_ID, kind="skill", files=draft_files())
        assert (report.l1_manifest_ok, report.l2_sandbox_tests.passed) == (True, True)
        assert report.all_passed is False and report.reasons
        with pytest.raises(ConflictError, match=GATE_NOT_PASSED):
            await evo.api.propose_to_owner(BUTLER, draft_id=draft_id, title="t", why_repeated="w")

    async def test_only_owner_decides(self) -> None:
        """管家与系统批不了、拒不了；主人批了就不能再批再拒；组织管理员能批组织的提议。"""
        evo, _ = self._setup()
        first = await self._proposal(evo)
        for scope in (BUTLER, SYSTEM):
            with pytest.raises(PermissionDeniedError):
                await evo.api.approve_proposal(scope, first.proposal_id)
            with pytest.raises(PermissionDeniedError):
                await evo.api.reject_proposal(scope, first.proposal_id)
        approved = await evo.api.approve_proposal(A, first.proposal_id)
        assert approved.state == "approved"
        for decide in (evo.api.approve_proposal, evo.api.reject_proposal):
            with pytest.raises(ConflictError):
                await decide(A, first.proposal_id)
        second = await self._proposal(evo, files=draft_files("1.1.0"))
        assert (await evo.api.reject_proposal(A, second.proposal_id)).state == "rejected"
        with pytest.raises(NotFoundError):
            await evo.api.approve_proposal(B, second.proposal_id)
        org = await self._proposal(evo, ORG)
        assert (await evo.api.approve_proposal(ORG, org.proposal_id)).state == "approved"

    async def test_rollback_restores_previous_version(self) -> None:
        """新版本的提议记着上一版；回退只许主人、退回上一版、只退一步。"""
        evo, _ = self._setup()
        first = await self._proposal(evo)
        await evo.api.approve_proposal(A, first.proposal_id)
        second = await self._proposal(evo, files=draft_files("1.1.0"))
        assert second.previous_version == "1.0.0"
        await evo.api.approve_proposal(A, second.proposal_id)
        with pytest.raises(PermissionDeniedError):
            await evo.api.rollback_capability(BUTLER, SKILL_ID)
        back = await evo.api.rollback_capability(A, SKILL_ID)
        assert (back.plugin_id, back.version, back.source) == (SKILL_ID, "1.0.0", "owner_forged")
        states = {p.version: p.state for p in await evo.api.list_proposals(A)}
        assert states == {"1.0.0": "approved", "1.1.0": "rolled_back"}
        with pytest.raises(ConflictError):
            await evo.api.rollback_capability(A, SKILL_ID)
        with pytest.raises(NotFoundError):
            await evo.api.rollback_capability(A, "own.skill.none")

    async def _seed_conversation(self, evo: EvolutionHarness) -> None:
        """主人甲的两轮对话，含人名、机构名、邮箱、手机号与密钥。"""
        await evo.remember(A, people=["王海峰"], organizations=["某某资本"])
        await evo.add_message(A, "m1", "owner", "帮我约王海峰，邮箱 wang@corp.cn，手机 13812345678")
        await evo.add_message(A, "m2", "butler", "好的。某某资本给的密钥 "
                              "sk-abcdef1234567890abcdef 我不会外发，王海峰那边我来约")

    async def test_preview_redacts_people_contacts_and_secrets(self) -> None:
        """预览里原串一个不剩，换成代号（同一个人同一个代号）；别的主人读不到这些消息。"""
        evo, _ = self._setup()
        await self._seed_conversation(evo)
        preview = await evo.api.preview_share(A, message_ids=["m1", "m2"])
        assert preview.preview_id.startswith("shr_")
        assert preview.message_ids == ("m1", "m2")
        assert preview.expires_at == T0 + timedelta(minutes=30)
        first, second = preview.turns
        assert (first.role, second.role) == ("owner", "butler")
        joined = first.redacted_text + second.redacted_text
        for raw in ("王海峰", "某某资本", "wang@corp.cn", "13812345678",
                    "sk-abcdef1234567890abcdef"):
            assert raw not in joined
        for code in ("[PERSON_1]", "[EMAIL_1]", "[PHONE_1]"):
            assert code in first.redacted_text
        for code in ("[ORG_1]", "[SECRET]", "[PERSON_1]"):
            assert code in second.redacted_text
        assert (first.replacements_count, second.replacements_count) == (3, 3)
        assert preview.redacted_entities == 6
        with pytest.raises(NotFoundError):
            await evo.api.preview_share(A, message_ids=["m1", "m9"])
        with pytest.raises(NotFoundError):
            await evo.api.preview_share(B, message_ids=["m1"])

    async def test_confirm_share_is_owner_only_and_expires(self) -> None:
        """管家代确认不行；主人确认交回轨迹号、预览用掉即作废；过期的不能确认。"""
        evo, clock = self._setup()
        await self._seed_conversation(evo)
        preview = await evo.api.preview_share(A, message_ids=["m1"])
        for scope in (BUTLER, SYSTEM):
            with pytest.raises(PermissionDeniedError):
                await evo.api.confirm_share(scope, preview_id=preview.preview_id)
        trajectory = await evo.api.confirm_share(A, preview_id=preview.preview_id)
        assert isinstance(trajectory, str) and trajectory
        with pytest.raises(NotFoundError):
            await evo.api.confirm_share(A, preview_id=preview.preview_id)
        stale = await evo.api.preview_share(A, message_ids=["m2"])
        clock.now = T0 + timedelta(minutes=31)
        with pytest.raises(ConflictError):
            await evo.api.confirm_share(A, preview_id=stale.preview_id)
        with pytest.raises(NotFoundError):
            await evo.api.confirm_share(A, preview_id="shr_none")
