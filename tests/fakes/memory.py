"""记忆的假实现：断言与实体按主人隔离；``forget`` 真删。"""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime
from itertools import count
from typing import TYPE_CHECKING

from server.contexts.memory.api import Assertion, AssertionDraft, Entity, SubjectRef
from server.contexts.memory.domain.model import SELF_ID
from server.contexts.memory.domain.predicates import is_preference, normalize_predicate
from server.kernel.errors import NotFoundError
from server.kernel.storage.memory import MemoryStorage
from tests.fakes.docbox import DocBox

if TYPE_CHECKING:
    from collections.abc import Callable

    from server.kernel.scope import Scope


def _name(subject: str | SubjectRef) -> str:
    """主体的比较名：``self`` 一律是 ``self``，其余 ``SubjectRef`` 取名字，字符串原样。"""
    if isinstance(subject, SubjectRef):
        return "self" if subject.kind == "self" else subject.name
    return subject


class FakeMemory:
    """内存版 ``MemoryApi``。"""

    def __init__(self, storage: MemoryStorage | None = None, *,
                 clock: Callable[[], datetime] | None = None) -> None:
        """可共用存储与注入时钟。"""
        storage = storage or MemoryStorage()
        self._assertions = DocBox(storage, "memory_assertions")
        self._entities = DocBox(storage, "memory_entities")
        self._clock = clock or (lambda: datetime.now(UTC))
        self._ids = count(1)

    async def record(self, scope: Scope, draft: AssertionDraft) -> Assertion:
        """记下一条，状态 active。

        谓词同真实现先归到谓词表（``normalize_predicate``）。主语是字符串时同真实现，只认实体 id（``self`` 也算主人自己）：不认识的抛 ``NotFoundError``
        （I1：假实现曾收下任意字符串，盖住了管家把「主人」、事项目标原样当主语的缺口）。
        """
        subject = draft.subject
        if isinstance(subject, str) and subject not in ("self", SELF_ID) \
                and await self._entities.get(scope, subject) is None:
            raise NotFoundError("主语实体不存在")
        draft = replace(draft, predicate=normalize_predicate(draft.predicate))
        n = next(self._ids)
        fields = {k: getattr(draft, k) for k in draft.__dataclass_fields__}
        item = Assertion(**fields, id=f"asr_{n}", recorded_at=self._clock(), state="active",
                         revision_id=f"rev_{n}_1")
        await self._assertions.put(scope, item.id, item, label=draft.label)
        return item

    async def find(self, scope: Scope, *, subject: str | SubjectRef | None = None,
                   text: str | None = None, limit: int = 20,
                   include_inactive: bool = False) -> list[Assertion]:
        """找 active 的断言：主体名相同、值或谓词含文字；``include_inactive`` 为真时不限状态。"""
        items: list[Assertion] = await self._assertions.all(scope)
        hits = [a for a in items if (include_inactive or a.state == "active")
                and (subject is None or _name(a.subject) == _name(subject))
                and (text is None or text in a.value or text in a.predicate)]
        return sorted(hits, key=lambda a: a.recorded_at)[:limit]

    async def correct(self, scope: Scope, assertion_id: str, new_value: str) -> Assertion:
        """旧的标 corrected，新开一条 active 并换修订号。"""
        old: Assertion | None = await self._assertions.get(scope, assertion_id)
        if old is None or old.state != "active":
            raise NotFoundError(f"没有可改正的断言 {assertion_id}")
        n = next(self._ids)
        new = replace(old, id=f"asr_{n}", value=new_value, recorded_at=self._clock(),
                      revision_id=f"rev_{n}_2")
        await self._assertions.put(scope, old.id, replace(old, state="corrected"), label=old.label)
        await self._assertions.put(scope, new.id, new, label=new.label)
        return new

    async def forget(self, scope: Scope, assertion_id: str) -> None:
        """真删。"""
        if await self._assertions.get(scope, assertion_id) is None:
            raise NotFoundError(f"没有断言 {assertion_id}")
        await self._assertions.delete(scope, assertion_id)

    async def preferences(self, scope: Scope) -> list[Assertion]:
        """主体是主人自己、谓词是偏好（``prefers`` 或 ``pref.``，同真实现）的有效断言。"""
        return [a for a in await self.find(scope, subject="self")
                if is_preference(a.predicate)]

    async def entities(self, scope: Scope, *, kind: str | None = None, q: str | None = None,
                       limit: int = 20) -> list[Entity]:
        """按种类与名字（含别名）找实体。"""
        items = [e for e in await self._entities.all(scope)
                 if (kind is None or e.kind == kind)
                 and (q is None or q in e.name or any(q in a for a in e.aliases))]
        return items[:limit]

    async def entity(self, scope: Scope, entity_id: str) -> Entity | None:
        """按 id 取实体。"""
        found: Entity | None = await self._entities.get(scope, entity_id)
        return found

    async def add_entity(self, scope: Scope, entity: Entity) -> None:
        """测试用：放进一个实体。"""
        await self._entities.put(scope, entity.id, entity, label=entity.label)
