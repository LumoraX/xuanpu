"""各上下文 api 的契约（规范第 7.7 节）：假实现跑各 ``*_suite.py`` 里的契约，另加值类型规则。

各线做出真实现后，在自己的测试里再继承同一个 ``XxxContract``（见规范第 7 节的对照表）。
"""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from server.contexts.governance.api import Record
from server.contexts.memory.api import Entity
from server.contexts.steward.commission.api import Blocker
from server.contexts.workshop.api import JobSpec
from server.kernel.errors import ConflictError
from server.kernel.scope import EXTERNAL_LABEL
from tests.contracts.agenda_suite import AgendaContract
from tests.contracts.commission_suite import CommissionContract
from tests.contracts.governance_suite import BUTLER, T0, GovernanceContract
from tests.contracts.memory_suite import MemoryContract, MemoryV2Contract, draft
from tests.contracts.vault_suite import VaultContract
from tests.contracts.workshop_suite import ARTISAN, WorkshopContract, WorkshopV2Contract
from tests.fakes.agenda import FakeAgenda
from tests.fakes.commission import FakeCommission
from tests.fakes.governance import FakeGovernance
from tests.fakes.memory import FakeMemory
from tests.fakes.scope import scope_for
from tests.fakes.vault import FakeVault
from tests.fakes.workshop import FakeWorkshop

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence
    from datetime import datetime

    from server.contexts.agenda.api import AgendaApi, CommitmentDue
    from server.contexts.governance.api import GovernanceApi, PendingDecision
    from server.contexts.memory.api import MemoryApi
    from server.contexts.steward.commission.api import CommissionApi
    from server.contexts.vault.api import VaultApi
    from server.contexts.workshop.api import ArtisanInfo, ConsultId, JobId, WorkshopApi
    from server.kernel.owner.ports import OwnerProfiles
    from server.kernel.scope import Label, Scope

A = scope_for("own_a")


# ---- 值类型规则 ----


def test_blocker_requires_three_parts() -> None:
    """卡点三项缺任何一项都拒绝。"""
    with pytest.raises(ValueError, match="卡点"):
        Blocker("", ("换法子",), "要密码")
    with pytest.raises(ValueError, match="卡点"):
        Blocker("连不上", (), "要密码")
    with pytest.raises(ValueError, match="卡点"):
        Blocker("连不上", ("换法子",), "")
    assert Blocker("连不上", ("换法子",), "要密码").reason == "连不上"


def test_external_assertion_only_pending() -> None:
    """含外部内容的草稿只能 pending。"""
    with pytest.raises(ValueError, match="pending"):
        draft(label=EXTERNAL_LABEL, provenance="owner_said")
    assert draft(label=EXTERNAL_LABEL, provenance="pending").provenance == "pending"


# ---- 假实现跑契约 ----


class TestFakeAgenda(AgendaContract):
    """``FakeAgenda`` 过事务契约。"""

    def make_agenda(self, profiles: OwnerProfiles,
                    clock: Callable[[], datetime]) -> AgendaApi:
        """造假事务。"""
        return FakeAgenda(profiles=profiles, clock=clock)

    async def seed_commitment(self, agenda: AgendaApi, scope: Scope,
                              commitment: CommitmentDue) -> None:
        """经测试入口放进承诺。"""
        assert isinstance(agenda, FakeAgenda)
        await agenda.add_commitment(scope, commitment)

    async def stored_label(self, agenda: AgendaApi, scope: Scope, ref: str) -> Label | None:
        """读文档上的标签。"""
        assert isinstance(agenda, FakeAgenda)
        return await agenda.stored_label(scope, ref)


class TestFakeCommission(CommissionContract):
    """``FakeCommission`` 过委托契约。"""

    def make_commission(self, clock: Callable[[], datetime]) -> CommissionApi:
        """造假委托。"""
        return FakeCommission(clock=clock)


class TestFakeGovernance(GovernanceContract):
    """``FakeGovernance`` 过治理契约。"""

    def make_governance(self) -> GovernanceApi:
        """造假治理。"""
        return FakeGovernance()

    async def seed_record(self, gov: GovernanceApi, scope: Scope, record: Record) -> None:
        """经测试入口放进留痕。"""
        assert isinstance(gov, FakeGovernance)
        await gov.add_record(scope, record)

    async def seed_decision(self, gov: GovernanceApi, scope: Scope,
                            decision: PendingDecision) -> None:
        """经测试入口放进待决。"""
        assert isinstance(gov, FakeGovernance)
        await gov.add_decision(scope, decision)

    async def undone(self, gov: GovernanceApi, scope: Scope) -> set[str]:
        """读已撤回的。"""
        assert isinstance(gov, FakeGovernance)
        return await gov.undone(scope)


async def test_fake_governance_rejects_duplicate_record_and_double_undo() -> None:
    """假实现的测试入口：重复的留痕 id 拒绝；同一个 undo_id 撤两次拒绝。"""
    gov = FakeGovernance()
    await gov.add_record(A, Record("r0", T0, BUTLER, "act", "做了", "u0"))
    with pytest.raises(ConflictError):
        await gov.add_record(A, Record("r0", T0, BUTLER, "act", "重复", None))
    await gov.undo(A, "u0")
    with pytest.raises(ConflictError):
        await gov.undo(A, "u0")


class TestFakeVault(VaultContract):
    """``FakeVault`` 过资料库契约。"""

    def make_vault(self) -> VaultApi:
        """造假资料库。"""
        return FakeVault()


class TestFakeMemory(MemoryContract, MemoryV2Contract):
    """``FakeMemory`` 过记忆契约。"""

    def make_memory(self, clock: Callable[[], datetime]) -> MemoryApi:
        """造假记忆。"""
        return FakeMemory(clock=clock)

    async def seed_entity(self, memory: MemoryApi, scope: Scope, entity: Entity) -> None:
        """经测试入口放进实体。"""
        assert isinstance(memory, FakeMemory)
        await memory.add_entity(scope, entity)


class TestFakeWorkshop(WorkshopContract, WorkshopV2Contract):
    """``FakeWorkshop`` 过工坊契约。"""

    def make_workshop(self, artisans: Sequence[ArtisanInfo]) -> WorkshopApi:
        """造假工坊。"""
        return FakeWorkshop(artisans=artisans)

    async def finish_job(self, ws: WorkshopApi, scope: Scope, job_id: JobId) -> None:
        """经测试入口推到 accepted。"""
        assert isinstance(ws, FakeWorkshop)
        await ws.set_state(scope, job_id, "accepted", artifact_ids=("art_x",))

    async def finish_consult(self, ws: WorkshopApi, scope: Scope, consult_id: ConsultId) -> None:
        """经测试入口把会诊推到 concluded。"""
        assert isinstance(ws, FakeWorkshop)
        await ws.finish_consult(scope, consult_id)


async def test_fake_workshop_records_spec() -> None:
    """假实现的测试入口：取回当初派出去的 JobSpec，推状态时带上成果。"""
    ws = FakeWorkshop(artisans=[ARTISAN])
    spec = JobSpec("art_1", "写周报", expected=("doc",))
    job = await ws.dispatch(A, spec)
    assert await ws.spec_of(A, job) == spec
    await ws.set_state(A, job, "accepted", artifact_ids=("art_x",))
    assert (await ws.status(A, job)).artifact_ids == ("art_x",)


def test_entity_value_type() -> None:
    """实体是冻结值类型，别名是元组。"""
    entity = Entity("ent_1", "person", "张三", ("老张",), EXTERNAL_LABEL)
    assert entity.aliases == ("老张",)
