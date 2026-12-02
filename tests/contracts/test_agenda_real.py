"""L4 的真实现跑 ``AgendaContract``：事务经命令总线写、按主人时区算今天、撞车两两比较。"""

from __future__ import annotations

from dataclasses import replace
from typing import TYPE_CHECKING

from server.contexts.agenda.application.store import AgendaStore, Put, commit
from server.contexts.agenda.domain.records import CommitmentRecord
from server.kernel.scope import OWNER_LABEL
from tests.contracts.agenda_suite import AgendaContract
from tests.server.agenda.harness import Harness

if TYPE_CHECKING:
    from collections.abc import Callable
    from datetime import datetime

    from server.contexts.agenda.api import AgendaApi, CommitmentDue
    from server.contexts.agenda.application.ports import AgendaPorts
    from server.kernel.owner.ports import OwnerProfiles
    from server.kernel.scope import Label, Scope


class _ContractHarness(Harness):
    """契约给的主人资料与时钟换进夹具里。"""

    def __init__(self, profiles: OwnerProfiles, clock: Callable[[], datetime]) -> None:
        """其余假端口照常。"""
        super().__init__()
        self._contract_profiles = profiles
        self._contract_clock = clock

    def ports(self) -> AgendaPorts:
        """端口包里的主人资料与时钟用契约给的。"""
        return replace(super().ports(), profiles=self._contract_profiles,
                       clock=self._contract_clock)


class TestRealAgenda(AgendaContract):
    """``AgendaService`` 过 ``AgendaApi`` 的契约。"""

    def make_agenda(self, profiles: OwnerProfiles,
                    clock: Callable[[], datetime]) -> AgendaApi:
        """一套新的假端口，装上事务的命令与查询（到点处理器契约用不着）。"""
        self.harness = _ContractHarness(profiles, clock)
        return self.harness.install(timers=False)

    async def seed_commitment(self, agenda: AgendaApi, scope: Scope,
                              commitment: CommitmentDue) -> None:
        """直接写一份承诺文档（真实现里它经 ``agenda.record_commitment`` 记下）。"""
        record = CommitmentRecord(
            id=commitment.id, direction="promised_to_owner",
            counterpart=commitment.counterparty or "", counterpart_entity=None,
            what=commitment.title, due_at=commitment.due_at, status="open", matter_id=None,
            source_message_id=None)
        await commit(self.harness.storage, scope,
                     puts=[Put("commitment", record.id, record.to_body(),
                                   commitment.label or OWNER_LABEL, None)])

    async def stored_label(self, agenda: AgendaApi, scope: Scope, ref: str) -> Label | None:
        """读回文档上的标签。"""
        return await AgendaStore(self.harness.storage).label_of(scope, ref)
