"""记忆的假实现：断言与实体按主人隔离；``forget`` 真删。

第 3 波的加法（契约稿第 9.1 节）：关系由生效的 ``rel.*`` 断言与值以 ``ent_`` 开头的 ``works_at`` 断言现算，
两个方向都可走，``relation_id`` 恒为 ``None``；只认与作用域同一隔间的断言；矛盾只看本文件的
谓词表的 ``single_valued``（``FAKE_SINGLE_VALUED`` 由它算出）；``semantic`` 等于 ``find(text=…)``，
``semantic_mode`` 恒为 ``"text"``。
"""

from __future__ import annotations

import hashlib
from dataclasses import replace
from datetime import UTC, datetime
from itertools import count
from typing import TYPE_CHECKING, Literal

from server.contexts.memory.api import (
    Assertion,
    AssertionDraft,
    Contradiction,
    Entity,
    Relation,
    SubjectRef,
)
from server.contexts.memory.domain.model import SELF_ID
from server.contexts.memory.domain.predicates import (
    PREDICATES,
    is_preference,
    is_single_valued,
    normalize_predicate,
)
from server.kernel.errors import NotFoundError
from server.kernel.scope import Label
from server.kernel.storage.memory import MemoryStorage
from tests.fakes.docbox import DocBox

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable

    from server.contexts.memory.api import Provenance
    from server.kernel.scope import Scope

FAKE_SINGLE_VALUED = frozenset(p for p in PREDICATES if is_single_valued(p))
"""假实现认的单值谓词：以谓词表为准（开工前收口 C7；N5 定 ``occupation`` 不算单值）。"""

_PROVENANCE_RANK: dict[str, int] = {"owner_said": 0, "verified": 1, "inferred": 2, "pending": 3}
"""出处由强到弱。"""
_TRUST_RANK: dict[str, int] = {"owner": 0, "verified": 1, "inferred": 2, "external": 3}
"""可信度由宽到严。"""
_SENSITIVITY_RANK: dict[str, int] = {"normal": 0, "private": 1, "secret": 2}
"""敏感度由宽到严。"""
MAX_HOPS = 3


def _weakest(items: Iterable[Assertion]) -> Provenance:
    """路径上最弱的出处。"""
    return max((a.provenance for a in items), key=lambda p: _PROVENANCE_RANK[p])


def _strictest(scope: Scope, items: Iterable[Assertion]) -> Label:
    """路径上最严的标签（可信度、敏感度各取最严）。"""
    labels = [a.label for a in items]
    trust = max((lb.trust for lb in labels), key=lambda t: _TRUST_RANK[t])
    sensitivity = max((lb.sensitivity for lb in labels), key=lambda s: _SENSITIVITY_RANK[s])
    return Label(scope.compartment, trust, sensitivity)


