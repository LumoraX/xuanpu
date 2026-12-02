"""导入的测试：连了的通讯录、vCard / CSV、笔记、整批忘掉、上限与主人隔离。

对应设计稿第 6 节验收 10、11 与验收 9 的导入入口。
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from typing import Any

import pytest

from server.contexts.memory.adapters.documents import MemoryDocuments
from server.contexts.memory.adapters.index import NS_ASSERTION, NS_ENTITY, NS_NOTE
from server.contexts.memory.api import AssertionDraft
from server.contexts.memory.application import Limits
from server.contexts.memory.application import imports as imports_module
from server.contexts.memory.application.imports import ImportResult, Imports
from server.contexts.memory.application.service import MemoryService
from server.contexts.memory.domain.contacts_parse import MAX_IMPORT_BYTES
from server.contexts.memory.domain.errors import MemoryLimitReached
from server.contexts.memory.knowledge.service import MAX_FILE_BYTES
from server.kernel.connectors.sources import SourceNotConnected
from server.kernel.errors import ConflictError, InvalidRequestError, NotFoundError
from server.kernel.scope import OWNER_LABEL
from server.kernel.storage.memory import MemoryStorage
from tests.fakes.scope import scope_for
from tests.fakes.sources import FakeContacts, FakeSourceDirectory
from tests.fakes.vault import FakeVault

T0 = datetime(2026, 12, 1, 8, 0, tzinfo=UTC)
A, B = scope_for("own_a"), scope_for("own_b")
DOCS = MemoryDocuments()

VCARD = """BEGIN:VCARD
VERSION:3.0
FN:张三
N:张;三;;;
NICKNAME:老张
ORG:甲公司;研发部
TITLE:总监
BDAY:1990-05-06
TEL;TYPE=CELL:13800138000
EMAIL:zhangsan@example.com
X-WECHAT:zs_wx
ADR;TYPE=HOME:;;文三路 1 号;杭州;;;中国
NOTE:喜欢喝茶
END:VCARD
BEGIN:VCARD
VERSION:3.0
FN:李四
ORG:甲公司
TEL:13900139000
END:VCARD
"""

NOTE_MD = """# 周会

## 决定

下季度把仓库搬到杭州西溪园区。

