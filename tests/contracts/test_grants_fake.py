"""用假实现跑长期授权的契约套件（契约稿第 5 节），外加治理公开类型的加法。"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

from server.contexts.governance.api import PendingDecision, Record
from server.kernel.scope import Actor
from tests.contracts.grants_suite import GrantsContract
from tests.fakes.governance import FakeGrantsApi

if TYPE_CHECKING:
    from collections.abc import Callable

    from server.contexts.agenda.api import AgendaApi
    from server.contexts.memory.api import MemoryApi
    from server.kernel.owner.ports import OwnerProfiles
    from server.kernel.storage.ports import Storage


class TestFakeGrants(GrantsContract):
    """``FakeGrantsApi`` 过长期授权契约。"""

    def make_grants(self, storage: Storage, agenda: AgendaApi, memory: MemoryApi,
                    clock: Callable[[], datetime], profiles: OwnerProfiles,
                    oc_actions: frozenset[str]) -> Any:
        """原样交给假实现。"""
        return FakeGrantsApi(storage, agenda, memory, clock=clock, profiles=profiles,
                             oc_actions=oc_actions)


def test_pending_decision_and_record_new_fields_default_none() -> None:
    """第 3 波追加的字段在末尾、默认 None：第一版的位置构造不受影响。"""
    t = datetime(2026, 12, 1, tzinfo=UTC)
    d = PendingDecision("dec_1", "回老周", t, None)
    assert (d.wait_until, d.on_silence, d.basis, d.draft_ref, d.action) == (None,) * 5
    r = Record("rec_1", t, Actor("butler", "butler"), "outbound.send_mail", "发信", None)
    assert r.basis is None
    assert Record("rec_2", t, r.actor, "a", "s", None, basis="grant").basis == "grant"
