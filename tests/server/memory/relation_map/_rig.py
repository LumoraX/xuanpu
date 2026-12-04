"""N5 测试的共用环境：内存存储上的真 ``MemoryService``，关系版图投影开着。"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from itertools import count
from typing import TYPE_CHECKING, Any

from server.contexts.memory.adapters.map_docs import CONTRADICTIONS, RELATIONS
from server.contexts.memory.api import AssertionDraft, SubjectRef
from server.contexts.memory.application.service import MemoryService
from server.kernel.scope import EXTERNAL_LABEL, OWNER_LABEL
from server.kernel.storage.memory import MemoryStorage
from tests.fakes.scheduler import FakeClock
from tests.fakes.scope import scope_for

if TYPE_CHECKING:
    from server.contexts.memory.api import Assertion, Provenance
    from server.kernel.scope import Label, Scope
    from server.kernel.storage.ports import Document

T0 = datetime(2026, 9, 1, 9, 0, tzinfo=UTC)
A, B = scope_for("own_a"), scope_for("own_b")


class Rig:
    """一套记忆：``clock`` 可推进，每读一次往后走一微秒。"""

    def __init__(self, *, relation_map: bool = True, **kw: Any) -> None:
        """造存储与服务。"""
        self.clock = FakeClock(T0)
        ticks = count(1)

        def now() -> datetime:
            """假时钟加递增微秒。"""
            return self.clock.now + timedelta(microseconds=next(ticks))

        self.now = now
        self.st = MemoryStorage(clock=now)
        self.mem = MemoryService(storage=lambda: self.st, clock=now, relation_map=relation_map,
                                 **kw)

    async def say(self, subject: str, predicate: str, value: str, *, scope: Scope = A,
                  provenance: Provenance = "owner_said", label: Label = OWNER_LABEL,
                  kind: str = "person", **kw: Any) -> Assertion:
        """记一条：主语是名字（按种类引用）或实体 id。"""
        subj: str | SubjectRef = subject if subject.startswith("ent_") \
            else SubjectRef(kind, subject)  # type: ignore[arg-type]
        source = "observation" if label.trust == "external" else "conversation"
        return await self.mem.record(scope, AssertionDraft(
            subject=subj, predicate=predicate, value=value, provenance=provenance,
            source_kind=source, source_ref=None, label=label, **kw))

    async def heard(self, subject: str, predicate: str, value: str, **kw: Any) -> Assertion:
        """记一条外面来的（待核实、外部标签）。"""
        return await self.say(subject, predicate, value, provenance="pending",
                              label=EXTERNAL_LABEL, **kw)

    async def docs(self, collection: str, scope: Scope = A) -> list[Document]:
        """某集合里这位主人的全部文档。"""
        page = await self.st.documents.query(scope, collection, limit=500)
        return page.items

    async def edges(self, scope: Scope = A) -> list[Document]:
        """全部边。"""
        return await self.docs(RELATIONS, scope)

    async def ctrs(self, scope: Scope = A) -> list[Document]:
        """全部矛盾文档。"""
        return await self.docs(CONTRADICTIONS, scope)

    async def entity_id(self, name: str, scope: Scope = A) -> str:
        """按名字取唯一实体的 id。"""
        (e,) = await self.mem.entities_svc.by_name(scope, name)
        return e.id

    async def entity_id_or_new(self, name: str, scope: Scope = A) -> str:
        """按名字取实体 id，没有就建一个人。"""
        found = await self.mem.entities_svc.by_name(scope, name)
        if found:
            return found[0].id
        e = await self.mem.entities_svc.create(scope, kind="person", name=name, label=OWNER_LABEL)
        return e.id

    def events(self, type_: str, scope: Scope = A) -> list[dict[str, Any]]:
        """这位主人已提交的某类事件的载荷。"""
        return [e.payload for e in self.st.state.events.get(scope.owner_id, [])
                if e.type == type_]

    async def at(self, when: datetime) -> None:
        """把时钟推到 ``when``（只能往后）。"""
        await self.clock.advance((when - self.clock.now).total_seconds())