预算由财务部门统一审批。
"""


class Clock:
    """每读一次往后走一秒的假时钟。"""

    def __init__(self) -> None:
        """从 ``T0`` 开始。"""
        self.n = 0

    def __call__(self) -> datetime:
        """当前时间。"""
        self.n += 1
        return T0.replace(second=self.n % 60, minute=self.n // 60)


class World:
    """测试用的存储、记忆服务、导入、假资料库与假来源目录。"""

    def __init__(self, limits: Limits | None = None) -> None:
        """造齐全部部件；资料库用自己的存储，免得文件原文混进记忆的存储。"""
        self.st = MemoryStorage(clock=lambda: T0)
        clock = Clock()
        lim = limits or Limits()
        self.mem = MemoryService(storage=lambda: self.st, clock=clock, limits=lim)
        self.vault = FakeVault()
        self.directory = FakeSourceDirectory()
        self.imports = Imports(
            storage=lambda: self.st, clock=clock, limits=lim, entities=self.mem.entities_svc,
            ledger=self.mem.ledger, lifecycle=self.mem.lifecycle, vault=lambda: self.vault,
            sources=lambda: self.directory)

    async def file(self, data: str | bytes, *, name: str = "contacts.vcf",
                   content_type: str = "text/vcard", scope: Any = A) -> str:
        """往资料库放一个文件，交回文件 id。"""
        raw = data.encode() if isinstance(data, str) else data
        ref = await self.vault.store(scope, name, raw, content_type, label=OWNER_LABEL)
        return ref.id

    async def dump(self, scope: Any = A) -> str:
        """某主人的全部文档体、索引条目与事件载荷，转成一段 JSON 文字。"""
        docs: list[Any] = []
        for collection in await self.st.collections(scope):
            page = await self.st.documents.query(scope, collection, limit=1000)
            docs.extend((d.id, d.body) for d in page.items)
        events = [(e.type, e.payload) for e in await self.st.read(scope)]
        return json.dumps([docs, await self.st.index_entries(scope), events],
                          ensure_ascii=False)

    async def events(self, scope: Any = A) -> list[tuple[str, dict[str, Any]]]:
        """已提交的事件（类型，载荷）。"""
        return [(e.type, e.payload) for e in await self.st.read(scope)]

    async def facts(self, entity_id: str) -> dict[str, list[Any]]:
        """某实体在用的断言，按谓词分组。"""
        out: dict[str, list[Any]] = {}
        for a in await self.mem.find(A, subject=entity_id, limit=100):
            out.setdefault(a.predicate, []).append(a)
        return out


# ---- 连了的通讯录 ----


async def test_connected_contacts_only_names_and_refs() -> None:
    """验收 10：连了的通讯录只建人物实体（名字与 external_refs），电话、邮箱、公司哪里都找不到。"""
    w = World()
    book = FakeContacts()
    w.directory.connect("own_a", "contact", book, primary=True)
    zs = book.seed(A, name="张三", emails=("zs@corp.example",), phones=("13800138000",),
                   org="甲公司")
    book.seed(A, name="李四", phones=("13900139000",))
    result = await w.imports.contacts_from_source(A, batch_id="imp_1", undo_id="und_1")
    assert result == ImportResult(batch_id="imp_1", entities=2, assertions=0, notes=0,
                                  skipped=0)
    people = await w.mem.entities_svc.find(A, kind="person")
    assert {p.name for p in people} == {"张三", "李四"}
    one = next(p for p in people if p.name == "张三")
    assert one.external_refs == (f"{book.source_id}:{zs.external_id}",)
    assert await w.mem.find(A, subject=one.id) == []
    dumped = await w.dump()
    for secret in ("13800138000", "13900139000", "zs@corp.example", "甲公司"):
        assert secret not in dumped
    assert await w.st.index.search(A, NS_ENTITY, "13800138000") == []
    completed = [p for t, p in await w.events() if t == "memory.ImportCompleted"]
    assert completed == [{"batch_id": "imp_1", "kind": "contacts", "entities": 2,
                          "assertions": 0, "notes": 0}]


async def test_connected_skips_existing_refs_and_counts_bad_names() -> None:
    """同一来源再导一次不重复建（已有的不动）；名字是空白的那一位计入 skipped。"""
    w = World()
    book = FakeContacts()
    w.directory.connect("own_a", "contact", book, primary=True)
    book.seed(A, name="张三")
    await w.imports.contacts_from_source(A, batch_id="imp_1")
    book.seed(A, name="   ")
    book.seed(A, name="王五")
    again = await w.imports.contacts_from_source(A, batch_id="imp_2")
    assert (again.entities, again.skipped) == (1, 1)
    names = sorted(p.name for p in await w.mem.entities_svc.find(A, kind="person"))
    assert names == ["张三", "王五"]


async def test_connected_contacts_not_connected() -> None:
    """没连通讯录：抛 ``SourceNotConnected``，什么都不写。"""
    w = World()
    with pytest.raises(SourceNotConnected):
        await w.imports.contacts_from_source(A, batch_id="imp_1")
    assert await w.st.collections(A) == []


# ---- vCard / CSV ----


async def test_vcard_contacts_are_owner_said_with_file_id() -> None:
    """验收 10：vCard 的联系方式是带文件 id 的主人说的断言；公司建成组织实体，works_at 指向它。"""
    w = World()
    fid = await w.file(VCARD)
    result = await w.imports.contacts_from_file(A, fid, batch_id="imp_1")
    assert (result.entities, result.notes, result.skipped) == (3, 0, 0)
    [zs] = await w.mem.entities_svc.find(A, kind="person", q="张三")
    assert zs.aliases == ("老张",)
    [org] = await w.mem.entities_svc.find(A, kind="organization")
    assert org.name == "甲公司"
    facts = await w.facts(zs.id)
    assert [a.value for a in facts["contact.phone"]] == ["13800138000"]
    assert [a.value for a in facts["contact.email"]] == ["zhangsan@example.com"]
    assert [a.value for a in facts["contact.im"]] == ["wechat:zs_wx"]
    assert [a.value for a in facts["works_at"]] == [org.id]
    assert [a.value for a in facts["title"]] == ["总监"]
    assert [a.value for a in facts["department"]] == ["研发部"]
    assert [a.value for a in facts["city"]] == ["杭州"]
    assert [a.value for a in facts["birthday"]] == ["1990-05-06"]
    assert [a.value for a in facts["note.summary"]] == ["喜欢喝茶"]
    every = [a for group in facts.values() for a in group]
    assert all(a.provenance == "owner_said" and a.source_kind == "import"
               and a.source_ref == fid and a.label.trust == "owner" for a in every)
    # 住址关于别人，敏感度升到 private
    assert facts["contact.address"][0].label.sensitivity == "private"
    total = sum(len(g) for g in facts.values())
    [ls] = await w.mem.entities_svc.find(A, kind="person", q="李四")
    ls_facts = await w.facts(ls.id)
    assert [a.value for a in ls_facts["works_at"]] == [org.id]
    assert result.assertions == total + sum(len(g) for g in ls_facts.values())


async def test_vcard_reuses_org_by_name_and_never_merges_people() -> None:
    """已有同名组织就用它（不新建）；同名人物导入时另建一个，合并由主人做。"""
    w = World()
    org = await w.mem.entities_svc.create(A, kind="organization", name="甲公司",
                                          label=OWNER_LABEL)
    old = await w.mem.entities_svc.create(A, kind="person", name="张三", label=OWNER_LABEL)
    result = await w.imports.contacts_from_file(A, await w.file(VCARD), batch_id="imp_1")
    assert result.entities == 2
    people = await w.mem.entities_svc.find(A, kind="person", q="张三")
    assert len(people) == 2 and old.id in {p.id for p in people}
    new = next(p for p in people if p.id != old.id)
    assert [a.value for a in (await w.facts(new.id))["works_at"]] == [org.id]
    assert len(await w.mem.entities_svc.find(A, kind="organization")) == 1


async def test_csv_contacts() -> None:
    """CSV 一样：电话、邮箱、公司记成断言。"""
    w = World()
    fid = await w.file("name,phone,email,company\n王五,13700137000,ww@example.com,乙公司\n",
                       name="contacts.csv", content_type="text/csv")
    result = await w.imports.contacts_from_file(A, fid, batch_id="imp_1")
    assert result.entities == 2
    [ww] = await w.mem.entities_svc.find(A, kind="person", q="王五")
    facts = await w.facts(ww.id)
    assert [a.value for a in facts["contact.phone"]] == ["13700137000"]
    assert facts["contact.email"][0].source_ref == fid


async def test_contacts_file_limits() -> None:
    """超过 5 MiB 或超过 1000 位联系人：``InvalidRequestError``，什么都不写。"""
    w = World()
    big = await w.file(b"x" * (MAX_IMPORT_BYTES + 1))
    with pytest.raises(InvalidRequestError):
        await w.imports.contacts_from_file(A, big, batch_id="imp_1")
    rows = "name,phone\n" + "".join(f"人{i},1380000{i:04d}\n" for i in range(1001))
    many = await w.file(rows, name="many.csv", content_type="text/csv")
    with pytest.raises(InvalidRequestError):
        await w.imports.contacts_from_file(A, many, batch_id="imp_2")
    assert await w.st.collections(A) == []


async def test_batch_id_already_used_is_rejected() -> None:
    """批 id 已存在：``ConflictError``，不覆盖已有的批，也不多写任何东西。"""
    w = World()
    fid = await w.file(VCARD)
    await w.imports.contacts_from_file(A, fid, batch_id="imp_1")
    before = await w.dump()
    with pytest.raises(ConflictError):
        await w.imports.contacts_from_file(A, fid, batch_id="imp_1")
    with pytest.raises(ConflictError):
        await w.imports.notes_from_file(
            A, await w.file(NOTE_MD, name="n.md", content_type="text/markdown"),
            batch_id="imp_1")
    assert await w.dump() == before


# ---- 整批忘掉 ----


async def test_forget_batch_leaves_nothing() -> None:
    """验收 10：整批忘掉后这批的实体、断言（含后来记的、指向它们的关系）一个不剩，配额复原。"""
    w = World()
    me = await w.mem.entities_svc.create(A, kind="person", name="王五", label=OWNER_LABEL)
    quota_before = await DOCS.quota(w.st.documents, A)
    await w.imports.contacts_from_file(A, await w.file(VCARD), batch_id="imp_1",
                                       undo_id="und_imp")
    [zs] = await w.mem.entities_svc.find(A, kind="person", q="张三")
    [ls] = await w.mem.entities_svc.find(A, kind="person", q="李四")
    later = await w.mem.ledger.record(A, AssertionDraft(
        subject=zs.id, predicate="occupation", value="工程师", provenance="owner_said",
        source_kind="owner_message", source_ref="msg_1", label=OWNER_LABEL), undo_id="und_2")
    rel = await w.mem.ledger.record(A, AssertionDraft(
        subject=me.id, predicate="rel.colleague", value=zs.id, provenance="owner_said",
        source_kind="owner_message", source_ref="msg_2", label=OWNER_LABEL))
    # 先单独忘掉一条，整批忘掉时跳过它
    phone = (await w.facts(ls.id))["contact.phone"][0]
    await w.mem.forget(A, phone.id)

    await w.imports.forget_batch(A, "imp_1")

    assert await w.mem.entities_svc.find(A, kind="person") == [me]
    assert await w.mem.entities_svc.find(A, kind="organization") == []
    assert await w.mem.find(A, subject=me.id) == []
    for gone_id in (rel.id, later.id, phone.id):
        with pytest.raises(NotFoundError):
            await w.mem.ledger.get(A, gone_id)
    remaining = {c: (await w.st.documents.query(A, c, limit=1000)).items
                 for c in await w.st.collections(A)}
    body = json.dumps({c: [d.body for d in items] for c, items in remaining.items()},
                      ensure_ascii=False)
    for secret in ("13800138000", "zhangsan@example.com", "甲公司", "总监", "张三", "工程师"):
        assert secret not in body
    entries = await w.st.index_entries(A)
    assert entries == [(NS_ENTITY, me.id)]
    quota_after = await DOCS.quota(w.st.documents, A)
    assert (quota_after.entities, quota_after.assertions) == (quota_before.entities,
                                                              quota_before.assertions)
    forgotten = [p for t, p in await w.events() if t == "memory.AssertionForgotten"]
    assert forgotten[-1]["kind"] == "entity" and forgotten[-1]["target_id"] == "imp_1"
    assert set(forgotten[-1]["undo_ids"]) == {"und_imp", "und_2"}
    assert len(forgotten[-1]["undo_ids"]) == 2
    gone = {p["entity_id"] for t, p in await w.events() if t == "memory.EntityForgotten"}
    assert {zs.id, ls.id} <= gone and len(gone) == 3
    with pytest.raises(NotFoundError):
        await w.imports.forget_batch(A, "imp_1")


async def test_forget_batch_events_carry_only_ids() -> None:
    """整批忘掉之后，事件日志里找不到导入的值与名字。"""
    w = World()
    await w.imports.contacts_from_file(A, await w.file(VCARD), batch_id="imp_1")
    await w.imports.forget_batch(A, "imp_1")
    dumped = json.dumps(await w.events(), ensure_ascii=False)
    for secret in ("13800138000", "zhangsan@example.com", "甲公司", "张三", "总监", "contact."):
        assert secret not in dumped
    assert await w.st.collections(A) == ["memory.quota"]


# ---- 笔记 ----


async def test_notes_searchable() -> None:
    """验收 11：MD 导入后按其中一句话搜得到，来源是那份文件。"""
    w = World()
    fid = await w.file(NOTE_MD, name="周会.md", content_type="text/markdown")
    result = await w.imports.notes_from_file(A, fid, batch_id="imp_n1", undo_id="und_n")
    assert result.notes >= 1 and (result.entities, result.assertions) == (0, 0)
    hits = await w.imports.search_notes(A, "仓库搬到杭州西溪园区")
    assert len(hits) == 1
    hit = hits[0]
    assert hit.file_id == fid and hit.name == "周会.md"
    assert "仓库搬到杭州西溪园区" in hit.excerpt and len(hit.excerpt) <= 200
    # 笔记不是断言：find 不返回它
    assert await w.mem.find(A, text="西溪园区") == []
    entries = await w.st.index_entries(A)
    assert all(ns == NS_NOTE for ns, _ in entries)


async def test_notes_forget_batch() -> None:
    """整批忘掉笔记：正文与索引都没了，发一条 kind=assertion 的忘掉事件。"""
    w = World()
    fid = await w.file(NOTE_MD, name="周会.md", content_type="text/markdown")
    await w.imports.notes_from_file(A, fid, batch_id="imp_n1", undo_id="und_n")
    await w.imports.forget_batch(A, "imp_n1")
    assert await w.imports.search_notes(A, "西溪园区") == []
    assert await w.st.index_entries(A) == []
    assert "西溪" not in await w.dump()
    forgotten = [p for t, p in await w.events() if t == "memory.AssertionForgotten"]
    assert forgotten == [{"kind": "assertion", "target_id": "imp_n1", "undo_ids": ["und_n"]}]


async def test_notes_reject_unsupported_type() -> None:
    """只收 TXT、MD：PDF、CSV 都 ``InvalidRequestError``。"""
    w = World()
    pdf = await w.file(b"%PDF-1.4", name="a.pdf", content_type="application/pdf")
    csv = await w.file("a,b\n1,2\n", name="a.csv", content_type="text/csv")
    for fid in (pdf, csv):
        with pytest.raises(InvalidRequestError):
            await w.imports.notes_from_file(A, fid, batch_id="imp_n1")
    assert await w.st.collections(A) == []


async def test_notes_limits(monkeypatch: pytest.MonkeyPatch) -> None:
    """单文件超 20 MiB 拒；笔记文件到了每人上限也拒。"""
    w = World()
    big = await w.file(b"a" * (MAX_FILE_BYTES + 1), name="big.txt", content_type="text/plain")
    with pytest.raises(InvalidRequestError):
        await w.imports.notes_from_file(A, big, batch_id="imp_big")
    monkeypatch.setattr(imports_module, "MAX_SOURCES", 2)
    for i in range(2):
        fid = await w.file(f"第 {i} 份", name=f"{i}.txt", content_type="text/plain")
        await w.imports.notes_from_file(A, fid, batch_id=f"imp_{i}")
    third = await w.file("第三份", name="3.txt", content_type="text/plain; charset=utf-8")
    with pytest.raises(MemoryLimitReached):
        await w.imports.notes_from_file(A, third, batch_id="imp_3")
    # 忘掉一份之后又能导
    await w.imports.forget_batch(A, "imp_0")
    await w.imports.notes_from_file(A, third, batch_id="imp_3")


async def test_search_notes_rejects_blank_query() -> None:
    """检索词是空白：``InvalidRequestError``。"""
    w = World()
    with pytest.raises(InvalidRequestError):
        await w.imports.search_notes(A, "  ")


# ---- 主人隔离 ----


async def test_imports_isolated() -> None:
    """验收 9：B 读不到、忘不掉 A 的批，用不了 A 的文件，搜不到 A 的笔记。"""
    w = World()
    contacts = await w.file(VCARD)
    note = await w.file(NOTE_MD, name="周会.md", content_type="text/markdown")
    await w.imports.contacts_from_file(A, contacts, batch_id="imp_1")
    await w.imports.notes_from_file(A, note, batch_id="imp_2")
    with pytest.raises(NotFoundError):
        await w.imports.forget_batch(B, "imp_1")
    with pytest.raises(NotFoundError):
        await w.imports.contacts_from_file(B, contacts, batch_id="imp_b1")
    with pytest.raises(NotFoundError):
        await w.imports.notes_from_file(B, note, batch_id="imp_b2")
    assert await w.imports.search_notes(B, "西溪园区") == []
    assert await w.st.collections(B) == []
    assert len(await w.imports.search_notes(A, "西溪园区")) == 1
    assert await w.st.index.search(A, NS_ASSERTION, "13800138000")


async def test_forget_batch_after_merging_import_into_own_entity() -> None:
    """导入的人并进主人自己建的人后整批忘掉：导入带来的名字与资料从保留者身上去掉，主人自己的留着。"""
    w = World()
    mine = await w.mem.entities_svc.create(A, kind="person", name="张总", label=OWNER_LABEL)
    own_fact = await w.mem.ledger.record(A, AssertionDraft(
        subject=mine.id, predicate="city", value="苏州", provenance="owner_said",
        source_kind="owner_message", source_ref="msg_1", label=OWNER_LABEL))
    await w.imports.contacts_from_file(A, await w.file(VCARD), batch_id="imp_1")
    [zs] = await w.mem.entities_svc.find(A, kind="person", q="张三")
    await w.mem.lifecycle.merge(A, mine.id, zs.id)
    await w.imports.forget_batch(A, "imp_1")
    keep = await w.mem.entities_svc.get(A, mine.id)
    assert keep is not None and keep.aliases == ()
    assert await w.mem.entities(A, q="老张") == []
    assert [a.id for a in await w.mem.find(A, subject=mine.id)] == [own_fact.id]
    assert "13800138000" not in await w.dump()


async def test_forget_batch_releases_own_entity_merged_into_import() -> None:
    """主人自己建的人并进导入的人后整批忘掉：主人自己的那位拆出来留着，连同它的断言。"""
    w = World()
    mine = await w.mem.entities_svc.create(A, kind="person", name="张总", label=OWNER_LABEL)
    own_fact = await w.mem.ledger.record(A, AssertionDraft(
        subject=mine.id, predicate="city", value="苏州", provenance="owner_said",
        source_kind="owner_message", source_ref="msg_1", label=OWNER_LABEL))
    await w.imports.contacts_from_file(A, await w.file(VCARD), batch_id="imp_1")
    [zs] = await w.mem.entities_svc.find(A, kind="person", q="张三")
    await w.mem.lifecycle.merge(A, zs.id, mine.id)
    await w.imports.forget_batch(A, "imp_1")
    back = await w.mem.entities_svc.get(A, mine.id, follow=False)
    assert back is not None and back.merged_into is None
    assert [e.id for e in await w.mem.entities(A, q="张总")] == [mine.id]
    assert [a.id for a in await w.mem.find(A, subject=mine.id)] == [own_fact.id]
    assert await w.mem.entities(A, q="张三") == []
