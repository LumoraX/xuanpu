"""旧数据映射的测试（验收 12）：旧人物库与工作记忆映射成实体与断言草稿，每份都过出处规则。

人物数据经旧的 ``PeopleService`` 真实建出（几个人、一个组织、关系、笔记、一次合并、一次删除），
再从存储取出 ``PeopleState`` 映射；工作记忆直接用旧模型 ``WorkMemory`` 造。
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, cast

import pytest

from server.contexts.memory.api import AssertionDraft, SubjectRef
from server.contexts.memory.application.legacy import (
    LegacyBatch,
    map_people_state,
    map_work_memory,
)
from server.contexts.memory.domain.provenance import check_draft
from server.contexts.memory.knowledge.memory import MemoryCitation, WorkMemory
from server.contexts.memory.people.memory import MemoryPeopleStore
from server.contexts.memory.people.models import MergeInput, PeopleState
from server.contexts.memory.people.service import PeopleService
from server.kernel.owner.tenancy import Principal

if TYPE_CHECKING:
    from server.contexts.agenda.workspace.service import WorkspaceService
    from server.contexts.memory.domain.model import EntityKind
    from server.kernel.storage.objectstore.base import ObjectStore

WHO = Principal(key_id=None, role="tenant_member", tenant_id="acme", user_id="usr_a")
LONG_NOTE = "长" * 2500


class _Workspace:
    """只认员工身份的假工作台：本测试不碰事项与文件。"""

    async def require_employee(self, who: Principal) -> tuple[str, str]:
        """交回租户与员工。"""
        assert who.tenant_id is not None and who.user_id is not None
        return who.tenant_id, who.user_id


async def _people_state() -> tuple[PeopleState, dict[str, str]]:
    """经旧服务建出一份人物库，交回快照与各条旧记录的 id。"""
    store = MemoryPeopleStore()
    svc = PeopleService(store=store, workspace=cast("WorkspaceService", _Workspace()),
                        objects=cast("ObjectStore", object()))
    org = await svc.create_org(WHO, {"name": "星河科技", "aliases": ["星河"],
                                     "address": "北京市海淀区某路 1 号", "industry": "软件"}, "r-org")
    zhang = await svc.create_person(WHO, {
        "name": "张三", "aliases": ["老张"], "gender": "male",
        "birth": {"year": 1990, "month": 5, "day": 12},
        "organization": "星河", "department": "研发部", "title": "总监", "city": "杭州",
        "contacts": [{"kind": "phone", "value": "13800000000"},
                     {"kind": "email", "value": "zhang@example.com"},
                     {"kind": "wechat", "value": "zhang_wx"}],
        "tags": ["老朋友"], "summary": "大学同学，做数据库",
        "extra": {"hobby": "围棋", "爱好": "钓鱼"},
    }, "r-zhang")
    li = await svc.create_person(WHO, {"name": "李四", "organization": "无名工作室",
                                       "birth": {"month": 3, "day": 1, "calendar": "lunar"}}, "r-li")
    wang = await svc.create_person(WHO, {"name": "王五", "title": "顾问"}, "r-wang")
    zhao = await svc.create_person(WHO, {"name": "赵六"}, "r-zhao")
    rel = await svc.create_relation(WHO, {"from_person_id": zhang["id"], "target_kind": "person",
                                          "target_id": li["id"], "relation_type": "同事"}, "r-rel1")
    await svc.create_relation(WHO, {"from_person_id": li["id"], "target_kind": "org",
                                    "target_id": org["id"], "relation_type": "advisor",
                                    "role": "外部顾问"}, "r-rel2")
    await svc.create_relation(WHO, {"from_person_id": wang["id"], "target_kind": "person",
                                    "target_id": zhao["id"], "relation_type": "friend"}, "r-rel3")
    note = await svc.create_note(WHO, {"content": "一起吃饭，聊了新项目", "title": "午饭",
                                       "person_ids": [zhang["id"], li["id"]]}, "r-note1")
    long_note = await svc.create_note(WHO, {"content": LONG_NOTE, "person_ids": [li["id"]]}, "r-note2")
    # 王五合并进张三；赵六删掉
    await svc.merge_people(WHO, wang["id"], MergeInput(
        target_id=zhang["id"], source_version=1, target_version=1, request_id="r-merge"))
    await svc.trash_person(WHO, zhao["id"], 1)
    ids = {"org": org["id"], "zhang": zhang["id"], "li": li["id"], "wang": wang["id"],
           "zhao": zhao["id"], "rel": rel["id"], "note": note["id"], "long_note": long_note["id"]}
    return await store.snapshot("acme", "usr_a"), ids


def _kinds(batch: LegacyBatch) -> dict[str, EntityKind]:
    """临时 id 到实体种类。"""
    return {e.temp_id: e.kind for e in batch.entities}


def _subject_kind(draft: AssertionDraft, kinds: dict[str, EntityKind]) -> EntityKind:
    """草稿主语的实体种类。"""
    if isinstance(draft.subject, SubjectRef):
        return draft.subject.kind
    return kinds[draft.subject]


def _of(batch: LegacyBatch, subject: str, predicate: str) -> list[AssertionDraft]:
    """某主语某谓词的草稿。"""
    return [d for d in batch.drafts if d.subject == subject and d.predicate == predicate]


@pytest.fixture
async def people() -> tuple[LegacyBatch, dict[str, str]]:
    """映射好的人物库与旧 id。"""
    state, ids = await _people_state()
    return map_people_state(state), ids


async def test_every_people_draft_passes_check_draft(people: tuple[LegacyBatch, dict[str, str]]) -> None:
    """每份草稿都过出处规则；全是导入来的主人说的，来源引用指回旧记录。"""
    batch, _ = people
    kinds = _kinds(batch)
    assert batch.drafts
    for draft in batch.drafts:
        check_draft(draft, subject_kind=_subject_kind(draft, kinds))
        assert draft.provenance == "owner_said"
        assert draft.source_kind == "import"
        assert draft.source_ref is not None and draft.source_ref.startswith("legacy:people:")
        assert draft.label.trust == "owner"


async def test_entities_skip_merged_and_trashed(people: tuple[LegacyBatch, dict[str, str]]) -> None:
    """合并掉的、删掉的人不成实体，也不出现在任何草稿的主语与值里。"""
    batch, ids = people
    kinds = _kinds(batch)
    zhang, li, org = (f"legacy:person:{ids['zhang']}", f"legacy:person:{ids['li']}",
                      f"legacy:org:{ids['org']}")
    assert kinds[zhang] == "person" and kinds[li] == "person" and kinds[org] == "organization"
    gone = (ids["wang"], ids["zhao"])
    assert not [e for e in batch.entities if any(g in e.temp_id for g in gone)]
    for draft in batch.drafts:
        assert not any(g in str(draft.subject) or g in draft.value for g in gone)
    by_id = {e.temp_id: e for e in batch.entities}
    assert by_id[zhang].name == "张三" and "老张" in by_id[zhang].aliases
    assert by_id[org].aliases == ("星河",)


async def test_card_fields_map_to_predicates(people: tuple[LegacyBatch, dict[str, str]]) -> None:
    """名片字段落到谓词表：任职指向组织实体，联系方式、生日、扩展字段各有去处。"""
    batch, ids = people
    zhang, li, org = (f"legacy:person:{ids['zhang']}", f"legacy:person:{ids['li']}",
                      f"legacy:org:{ids['org']}")
    # 「星河」是组织的别名，任职指向那个组织实体
    assert [d.value for d in _of(batch, zhang, "works_at")] == [org]
    # 李四的组织在旧库里没有档案：另建一个组织实体
    li_org = _of(batch, li, "works_at")[0].value
    assert li_org.startswith("legacy:org-name:")
    assert {e.name for e in batch.entities if e.temp_id == li_org} == {"无名工作室"}
    expect = {"title": "总监", "department": "研发部", "city": "杭州", "birthday": "1990-05-12",
              "gender": "male", "contact.phone": "13800000000", "contact.email": "zhang@example.com",
              "contact.im": "wechat:zhang_wx", "note.summary": "大学同学，做数据库",
              "note.tags": "老朋友", "note.extra.hobby": "围棋", "note.extra": "爱好：钓鱼"}
    for predicate, value in expect.items():
        assert [d.value for d in _of(batch, zhang, predicate)] == [value], predicate
    assert [d.value for d in _of(batch, li, "birthday")] == ["农历 --03-01"]
    assert all(d.source_ref == f"legacy:people:{ids['zhang']}" for d in batch.drafts
               if d.subject == zhang and not d.predicate.startswith(("rel.", "note.interaction")))


async def test_sensitive_predicate_is_private(people: tuple[LegacyBatch, dict[str, str]]) -> None:
    """组织的住址是敏感谓词：标签升到 private，其余保持 normal。"""
    batch, ids = people
    org = f"legacy:org:{ids['org']}"
    (address,) = _of(batch, org, "contact.address")
    assert address.label.sensitivity == "private"
    (industry,) = _of(batch, org, "note.industry")
    assert industry.label.sensitivity == "normal"


async def test_relations_and_notes(people: tuple[LegacyBatch, dict[str, str]]) -> None:
    """关系成 ``rel.*``（对称的两个方向都有），笔记成主语是那个人的 ``note.interaction``。"""
    batch, ids = people
    zhang, li, org = (f"legacy:person:{ids['zhang']}", f"legacy:person:{ids['li']}",
                      f"legacy:org:{ids['org']}")
    colleague = {(str(d.subject), d.value) for d in batch.drafts if d.predicate == "rel.colleague"}
    assert colleague == {(zhang, li), (li, zhang)}
    assert all(d.source_ref == f"legacy:people:{ids['rel']}" for d in batch.drafts
               if d.predicate == "rel.colleague")
    assert [d.value for d in _of(batch, li, "rel.advisor")] == [org]
    for who in (zhang, li):
        notes = [d for d in _of(batch, who, "note.interaction")
                 if d.source_ref == f"legacy:people:{ids['note']}"]
        assert len(notes) == 1 and "一起吃饭" in notes[0].value
        assert notes[0].valid_from is not None


async def test_skipped_records_reason_without_value(people: tuple[LegacyBatch, dict[str, str]]) -> None:
    """超长的笔记整条跳过、关系的角色没有去处：都记一条原因，只有旧 id 与字段名，不带值。"""
    batch, ids = people
    assert not [d for d in batch.drafts if d.source_ref == f"legacy:people:{ids['long_note']}"]
    skipped = {(s.legacy_id, s.field) for s in batch.skipped}
    assert (ids["long_note"], "content") in skipped
    assert any(s.field == "role" for s in batch.skipped)
    for s in batch.skipped:
        assert "长长" not in s.reason and "外部顾问" not in s.reason
        assert "长长" not in s.field


def _memory(**kw: Any) -> WorkMemory:
    """造一条旧工作记忆修订。"""
    base: dict[str, Any] = {"tenant_id": "acme", "owner": "usr_a", "id": "mem_1", "lineage": "lin_1",
                            "kind": "user_assertion", "text": "我周三下午不开会", "status": "active",
                            "created_at": 1.0, "updated_at": 1.0}
    base.update(kw)
    return WorkMemory(**base)


def test_work_memory_maps_active_only() -> None:
    """只收 active：本人陈述成 owner_said、确认过的事实成 verified（证据是引用）；都过出处规则。"""
    cite = MemoryCitation(source_id="src_9", ordinal=3)
    items = [
        _memory(id="m_said"),
        _memory(id="m_fact", kind="confirmed_fact", text="项目预算三百万", citation=cite,
                valid_until=2_000_000_000.0),
        _memory(id="m_prop", kind="confirmed_fact", citation=cite, status="proposed"),
        _memory(id="m_rej", status="rejected"),
        _memory(id="m_old", status="superseded"),
        _memory(id="m_nocite", kind="confirmed_fact"),
    ]
    batch = map_work_memory(items)
    assert batch.entities == ()
    for draft in batch.drafts:
        check_draft(draft, subject_kind="self")
        assert draft.subject == SubjectRef("self", "我")
        assert draft.predicate == "note.memory" and draft.source_kind == "import"
    said, fact = batch.drafts
    assert (said.provenance, said.label.trust, said.value) == ("owner_said", "owner", "我周三下午不开会")
    assert said.source_ref == "legacy:work_memory:m_said"
    assert (fact.provenance, fact.source_ref) == ("verified", "legacy:knowledge:src_9#3")
    assert fact.valid_to is not None
    assert [(s.legacy_id, s.field) for s in batch.skipped] == [("m_nocite", "citation")]