def _is_edge(a: Assertion) -> bool:
    """是不是边：主语是实体 id，谓词 ``rel.*``，或 ``works_at`` 且值是实体 id（``ent_`` 开头）。"""
    if not isinstance(a.subject, str):
        return False
    return a.predicate.startswith("rel.") or (a.predicate == "works_at"
                                              and a.value.startswith("ent_"))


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
                       limit: int = 20, include_inactive: bool = False) -> list[Entity]:
        """按种类与名字（含别名）找实体。"""
        items = [e for e in await self._entities.all(scope)
                 if (include_inactive or e.state == "active")
                 and (kind is None or e.kind == kind)
                 and (q is None or q in e.name or any(q in a for a in e.aliases))]
        return items[:limit]

    async def entity(self, scope: Scope, entity_id: str) -> Entity | None:
        """按 id 取实体。"""
        found: Entity | None = await self._entities.get(scope, entity_id)
        return found

    async def add_entity(self, scope: Scope, entity: Entity) -> None:
        """测试用：放进一个实体。"""
        await self._entities.put(scope, entity.id, entity, label=entity.label)

    async def _live(self, scope: Scope) -> list[Assertion]:
        """生效的、与作用域同一隔间的断言（第 3 波的四个方法都只看这些）。"""
        items: list[Assertion] = await self._assertions.all(scope)
        return [a for a in items
                if a.state == "active" and a.label.compartment == scope.compartment]

    async def _entity_name(self, scope: Scope, entity_id: str) -> str:
        """实体名；不认识的就用 id。"""
        found = await self.entity(scope, entity_id)
        return found.name if found is not None else entity_id

    async def _starts(self, scope: Scope, entity_id: str | None, text: str | None) -> list[str]:
        """查关系的起点：给了 id 就是它；给了文字就是名字或别名恰好相同的实体。"""
        if entity_id is not None:
            return [entity_id]
        key = (text or "").strip()
        return [e.id for e in await self._entities.all(scope)
                if key and (e.name == key or key in e.aliases)]

    async def related(self, scope: Scope, *, entity_id: str | None = None, text: str | None = None,
                      hops: int = 2, limit: int = 20) -> list[Relation]:
        """从起点按边广度优先走 ``hops`` 跳；每个实体只在最近的一跳出现一次。

        假实现的约定：``subject_*`` 是起点，``predicate`` 是最后一条边的谓词，``assertion_ids`` 是整条路径的。
        """
        if (entity_id is None) == (text is None):
            raise ValueError("entity_id 与 text 必须给且只给一个")
        if not 1 <= hops <= MAX_HOPS:
            raise ValueError("hops 要在 1..3")
        edges = [a for a in await self._live(scope) if _is_edge(a)]
        out: list[Relation] = []
        for start in await self._starts(scope, entity_id, text):
            out.extend(await self._walk(scope, start, edges, hops))
        out.sort(key=lambda r: (r.hops, -len(r.assertion_ids), r.object_id))
        return out[:limit]

    async def _walk(self, scope: Scope, start: str, edges: list[Assertion],
                    hops: int) -> list[Relation]:
        """从一个起点广度优先走。"""
        seen: set[str] = {start}
        frontier: list[tuple[str, tuple[Assertion, ...]]] = [(start, ())]
        out: list[Relation] = []
        for hop in range(1, hops + 1):
            nxt: list[tuple[str, tuple[Assertion, ...]]] = []
            for node, path in frontier:
                for a in edges:
                    ends = (str(a.subject), a.value)
                    if node not in ends:
                        continue
                    other = ends[1] if ends[0] == node else ends[0]
                    if other in seen:
                        continue
                    seen.add(other)
                    nxt.append((other, (*path, a)))
            for other, path in nxt:
                out.append(Relation(
                    subject_id=start, subject_name=await self._entity_name(scope, start),
                    predicate=path[-1].predicate, object_id=other,
                    object_name=await self._entity_name(scope, other),
                    assertion_ids=tuple(a.id for a in path), provenance=_weakest(path),
                    hops=hop, label=_strictest(scope, path)))
            frontier = nxt
        return out

    async def semantic(self, scope: Scope, text: str, *, limit: int = 20) -> list[Assertion]:
        """没有向量：等于 ``find(text=…)``。"""
        return await self.find(scope, text=text, limit=limit)

    async def semantic_mode(self, scope: Scope) -> Literal["vector", "text"]:
        """恒为 ``text``。"""
        return "text"

    async def contradictions(self, scope: Scope, *, subject: str | None = None,
                             state: Literal["open", "resolved", "all"] = "open"
                             ) -> list[Contradiction]:
        """同主语、同单值谓词、都生效、值不同的现算出来；假实现没有已解决的。"""
        if state == "resolved":
            return []
        groups: dict[tuple[str, str], list[Assertion]] = {}
        for a in await self._live(scope):
            if a.predicate in FAKE_SINGLE_VALUED and isinstance(a.subject, str):
                groups.setdefault((a.subject, a.predicate), []).append(a)
        out: list[Contradiction] = []
        for (subject_id, predicate), items in sorted(groups.items()):
            if subject is not None and subject != subject_id:
                continue
            if len({a.value for a in items}) < 2:  # 至少两个不同的值才算矛盾
                continue
            digest = hashlib.sha256(f"{subject_id}|{predicate}".encode()).hexdigest()[:16]
            out.append(Contradiction(
                id=f"ctr_{digest}", subject_id=subject_id, predicate=predicate,
                assertion_ids=tuple(a.id for a in items), values=tuple(a.value for a in items),
                found_at=max(a.recorded_at for a in items), state="open", kept_assertion_id=None,
                label=_strictest(scope, items),
                subject_name=await self._entity_name(scope, subject_id)))
        return out
