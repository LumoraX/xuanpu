"""旧数据映射：旧人物库（``PeopleState``）与旧工作记忆（``WorkMemory``）→ 实体与断言草稿。

**第一版只映射不执行。** 旧数据按「租户 + 员工」存，还没有主人（L1 的映射第 2 波才有），
所以这里只把旧记录翻成实体草稿与 ``AssertionDraft``，不写账本、不登记 ``LegacyImportable``；
何时对谁执行，由第 2 波 I1 决定（设计稿 5.8）。

映射规则：

- 实体：没删、没合并的旧人物与组织各成一个实体，临时 id 是 ``legacy:person:<旧 id>``、
  ``legacy:org:<旧 id>``；人物名片里写了组织名却在旧库没有组织档案的，按名字另建
  ``legacy:org-name:<序号>``。已删除（``trashed_at``）或已合并（``merged_into_id``）的不映射。
- 断言：一律 ``owner_said``（旧人物库只有主人亲手录入或经主人确认卡写入的数据）、
  ``source_kind="import"``、标签 ``Label(私人, "owner")``，敏感谓词按 ``effective_label`` 升到 private。
  ``source_ref`` 是 ``legacy:people:<旧记录 id>``：名片字段指人物或组织，关系指关系边，笔记指笔记。
  旧人物记录里没有「从哪个文件导入」的标记（导入只在审计里记一笔批次，不挂到人身上），
  所以导入来的人物与手工录入的同样处理。
- 名片：组织 → ``works_at``（值是组织实体的临时 id）；职务、部门、城市、生日、性别各一个谓词；
  电话、邮箱 → ``contact.phone``、``contact.email``；微信、飞书、QQ → ``contact.im``（值带种类前缀）；
  组织住址 → ``contact.address``；其余没有对应谓词的走 ``note.<字段名>``。
- 关系边 → ``rel.<关系类型>``，值是对方的临时 id；对称关系两个方向各一条。
- 互动笔记 → 主语是笔记关联的每个人（及组织）的 ``note.interaction``。
- 工作记忆：只收 ``status="active"``；本人陈述 → ``owner_said``，确认过的事实 → ``verified``
  （证据是它的 citation），主语是主人自己，谓词 ``note.memory``。

不悄悄丢数据：值超长、关系类型做不成谓词、关系指向事项、头像、联系方式的标签这些映射不了的，
整条跳过并在 ``skipped`` 里记一条原因（只记旧 id 与字段名，不记值）。
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

from server.contexts.memory.api import AssertionDraft, SubjectRef
from server.contexts.memory.domain.provenance import check_draft, effective_label
from server.contexts.memory.people.models import OrgProfile, PersonProfile
from server.kernel.errors import InvalidRequestError
from server.kernel.scope import Compartment, Label

if TYPE_CHECKING:
    from collections.abc import Sequence

    from server.contexts.memory.api import Provenance
    from server.contexts.memory.domain.model import EntityKind
    from server.contexts.memory.knowledge.memory import WorkMemory
    from server.contexts.memory.people.models import (
        BirthInfo,
        ContactEntry,
        ExtraValue,
        PeopleState,
    )

__all__ = ["LegacyBatch", "LegacyEntity", "LegacySkip", "map_people_state", "map_work_memory"]

OWNER = Label(Compartment.private(), "owner")
"""旧数据的标签：主人自己的，私人隔间。"""
VERIFIED = Label(Compartment.private(), "verified")
"""确认过的事实的标签。"""

_REL_ZH: dict[str, str] = {
    "同事": "colleague", "前同事": "former_colleague", "朋友": "friend", "合伙人": "partner",
    "同学": "classmate", "配偶": "spouse", "熟人": "acquaintance", "合作机构": "partner_org",
    "合作伙伴": "partner", "上级": "manager", "下属": "report", "客户": "client",
    "供应商": "supplier", "家人": "family", "老师": "teacher", "学生": "student",
}
"""旧关系类型里常见的中文词到谓词后缀；旧库里的对称关系词全在里面。"""

_SUFFIX = re.compile(r"[a-z0-9_.]+")
_KEY = re.compile(r"[a-z0-9_]+")
_IM_KINDS = frozenset({"wechat", "feishu", "qq"})


@dataclass(frozen=True)
class LegacyEntity:
    """一个实体草稿：临时 id、种类、名字、别名。"""

    temp_id: str
    kind: EntityKind
    name: str
    aliases: tuple[str, ...] = ()


@dataclass(frozen=True)
class LegacySkip:
    """一条没映射的旧数据：旧记录 id、字段名、原因。不带值。"""

    legacy_id: str
    field: str
    reason: str


@dataclass(frozen=True)
class LegacyBatch:
    """一次映射的结果：实体草稿、断言草稿（主语是临时 id 或主人自己）、跳过的原因。"""

    entities: tuple[LegacyEntity, ...]
    drafts: tuple[AssertionDraft, ...]
    skipped: tuple[LegacySkip, ...] = ()


@dataclass
class _Collector:
    """映射过程中的累积：实体按临时 id 去重，草稿过一遍出处规则再收。"""

    entities: dict[str, LegacyEntity] = field(default_factory=dict)
    drafts: list[AssertionDraft] = field(default_factory=list)
    skipped: list[LegacySkip] = field(default_factory=list)

    def skip(self, legacy_id: str, field_name: str, reason: str) -> None:
        """记一条跳过的原因。"""
        self.skipped.append(LegacySkip(legacy_id, field_name, reason))

    def kind_of(self, subject: str | SubjectRef) -> EntityKind:
        """主语的实体种类。"""
        if isinstance(subject, SubjectRef):
            return subject.kind
        return self.entities[subject].kind

    def add(self, subject: str | SubjectRef, predicate: str, value: str, *, legacy_id: str,
            field_name: str, provenance: Provenance = "owner_said", label: Label = OWNER,
            source_ref: str | None = None, valid_from: datetime | None = None,
            valid_to: datetime | None = None) -> None:
        """收一份草稿；空值不收（旧字段没填），过不了出处规则的整条跳过并记原因。"""
        if not value.strip():
            return
        kind = self.kind_of(subject)
        try:
            draft = AssertionDraft(
                subject=subject, predicate=predicate, value=value, provenance=provenance,
                source_kind="import",
                source_ref=source_ref if source_ref is not None else f"legacy:people:{legacy_id}",
                label=effective_label(label, predicate, kind),
                valid_from=valid_from, valid_to=valid_to)
            check_draft(draft, subject_kind=kind)
        except InvalidRequestError as exc:
            # 不截断、不改写：整条跳过；规则的报错文案不带值，可以原样记下
            self.skip(legacy_id, field_name, str(exc))
            return
        self.drafts.append(draft)

    def batch(self) -> LegacyBatch:
        """收尾成不可变的结果。"""
        return LegacyBatch(tuple(self.entities.values()), tuple(self.drafts), tuple(self.skipped))


def _alive(rec: dict[str, Any]) -> bool:
    """旧记录没删、没合并（笔记与关系没有合并字段）。"""
    return rec["trashed_at"] is None and rec.get("merged_into_id") is None


def _person_id(old: str) -> str:
    """旧人物的临时 id。"""
    return f"legacy:person:{old}"


def _org_id(old: str) -> str:
    """旧组织的临时 id。"""
    return f"legacy:org:{old}"


def map_people_state(state: PeopleState) -> LegacyBatch:
    """把一位员工的旧人物库映射成实体与断言草稿（只映射，不执行）。"""
    out = _Collector()
    orgs = {k: OrgProfile.model_validate(r["profile"]) for k, r in state.orgs.items() if _alive(r)}
    persons = {k: (r, PersonProfile.model_validate(r["profile"]))
               for k, r in state.persons.items() if _alive(r)}
    # 先建全部实体，关系与笔记才找得到对方
    for old, org in orgs.items():
        out.entities[_org_id(old)] = LegacyEntity(_org_id(old), "organization", org.name,
                                                  tuple(org.aliases))
    for old, (_, person) in persons.items():
        out.entities[_person_id(old)] = LegacyEntity(_person_id(old), "person", person.name,
                                                     tuple(person.aliases))
    org_names = _org_name_index(orgs)
    for old, org in orgs.items():
        _map_org(out, old, org)
    for old, (rec, person) in persons.items():
        _map_person(out, old, person, org_names)
        if rec["avatar"] is not None:
            out.skip(old, "avatar", "头像是图片，记忆只收文字")
    for rec in state.relations.values():
        if _alive(rec):
            _map_relation(out, rec)
    for rec in state.notes.values():
        if _alive(rec):
            _map_note(out, rec)
    return out.batch()


def _org_name_index(orgs: dict[str, OrgProfile]) -> dict[str, str]:
    """组织名与别名（不分大小写）到临时 id，供名片里的组织名找档案。"""
    index: dict[str, str] = {}
    for old, org in orgs.items():
        for name in (org.name, *org.aliases):
            index.setdefault(name.strip().casefold(), _org_id(old))
    return index


def _org_for(out: _Collector, name: str, index: dict[str, str]) -> str:
    """名片里的组织名对应的组织实体；旧库没有档案的按名字另建一个。"""
    key = name.strip().casefold()
    if key not in index:
        temp = f"legacy:org-name:{sum(k.startswith('legacy:org-name:') for k in out.entities)}"
        out.entities[temp] = LegacyEntity(temp, "organization", name.strip())
        index[key] = temp
    return index[key]


def _map_org(out: _Collector, old: str, org: OrgProfile) -> None:
    """组织档案的字段：城市、住址各有谓词，其余走 ``note.*``。"""
    subject = _org_id(old)
    fields = {"city": org.city, "contact.address": org.address, "note.org_type": org.org_type,
              "note.industry": org.industry, "note.website": org.website,
              "note.summary": org.summary}
    for predicate, value in fields.items():
        out.add(subject, predicate, value, legacy_id=old, field_name=predicate.split(".")[-1])
    _map_tags_extra(out, subject, old, org.tags, org.extra)


def _map_person(out: _Collector, old: str, person: PersonProfile, org_names: dict[str, str]) -> None:
    """人物名片的字段。"""
    subject = _person_id(old)
    if person.organization.strip():
        out.add(subject, "works_at", _org_for(out, person.organization, org_names),
                legacy_id=old, field_name="organization")
    fields = {"title": person.title, "department": person.department, "city": person.city,
              "note.summary": person.summary}
    if person.gender != "unknown":
        fields["gender"] = person.gender
    if person.birth is not None:
        fields["birthday"] = _birthday(person.birth)
    for predicate, value in fields.items():
        out.add(subject, predicate, value, legacy_id=old, field_name=predicate.split(".")[-1])
    for entry in person.contacts:
        _map_contact(out, subject, old, entry)
    for file_id in person.attachment_file_ids:
        out.add(subject, "note.attachment", file_id, legacy_id=old, field_name="attachment_file_ids")
    _map_tags_extra(out, subject, old, person.tags, person.extra)


def _birthday(birth: BirthInfo) -> str:
    """生日写成 ISO 风格：缺年份用 ``--MM-DD``，只知年份或年月就写到那一位；农历加前缀。"""
    year = f"{birth.year:04d}" if birth.year is not None else "-"
    if birth.month is None:
        text = year
    elif birth.day is None:
        text = f"{year}-{birth.month:02d}"
    else:
        text = f"{year}-{birth.month:02d}-{birth.day:02d}"
    return f"农历 {text}" if birth.calendar == "lunar" else text


def _map_contact(out: _Collector, subject: str, old: str, entry: ContactEntry) -> None:
    """一条联系方式；标签（「工作」「手机」之类）没有对应字段，记一条跳过。"""
    if entry.kind in ("phone", "email"):
        out.add(subject, f"contact.{entry.kind}", entry.value, legacy_id=old, field_name="contacts")
    elif entry.kind in _IM_KINDS:
        out.add(subject, "contact.im", f"{entry.kind}:{entry.value}", legacy_id=old,
                field_name="contacts")
    else:
        out.add(subject, "note.contact", entry.value, legacy_id=old, field_name="contacts")
    if entry.label.strip():
        out.skip(old, "contacts.label", "联系方式的标签没有对应的断言字段")


def _map_tags_extra(out: _Collector, subject: str, old: str, tags: Sequence[str],
                    extra: dict[str, ExtraValue]) -> None:
    """标签每个一条 ``note.tags``；扩展字段的键能做谓词后缀就 ``note.extra.<键>``，否则键写进值。"""
    for tag in tags:
        out.add(subject, "note.tags", tag, legacy_id=old, field_name="tags")
    for key, raw in extra.items():
        value = _extra_text(raw)
        slug = key.strip().casefold()
        if _KEY.fullmatch(slug):
            out.add(subject, f"note.extra.{slug}", value, legacy_id=old, field_name="extra")
        else:
            out.add(subject, "note.extra", f"{key}：{value}", legacy_id=old, field_name="extra")


def _extra_text(raw: ExtraValue) -> str:
    """扩展字段的值转文字：列表用顿号连，布尔写 true / false。"""
    if isinstance(raw, list):
        return "、".join(raw)
    if isinstance(raw, bool):
        return "true" if raw else "false"
    return str(raw)


def _relation_suffix(relation_type: str) -> str | None:
    """关系类型做谓词后缀：常见中文词查表，其余小写、空白与连字符换下划线；做不成交回 None。"""
    key = relation_type.strip().casefold()
    if key in _REL_ZH:
        return _REL_ZH[key]
    slug = re.sub(r"[\s\-]+", "_", key)
    return slug if _SUFFIX.fullmatch(slug) else None


def _endpoint(kind: str, old: str) -> str | None:
    """关系一端的临时 id；事项不在旧人物库里，交回 None。"""
    if kind == "person":
        return _person_id(old)
    if kind == "org":
        return _org_id(old)
    return None


def _date(text: str | None) -> datetime | None:
    """旧关系的日期（``YYYY``、``YYYY-MM``、``YYYY-MM-DD``）取那一段的开头，UTC。"""
    if text is None:
        return None
    parts = [int(p) for p in text.split("-")] + [1, 1]
    return datetime(parts[0], parts[1], parts[2], tzinfo=UTC)


def _map_relation(out: _Collector, rec: dict[str, Any]) -> None:
    """一条关系边 → ``rel.<类型>``；对称的两个方向各一条。"""
    rel_id = rec["id"]
    # 早期的关系记录没有 from_kind，那时只有人物出发的边（与旧代码 public_relation 的约定一致）
    src = _endpoint(rec.get("from_kind", "person"), rec["from_person_id"])
    dst = _endpoint(rec["target_kind"], rec["target_id"])
    suffix = _relation_suffix(rec["relation_type"])
    if src is None or dst is None:
        out.skip(rel_id, "target_kind", "关系的一端是事项，事项不在旧人物库里")
        return
    if src not in out.entities or dst not in out.entities:
        out.skip(rel_id, "target_id", "关系的一端已删除或已合并")
        return
    if suffix is None:
        out.skip(rel_id, "relation_type", "关系类型做不成谓词后缀")
        return
    start, end = _date(rec["valid_from"]), _date(rec["valid_to"])
    pairs = [(src, dst), (dst, src)] if rec["symmetric"] else [(src, dst)]
    for subject, other in pairs:
        out.add(subject, f"rel.{suffix}", other, legacy_id=rel_id, field_name="relation_type",
                valid_from=start, valid_to=end)
    for name in ("role", "note"):
        if str(rec[name]).strip():
            out.skip(rel_id, name, "关系的角色与备注没有对应的断言字段")


def _note_text(rec: dict[str, Any]) -> str:
    """笔记的各段拼成一段文字：标题、地点、正文、摘要、决定、待定、附件，一个都不丢。"""
    lines = [f"标题：{rec['title']}" if rec["title"] else "",
             f"地点：{rec['location']}" if rec["location"] else "",
             rec["content"],
             f"摘要：{rec['summary']}" if rec["summary"] else "",
             "决定：" + "；".join(rec["decisions"]) if rec["decisions"] else "",
             "待定：" + "；".join(rec["open_questions"]) if rec["open_questions"] else "",
             "附件：" + "、".join(rec["attachment_file_ids"]) if rec["attachment_file_ids"] else ""]
    return "\n".join(line for line in lines if line)


def _map_note(out: _Collector, rec: dict[str, Any]) -> None:
    """一条互动笔记 → 关联的每个人（及组织）身上一条 ``note.interaction``。"""
    note_id = rec["id"]
    subjects = [s for s in (*map(_person_id, rec["person_ids"]), *map(_org_id, rec["org_ids"]))
                if s in out.entities]
    if not subjects:
        out.skip(note_id, "person_ids", "笔记没关联在用的人物或组织")
        return
    value = _note_text(rec)
    occurred = datetime.fromtimestamp(rec["occurred_at"], tz=UTC)
    for subject in subjects:
        before = len(out.skipped)
        out.add(subject, "note.interaction", value, legacy_id=note_id, field_name="content",
                valid_from=occurred)
        if len(out.skipped) > before:
            # 同一段文字对每个主语都过不了同一条规则，原因记一条就够
            return


def map_work_memory(items: Sequence[WorkMemory]) -> LegacyBatch:
    """把旧工作记忆映射成主语为主人自己的 ``note.memory`` 草稿（只映射，不执行）。

    只收 ``status="active"``（候选、被拒、被更正掉的旧修订、删掉的都不要）。没有引用的
    ``confirmed_fact`` 拿不出证据，整条跳过并记原因。实体草稿为空。
    """
    out = _Collector()
    me = SubjectRef("self", "我")
    for item in items:
        if item.status != "active":
            continue
        valid_to = (datetime.fromtimestamp(item.valid_until, tz=UTC)
                    if item.valid_until is not None else None)
        if item.kind == "user_assertion":
            out.add(me, "note.memory", item.text, legacy_id=item.id, field_name="text",
                    source_ref=f"legacy:work_memory:{item.id}", valid_to=valid_to)
        elif item.citation is None:
            out.skip(item.id, "citation", "确认过的事实没有引用，拿不出证据")
        else:
            ref = f"legacy:knowledge:{item.citation.source_id}#{item.citation.ordinal}"
            out.add(me, "note.memory", item.text, legacy_id=item.id, field_name="text",
                    provenance="verified", label=VERIFIED, source_ref=ref, valid_to=valid_to)
    return out.batch()
