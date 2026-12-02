"""头几天的导入：连了的通讯录、主人上传的 vCard / CSV、TXT / MD 笔记，以及整批忘掉（设计稿 5.7）。

一次导入是一批（文档 ``memory.import_batch``），整批一个事务：批文档、这一批建的全部实体、
断言、笔记与 ``ImportCompleted`` 事件同提交；读外部（资料库、通讯录来源）在开事务之前。
``batch_id`` 由调用方给（命令层先向 L6 登记撤回再导入），已存在就抛 ``ConflictError``——
新建绝不覆盖已有记录。

- **连了通讯录**：只建人物实体（名字与 ``external_refs``），标签用 ``Contact.label``；电话、邮箱、
  公司一概不存，数据留在对方（ADR 0034 第 9 条）。已有同一 external_ref 的实体跳过、不改它。
- **vCard / CSV**：每位联系人新建一个人物实体——同名人物已存在也另建一个，导入不合并，
  合并由主人做；公司按名字精确找组织实体（同名不止一个时取最早建的），找不到就建，
  ``works_at`` 的值是它的 id；其余资料各记成一条 ``owner_said`` 断言（``source_kind="import"``、
  ``source_ref`` 是文件 id、主人标签）。值过不了 ``check_draft`` 的那一项跳过并计入
  ``ImportResult.skipped``（只记数，不记值），解析器丢掉的行也计入。
- **笔记**：只收 ``text/plain``、``text/markdown``，单文件与每人份数的上限沿用旧知识库；切块后
  每块一条 ``memory.note`` 文档并进 ``memory.note`` 检索（``fields`` 只放文件 id）。笔记不是断言。
- **整批忘掉**：一个事务里忘掉这一批建的断言、实体（连同以它为主语或值指向它的全部断言，以及
  并进它的实体）、笔记与批文档；已经被单独忘掉的成员跳过。发一条 ``AssertionForgotten``
  （``target_id`` 是批 id，带去重后的全部撤回句柄）与每个实体一条 ``EntityForgotten``。

别的主人的批 id、文件 id 一律 ``NotFoundError``（存储与资料库都按主人隔离）。
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, cast

from ulid import ULID

from server.contexts.memory.adapters.documents import BATCHES, ImportBatch, MemoryDocuments, Note
from server.contexts.memory.adapters.index import NS_ENTITY, NS_NOTE, MemoryIndex
from server.contexts.memory.api import AssertionDraft
from server.contexts.memory.application._assertions import payload
from server.contexts.memory.domain.contacts_parse import (
    MAX_IMPORT_BYTES,
    MAX_IMPORT_ITEMS,
    parse_contacts_file,
)
from server.contexts.memory.domain.errors import MemoryLimitReached
from server.contexts.memory.domain.model import MAX_VALUE
from server.contexts.memory.domain.names import normalize
from server.contexts.memory.domain.provenance import check_draft
from server.contexts.memory.events import AssertionForgotten, EntityForgotten, ImportCompleted
from server.contexts.memory.knowledge.service import MAX_FILE_BYTES, MAX_SOURCES, chunk, extract
from server.kernel.connectors.sources import SourceNotConnected
from server.kernel.errors import ConflictError, InvalidRequestError, NotFoundError
from server.kernel.scope import Label

if TYPE_CHECKING:
    from collections.abc import Iterable

    from server.contexts.memory.adapters.documents import ImportKind, Versioned
    from server.contexts.memory.application import Clock, Limits, Provider
    from server.contexts.memory.application.entities import Entities
    from server.contexts.memory.application.ledger import Ledger
    from server.contexts.memory.domain.model import AssertionRecord, EntityRecord
    from server.contexts.vault.api import VaultApi
    from server.kernel.connectors.sources import Contact, ContactSource, SourceDirectory
    from server.kernel.scope import Scope
    from server.kernel.storage.ports import Storage, UnitOfWork

__all__ = ["NOTE_TYPES", "ImportResult", "Imports", "NoteHit", "new_batch_id", "profile_facts"]

NOTE_TYPES = frozenset({"text/plain", "text/markdown"})
"""笔记只收的两种文件类型。"""
EXCERPT_CHARS = 200
"""``search_notes`` 摘录最长字数。"""
_EXCERPT_LEAD = 40
"""摘录从命中处往前多带几个字。"""
_IM_KINDS = frozenset({"wechat", "feishu", "qq"})
_KEY = re.compile(r"[a-z0-9_]+")


def new_batch_id() -> str:
    """新导入批 id：``imp_`` 加 ULID（命令层先拿它登记撤回，再调导入）。"""
    return f"imp_{ULID()}"


def _new_note_id() -> str:
    """新笔记块 id：``note_`` 加 ULID。"""
    return f"note_{ULID()}"


@dataclass(frozen=True)
class ImportResult:
    """一批导入建了多少：实体、断言、笔记块；``skipped`` 是没能记下的项数（只记数，不记值）。"""

    batch_id: str
    entities: int
    assertions: int
    notes: int
    skipped: int


@dataclass(frozen=True)
class NoteHit:
    """笔记检索的一条命中：笔记块 id、来源文件 id 与文件名、不超过 200 字的摘录。"""

    id: str
    file_id: str
    name: str
    excerpt: str


@dataclass
class _Tally:
    """一批导入过程中的累积：建了的 id（断言 id 去重保序）与跳过的项数。"""

    entity_ids: list[str] = field(default_factory=list)
    assertion_ids: dict[str, None] = field(default_factory=dict)
    note_ids: list[str] = field(default_factory=list)
    skipped: int = 0


@dataclass
class _FileRun:
    """导入一份通讯录文件时各联系人共用的：批 id、文件 id、主人标签、本批已解析的组织、累积。"""

    batch_id: str
    file_id: str
    label: Label
    orgs: dict[str, str] = field(default_factory=dict)
    tally: _Tally = field(default_factory=_Tally)


# ---- 名片字段 → 谓词与值（纯函数） ----


def _birthday(birth: dict[str, Any]) -> str:
    """生日写成 ISO 风格：缺年份用 ``--MM-DD``，只知年份或年月就写到那一位；农历加前缀。"""
    year = f"{birth['year']:04d}" if birth["year"] is not None else "-"
    if birth["month"] is None:
        text = year
    elif birth["day"] is None:
        text = f"{year}-{birth['month']:02d}"
    else:
        text = f"{year}-{birth['month']:02d}-{birth['day']:02d}"
    return f"农历 {text}" if birth["calendar"] == "lunar" else text


def _contact_fact(entry: dict[str, Any]) -> tuple[str, str]:
    """一条联系方式：电话、邮箱各一个谓词；即时通讯记 ``contact.im``（值带种类）；其余记备注。"""
    kind, value = entry["kind"], str(entry["value"])
    if kind in ("phone", "email"):
        return f"contact.{kind}", value
    if kind in _IM_KINDS:
        return "contact.im", f"{kind}:{value}"
    return "note.contact", value


def _extra_text(raw: Any) -> str:
    """扩展字段的值转文字：列表用顿号连，布尔写 true / false。"""
    if isinstance(raw, list):
        return "、".join(str(x) for x in raw)
    if isinstance(raw, bool):
        return "true" if raw else "false"
    return str(raw)


def _extra_fact(key: str, raw: Any) -> tuple[str, str]:
    """扩展字段：住址记 ``contact.address``；键能做谓词后缀就 ``note.extra.<键>``，否则键写进值。"""
    value = _extra_text(raw)
    slug = key.strip().casefold()
    if slug == "address":
        return "contact.address", value
    if _KEY.fullmatch(slug):
        return f"note.extra.{slug}", value
    return "note.extra", f"{key}：{value}"


def profile_facts(profile: dict[str, Any]) -> list[tuple[str, str]]:
    """解析器交出的名片（``PersonProfile`` 字典）→（谓词，值）列表；不含组织（要先解析成实体）。

    空值原样留在列表里，由调用方跳过（字段没填不算跳过）。
    """
    facts = [("title", profile["title"]), ("department", profile["department"]),
             ("city", profile["city"])]
    if profile["gender"] != "unknown":
        facts.append(("gender", profile["gender"]))
    if profile["birth"] is not None:
        facts.append(("birthday", _birthday(profile["birth"])))
    facts.extend(_contact_fact(e) for e in profile["contacts"])
    facts.extend(_extra_fact(k, v) for k, v in profile["extra"].items())
    facts.append(("note.summary", profile["summary"]))
    facts.extend(("note.tags", tag) for tag in profile["tags"])
    return facts


def _excerpt(text: str, query: str) -> str:
    """笔记摘录：从第一个检索词命中处往前带几个字，最长 ``EXCERPT_CHARS``。"""
    term = query.split()[0].casefold()
    pos = text.casefold().find(term)
    start = max(0, pos - _EXCERPT_LEAD) if pos >= 0 else 0
    return text[start:start + EXCERPT_CHARS].strip()


def _check_batch_id(batch_id: str) -> None:
    """批 id 不能是空白。"""
    if not batch_id.strip():
        raise InvalidRequestError("导入批 id 不能为空")


def _owner(scope: Scope) -> Label:
    """本隔间的主人标签。"""
    return Label(scope.compartment, "owner")


class Imports:
    """通讯录与笔记的导入、笔记检索、整批忘掉。"""

    def __init__(self, *, storage: Provider[Storage], clock: Clock, limits: Limits,
                 entities: Entities, ledger: Ledger, vault: Provider[VaultApi],
                 sources: Provider[SourceDirectory]) -> None:
        """注入存储、时钟、上限、实体服务、账本、资料库与来源目录（后三者延迟取）。"""
        self._storage = storage
        self._clock = clock
        self._limits = limits
        self._entities = entities
        self._ledger = ledger
        self._vault = vault
        self._sources = sources
        self._docs = MemoryDocuments()

    def _index(self) -> MemoryIndex:
        """当前存储的检索（事务开着时写索引属于这个事务）。"""
        return MemoryIndex(self._storage().index)

    # ---- 批的开头与收尾 ----

    async def _claim_in(self, uow: UnitOfWork, scope: Scope, batch_id: str) -> None:
        """批 id 已用过就抛 ``ConflictError``（新建绝不覆盖已有记录）。"""
        if await self._docs.batch(uow.documents, scope, batch_id) is not None:
            raise ConflictError("这个导入批 id 已用过")

    async def _finish_in(self, uow: UnitOfWork, scope: Scope, *, batch_id: str,
                         kind: ImportKind, file_id: str | None, source_id: str | None,
                         tally: _Tally, undo_id: str | None) -> ImportResult:
        """写批文档（只新建）与 ``ImportCompleted``（只记数），交回结果。"""
        batch = ImportBatch(
            id=batch_id, kind=kind, file_id=file_id, source_id=source_id,
            entity_ids=tuple(tally.entity_ids), assertion_ids=tuple(tally.assertion_ids),
            note_ids=tuple(tally.note_ids), created_at=self._clock(),
            undo_ids=() if undo_id is None else (undo_id,))
        await self._docs.put_batch(uow, scope, batch, label=_owner(scope), expected_version=None)
        result = ImportResult(batch_id=batch_id, entities=len(tally.entity_ids),
                              assertions=len(tally.assertion_ids), notes=len(tally.note_ids),
                              skipped=tally.skipped)
        uow.events.append("memory.ImportCompleted", payload(ImportCompleted(
            batch_id=batch_id, kind=kind, entities=result.entities,
            assertions=result.assertions, notes=result.notes)), label=_owner(scope))
        return result

    # ---- 连了的通讯录 ----

    async def contacts_from_source(self, scope: Scope, *, batch_id: str,
                                   undo_id: str | None = None) -> ImportResult:
        """从以它为准的通讯录读人，每人建一个只带名字与 external_refs 的人物实体。

        Raises:
            SourceNotConnected: 主人没连通讯录。
            ConflictError: 批 id 已用过。
            MemoryLimitReached: 实体数到了上限（整批回滚）。
        """
        _check_batch_id(batch_id)
        source_id, contacts = await self._read_contacts(scope)
        async with self._storage().unit_of_work(scope) as uow:
            await self._claim_in(uow, scope, batch_id)
            known = await self._known_refs(uow, scope)
            tally = _Tally()
            for contact in contacts:
                await self._source_person_in(uow, scope, contact, known, tally)
            result = await self._finish_in(uow, scope, batch_id=batch_id, kind="contacts",
                                           file_id=None, source_id=source_id, tally=tally,
                                           undo_id=undo_id)
        return result

    async def _read_contacts(self, scope: Scope) -> tuple[str, list[Contact]]:
        """以它为准的通讯录来源 id 与其中的人（最多 ``MAX_IMPORT_ITEMS`` 位）。"""
        directory = self._sources()
        source_id = await directory.primary(scope, "contact")
        if source_id is None:
            raise SourceNotConnected("contact")
        source = directory.get(source_id)
        if not callable(getattr(source, "list_contacts", None)):
            # 来源目录登记错了种类：是接线的 bug，不能当作没连
            raise TypeError("以它为准的通讯录来源不是 ContactSource")
        contacts = await cast("ContactSource", source).list_contacts(scope,
                                                                     limit=MAX_IMPORT_ITEMS)
        return source_id, contacts

    async def _known_refs(self, uow: UnitOfWork, scope: Scope) -> set[str]:
        """本主人全部人物实体已挂的 external_refs（含已合并的）。"""
        rows = await self._docs.all_entities(uow.documents, scope, where={"kind": "person"})
        return {ref for e, _ in rows for ref in e.external_refs}

    async def _source_person_in(self, uow: UnitOfWork, scope: Scope, contact: Contact,
                                known: set[str], tally: _Tally) -> None:
        """一位来源里的人：已有同 ref 的跳过；名字空白或超长计入 skipped；否则建实体。"""
        ref = f"{contact.source_id}:{contact.external_id}"
        if ref in known:
            return
        name = contact.name.strip()
        if not name or len(name) > MAX_VALUE:
            tally.skipped += 1
            return
        # 只存名字与回到对方那一条的引用；电话、邮箱、公司不复制
        e = await self._entities.create_in(uow, scope, kind="person", name=name,
                                           external_refs=(ref,), label=contact.label)
        known.add(ref)
        tally.entity_ids.append(e.id)

    # ---- vCard / CSV ----

    async def contacts_from_file(self, scope: Scope, file_id: str, *, batch_id: str,
                                 undo_id: str | None = None) -> ImportResult:
        """读资料库里主人的 vCard / CSV：每人新建一个人物实体，资料记成主人说的断言。

        Raises:
            NotFoundError: 本主人的资料库里没有这个文件。
            InvalidRequestError: 文件超 5 MiB、超 1000 位联系人、格式或编码认不出。
            ConflictError: 批 id 已用过。
            MemoryLimitReached: 实体数或断言数到了上限（整批回滚）。
        """
        _check_batch_id(batch_id)
        content = await self._vault().get(scope, file_id)
        if len(content.data) > MAX_IMPORT_BYTES:
            raise InvalidRequestError("通讯录文件不能超过 5 MiB")
        parsed = parse_contacts_file(content.data, filename=content.ref.name)
        if len(parsed.items) > MAX_IMPORT_ITEMS:
            raise InvalidRequestError(f"单次最多导入 {MAX_IMPORT_ITEMS} 位联系人")
        run = _FileRun(batch_id=batch_id, file_id=file_id, label=_owner(scope))
        run.tally.skipped = parsed.skipped_count
        async with self._storage().unit_of_work(scope) as uow:
            await self._claim_in(uow, scope, batch_id)
            for item in parsed.items:
                await self._file_person_in(uow, scope, item.profile, run)
            result = await self._finish_in(uow, scope, batch_id=batch_id, kind="contacts",
                                           file_id=file_id, source_id=None, tally=run.tally,
                                           undo_id=undo_id)
        return result

    async def _file_person_in(self, uow: UnitOfWork, scope: Scope, profile: dict[str, Any],
                              run: _FileRun) -> None:
        """一位联系人：新建人物实体（同名也另建），公司解析成组织，其余资料逐项记断言。"""
        person = await self._entities.create_in(
            uow, scope, kind="person", name=profile["name"], aliases=profile["aliases"],
            label=run.label)
        run.tally.entity_ids.append(person.id)
        facts = profile_facts(profile)
        org_name = str(profile["organization"]).strip()
        if org_name:
            facts.insert(0, ("works_at", await self._org_in(uow, scope, org_name, run)))
        for predicate, value in facts:
            await self._fact_in(uow, scope, person.id, predicate, value, run)

    async def _org_in(self, uow: UnitOfWork, scope: Scope, name: str, run: _FileRun) -> str:
        """公司名对应的组织实体 id：按名字精确找（多个取最早建的），找不到就在本批里建。"""
        key = normalize(name)
        if key in run.orgs:
            return run.orgs[key]
        matches = await self._entities.exact(uow.documents, scope, name, kind="organization")
        if matches:
            org_id = matches[0].id
        else:
            org = await self._entities.create_in(uow, scope, kind="organization", name=name,
                                                 label=run.label)
            run.tally.entity_ids.append(org.id)
            org_id = org.id
        run.orgs[key] = org_id
        return org_id

    async def _fact_in(self, uow: UnitOfWork, scope: Scope, subject_id: str, predicate: str,
                       value: str, run: _FileRun) -> None:
        """记一项资料：空值不记；过不了出处与形状规则的计入 skipped（不记值）。"""
        if not value.strip():
            return
        draft = AssertionDraft(
            subject=subject_id, predicate=predicate, value=value, provenance="owner_said",
            source_kind="import", source_ref=run.file_id, label=run.label)
        try:
            # 纯校验、不碰存储：先过一遍，不合规的这一项跳过，不让整批失败
            check_draft(draft, subject_kind="person")
        except InvalidRequestError:
            run.tally.skipped += 1
            return
        rec = await self._ledger.record_in(uow, scope, draft, batch_id=run.batch_id)
        run.tally.assertion_ids[rec.id] = None

    # ---- 笔记 ----

    async def notes_from_file(self, scope: Scope, file_id: str, *, batch_id: str,
                              undo_id: str | None = None) -> ImportResult:
        """读资料库里主人的 TXT / MD，切块存成笔记并进检索。

        Raises:
            NotFoundError: 本主人的资料库里没有这个文件。
            InvalidRequestError: 不是 TXT / MD、超 20 MiB、不是 UTF-8 文本、没有内容。
            MemoryLimitReached: 笔记文件已有 ``MAX_SOURCES`` 份。
            ConflictError: 批 id 已用过。
        """
        _check_batch_id(batch_id)
        content = await self._vault().get(scope, file_id)
        mime = content.ref.content_type.split(";")[0].strip().lower()
        if mime not in NOTE_TYPES:
            raise InvalidRequestError("笔记只收 TXT、Markdown 文件")
        if len(content.data) > MAX_FILE_BYTES:
            raise InvalidRequestError("笔记文件不能超过 20 MiB")
        pieces = chunk(file_id, extract(content.data, mime))
        if not pieces:
            raise InvalidRequestError("笔记文件没有内容")
        async with self._storage().unit_of_work(scope) as uow:
            await self._claim_in(uow, scope, batch_id)
            await self._check_note_files_in(uow, scope)
            tally, index, now = _Tally(), self._index(), self._clock()
            for piece in pieces:
                note = Note(id=_new_note_id(), file_id=file_id, name=content.ref.name,
                            index=piece.ordinal, text=piece.text, batch_id=batch_id,
                            created_at=now)
                await self._docs.put_note(uow, scope, note, label=_owner(scope))
                await index.put_note(scope, note.id, note.text, {"file_id": file_id})
                tally.note_ids.append(note.id)
            result = await self._finish_in(uow, scope, batch_id=batch_id, kind="notes",
                                           file_id=file_id, source_id=None, tally=tally,
                                           undo_id=undo_id)
        return result

    async def _check_note_files_in(self, uow: UnitOfWork, scope: Scope) -> None:
        """每位主人最多 ``MAX_SOURCES`` 份笔记文件（按笔记批计数）。"""
        page = await uow.documents.query(scope, BATCHES, where={"kind": "notes"},
                                         limit=MAX_SOURCES)
        if len(page.items) >= MAX_SOURCES:
            raise MemoryLimitReached(f"笔记文件到了上限（{MAX_SOURCES} 份）")

    async def search_notes(self, scope: Scope, q: str, limit: int = 10) -> list[NoteHit]:
        """在主人导入的笔记里检索，按相关度从高到低。

        Raises:
            InvalidRequestError: 检索词是空白，或 ``limit`` 小于 1。
        """
        query = q.strip()
        if not query:
            raise InvalidRequestError("检索词不能为空")
        if limit < 1:
            raise InvalidRequestError("limit 至少为 1")
        store = self._storage().documents
        out: list[NoteHit] = []
        for hit in await self._index().search(scope, NS_NOTE, query, limit=limit):
            found = await self._docs.note(store, scope, hit.id)
            # 索引是派生数据：笔记刚被删掉时命中可能还在，跳过即可（不是吞错）
            if found is None:
                continue
            note = found[0]
            out.append(NoteHit(id=note.id, file_id=note.file_id, name=note.name,
                               excerpt=_excerpt(note.text, query)))
        return out

    # ---- 整批忘掉 ----

    async def forget_batch(self, scope: Scope, batch_id: str) -> None:
        """一个事务里忘掉一批导入的全部成员与批文档（见模块说明）。

        Raises:
            NotFoundError: 本主人名下没有这一批（含已经忘掉的）。
        """
        async with self._storage().unit_of_work(scope) as uow:
            found = await self._docs.batch(uow.documents, scope, batch_id)
            if found is None:
                raise NotFoundError("导入批不存在")
            batch, version = found
            undo: dict[str, None] = dict.fromkeys(batch.undo_ids)
            entities = await self._batch_entities_in(uow, scope, batch)
            ids = {e.id for e, _ in entities}
            for rec in await self._doomed_assertions_in(uow, scope, batch, ids):
                undo.update(dict.fromkeys(await self._ledger.forget_in(uow, scope, rec)))
            for e, e_version in entities:
                undo.update(dict.fromkeys(e.undo_ids))
                await self._drop_entity_in(uow, scope, e, e_version)
            await self._drop_notes_in(uow, scope, batch.note_ids)
            await self._docs.delete_batch(uow, scope, batch_id, version=version)
            uow.events.append("memory.AssertionForgotten", payload(AssertionForgotten(
                kind="entity" if entities else "assertion", target_id=batch_id,
                undo_ids=list(undo))), label=_owner(scope))

    async def _batch_entities_in(self, uow: UnitOfWork, scope: Scope,
                                 batch: ImportBatch) -> list[Versioned[EntityRecord]]:
        """这一批建的、还在的实体，加上（逐层）并进它们的实体。"""
        out: list[Versioned[EntityRecord]] = []
        for entity_id in batch.entity_ids:
            found = await self._docs.entity(uow.documents, scope, entity_id)
            if found is not None:
                out.append(found)
        frontier = [e.id for e, _ in out]
        seen = set(frontier)
        while frontier:
            merged = await self._docs.all_entities(uow.documents, scope,
                                                   where={"merged_into": {"$in": frontier}})
            fresh = [row for row in merged if row[0].id not in seen]
            out.extend(fresh)
            frontier = [e.id for e, _ in fresh]
            seen.update(frontier)
        return out

    async def _doomed_assertions_in(self, uow: UnitOfWork, scope: Scope, batch: ImportBatch,
                                    entity_ids: set[str]) -> list[AssertionRecord]:
        """要忘掉的断言：这一批记的，以及以这些实体为主语或值指向它们的（全部状态）。"""
        wanted = set(batch.assertion_ids)
        if not wanted and not entity_ids:
            return []
        rows = await self._docs.all_assertions(uow.documents, scope)
        return [a for a, _ in rows if a.id in wanted or a.current.subject_id in entity_ids
                or a.current.value in entity_ids]

    async def _drop_entity_in(self, uow: UnitOfWork, scope: Scope, e: EntityRecord,
                              version: int) -> None:
        """真删一个实体：文档、检索，配额减一，发 ``EntityForgotten``。"""
        await self._docs.delete_entity(uow, scope, e.id, version=version)
        await self._index().remove(scope, NS_ENTITY, e.id)
        await self._docs.bump_quota(uow, scope, entities=-1, limits=self._limits)
        uow.events.append("memory.EntityForgotten",
                          payload(EntityForgotten(entity_id=e.id)), label=_owner(scope))

    async def _drop_notes_in(self, uow: UnitOfWork, scope: Scope,
                             note_ids: Iterable[str]) -> None:
        """真删一批笔记块的文档与检索；已经不在的跳过。"""
        index = self._index()
        for note_id in note_ids:
            found = await self._docs.note(uow.documents, scope, note_id)
            if found is None:
                continue
            await self._docs.delete_note(uow, scope, note_id, version=found[1])
            await index.remove(scope, NS_NOTE, note_id)
