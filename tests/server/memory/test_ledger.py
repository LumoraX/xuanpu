"""断言账本的测试：出处、幂等与取代、改撤证恢复、忘掉、偏好、检索、上限与主人隔离。

对应设计稿第 6 节验收 1、2、5、6、9 的 API 部分。
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from typing import Any

import pytest

from server.contexts.memory.adapters.documents import MemoryDocuments
from server.contexts.memory.adapters.index import NS_ASSERTION
from server.contexts.memory.api import (
    AssertionDraft,
    PreferenceIsGrant,
    ProvenanceViolation,
    SubjectRef,
)
from server.contexts.memory.application import Limits
from server.contexts.memory.application.service import MemoryService
from server.contexts.memory.domain.errors import MemoryLimitReached
from server.contexts.memory.domain.model import SELF_ID
from server.kernel.errors import ConflictError, InvalidRequestError, NotFoundError
from server.kernel.gate.ports import EffectClass
from server.kernel.scope import EXTERNAL_LABEL, OWNER_LABEL, Compartment, Label
from server.kernel.storage.memory import MemoryStorage
from tests.fakes.scope import scope_for

T0 = datetime(2026, 12, 1, 8, 0, tzinfo=UTC)
A, B = scope_for("own_a"), scope_for("own_b")
VERIFIED = Label(Compartment.private(), "verified")
INFERRED = Label(Compartment.private(), "inferred")
ZS = SubjectRef("person", "张三")
DOCS = MemoryDocuments()


class Clock:
    """可拨的假时钟：每读一次往后走一秒，记录时间各不相同。"""

    def __init__(self) -> None:
        """从 ``T0`` 开始。"""
        self.n = 0

    def __call__(self) -> datetime:
        """当前时间。"""
        self.n += 1
        return T0.replace(second=self.n % 60, minute=self.n // 60)


def make(limits: Limits | None = None) -> tuple[MemoryService, MemoryStorage]:
    """造记忆服务与内存存储。"""
    st = MemoryStorage(clock=lambda: T0)
    return MemoryService(storage=lambda: st, clock=Clock(), limits=limits or Limits()), st


def d(subject: str | SubjectRef = ZS, predicate: str = "city", value: str = "杭州",
      **kw: Any) -> AssertionDraft:
    """造一份主人说的草稿；``kw`` 覆盖其余字段。"""
    args: dict[str, Any] = {"subject": subject, "predicate": predicate, "value": value,
                            "provenance": "owner_said", "source_kind": "owner_message",
                            "source_ref": "msg_1", "label": OWNER_LABEL}
    args.update(kw)
    return AssertionDraft(**args)


def pending(value: str = "上海", **kw: Any) -> AssertionDraft:
    """造一份外部来的待核实草稿。"""
    args: dict[str, Any] = {"provenance": "pending", "source_kind": "observation",
                            "source_ref": "obs_1", "label": EXTERNAL_LABEL}
    args.update(kw)
    return d(value=value, **args)


async def events(st: MemoryStorage, scope: Any = A) -> list[tuple[str, dict[str, Any]]]:
    """某主人已提交的事件（类型，载荷）。"""
    return [(e.type, e.payload) for e in await st.read(scope)]


async def test_find_orders_by_provenance() -> None:
    """验收 1：同一个人四种出处各一条，按主人说的、已证实、待核实、推演返回，各带来源引用。"""
    mem, _ = make()
    await mem.record(A, d(predicate="occupation", value="工程师", provenance="inferred",
                          source_kind="inference", source_ref=None, label=INFERRED))
    await mem.record(A, pending(predicate="title", value="总监"))
    await mem.record(A, d(predicate="works_at", value="某公司", provenance="verified",
                          source_kind="observation", source_ref="obs_9", label=VERIFIED))
    said = await mem.record(A, d())
    got = await mem.find(A, subject=said.subject)
    assert [(a.provenance, a.source_ref) for a in got] == [
        ("owner_said", "msg_1"), ("verified", "obs_9"), ("pending", "obs_1"),
        ("inferred", None)]
    assert {a.subject for a in got} == {said.subject}


async def test_external_owner_said_or_verified_rejected_without_docs() -> None:
    """验收 2：外部内容声称主人说的或已证实：构造就抛；绕过构造账本也抛，库里零新文档。"""
    mem, st = make()
    with pytest.raises(ProvenanceViolation):
        d(label=EXTERNAL_LABEL)
    with pytest.raises(ProvenanceViolation):
        d(provenance="verified", label=EXTERNAL_LABEL)
    for claimed in ("owner_said", "verified"):
        forged = pending()
        object.__setattr__(forged, "provenance", claimed)  # 绕过构造时的校验
        with pytest.raises(ProvenanceViolation):
            await mem.record(A, forged)
    assert await st.collections(A) == [] and await st.index_entries(A) == []
    assert await events(st) == []


async def test_external_pending_value_limit() -> None:
    """验收 2：外部待核实的值超 500 字抛，500 字记下。"""
    mem, _ = make()
    with pytest.raises(InvalidRequestError):
        await mem.record(A, pending("长" * 501))
    got = await mem.record(A, pending("长" * 500))
    assert got.provenance == "pending" and got.state == "active" and len(got.value) == 500


async def test_record_is_idempotent() -> None:
    """同主语同谓词同值：交回已有那条，不加配额、不发事件，撤回句柄挂上去。"""
    mem, st = make()
    first = await mem.record(A, d())
    again = await mem.ledger.record(A, d(source_ref="msg_2"), undo_id="und_1")
    assert again.id == first.id and again.revision_id == first.revision_id
    assert (await DOCS.quota(st.documents, A)).assertions == 1
    assert [t for t, _ in await events(st)].count("memory.AssertionRecorded") == 1
    assert (await mem.ledger.get(A, first.id)).undo_ids == ("und_1",)


async def test_owner_said_supersedes_non_owner() -> None:
    """新的主人说的让同主语同谓词的非主人出处那条转入修订历史；推演的新值并存。"""
    mem, st = make()
    old = await mem.record(A, pending())
    new = await mem.record(A, d())
    assert new.id == old.id and new.revision_id != old.revision_id
    assert new.provenance == "owner_said" and new.value == "杭州"
    assert [r.value for r in await mem.ledger.history(A, old.id)] == ["上海", "杭州"]
    assert ("memory.AssertionCorrected", {"assertion_id": old.id,
                                          "revision_id": new.revision_id}) in await events(st)
    guess = await mem.record(A, d(value="苏州", provenance="inferred", source_kind="inference",
                                  label=INFERRED))
    assert guess.id != new.id
    assert [a.value for a in await mem.find(A, subject=new.subject)] == ["杭州", "苏州"]


async def test_correct_keeps_history() -> None:
    """改正：同一 id、新修订、只见新值；历史有旧值；``include_inactive`` 带出 corrected。"""
    mem, st = make()
    item = await mem.record(A, pending())
    new = await mem.correct(A, item.id, "杭州")
    assert new.id == item.id and new.revision_id != item.revision_id
    assert new.provenance == "owner_said" and new.label.trust == "owner"
    assert [a.value for a in await mem.find(A, subject=item.subject)] == ["杭州"]
    assert [r.value for r in await mem.ledger.history(A, item.id)] == ["上海", "杭州"]
    both = await mem.find(A, subject=item.subject, include_inactive=True)
    assert [(a.value, a.state, a.revision_id) for a in both] == [
        ("杭州", "active", new.revision_id), ("上海", "corrected", item.revision_id)]
    assert (await events(st))[-1] == ("memory.AssertionCorrected", {
        "assertion_id": item.id, "revision_id": new.revision_id})


async def test_correct_keeps_sensitivity() -> None:
    """改正沿用敏感度：关于别人的健康状况改了之后仍是 private。"""
    mem, _ = make()
    item = await mem.record(A, d(predicate="health", value="腰不好"))
    assert item.label.sensitivity == "private"
    new = await mem.correct(A, item.id, "腰好了")
    assert new.label.sensitivity == "private" and new.label.trust == "owner"


async def test_retract_and_restore() -> None:
    """撤回后 ``find`` 不见、索引没了、``include_inactive`` 见；恢复回旧修订后又在用。"""
    mem, st = make()
    item = await mem.record(A, d())
    gone = await mem.ledger.retract(A, item.id, undo_id="und_2")
    assert gone.state == "retracted"
    assert await mem.find(A, subject=item.subject) == []
    assert await st.index.search(A, NS_ASSERTION, "杭州") == []
    assert [a.state for a in await mem.find(A, subject=item.subject,
                                            include_inactive=True)] == ["retracted"]
    with pytest.raises(ConflictError):
        await mem.correct(A, item.id, "苏州")
    with pytest.raises(ConflictError):
        await mem.ledger.retract(A, item.id)
    back = await mem.ledger.restore(A, item.id, revision_id=item.revision_id, state="active")
    assert back.state == "active" and back.value == "杭州"
    assert [h.id for h in await st.index.search(A, NS_ASSERTION, "杭州")] == [item.id]
    types = [t for t, _ in await events(st)]
    assert types[-2:] == ["memory.AssertionRetracted", "memory.AssertionRestored"]


async def test_restore_to_old_revision_and_foreign_revision() -> None:
    """恢复把当前修订指回旧值；别的断言的修订抛 ``NotFoundError``。"""
    mem, _ = make()
    item = await mem.record(A, d())
    other = await mem.record(A, d(predicate="title", value="经理"))
    await mem.correct(A, item.id, "苏州")
    back = await mem.ledger.restore(A, item.id, revision_id=item.revision_id, state="active")
    assert back.value == "杭州"
    with pytest.raises(NotFoundError):
        await mem.ledger.restore(A, item.id, revision_id=other.revision_id, state="active")


async def test_confirm_needs_evidence() -> None:
    """证实：要证据；待核实变已证实、带证据引用；主人说的不用证实。"""
    mem, _ = make()
    item = await mem.record(A, pending())
    with pytest.raises(InvalidRequestError):
        await mem.ledger.confirm(A, item.id, evidence_ref=" ")
    ok = await mem.ledger.confirm(A, item.id, evidence_ref="msg_7")
    assert ok.provenance == "verified" and ok.source_ref == "msg_7"
    assert ok.label.trust == "verified" and ok.value == "上海"
    with pytest.raises(ConflictError):
        await mem.ledger.confirm(A, item.id, evidence_ref="msg_8")
    said = await mem.record(A, d(predicate="title", value="经理"))
    with pytest.raises(ConflictError):
        await mem.ledger.confirm(A, said.id, evidence_ref="msg_9")


async def test_forget_removes_everything() -> None:
    """忘掉：断言、全部修订、索引都删，配额减一；事件只带 id 与撤回句柄；再忘抛。"""
    mem, st = make()
    item = await mem.ledger.record(A, d(), undo_id="und_1")
    await mem.correct(A, item.id, "苏州")
    await mem.forget(A, item.id)
    assert await DOCS.all_assertions(st.documents, A) == []
    assert await DOCS.revisions_of(st.documents, A, item.id) == []
    assert ("memory.assertion", item.id) not in await st.index_entries(A)
    assert (await DOCS.quota(st.documents, A)).assertions == 0
    assert (await events(st))[-1] == ("memory.AssertionForgotten", {
        "kind": "assertion", "target_id": item.id, "undo_ids": ["und_1"]})
    with pytest.raises(NotFoundError):
        await mem.forget(A, item.id)


async def test_event_payloads_carry_no_values() -> None:
    """事件载荷里没有值、名字与谓词原文。"""
    mem, st = make()
    item = await mem.record(A, d(value="西湖边的小区"))
    await mem.correct(A, item.id, "钱塘江边")
    await mem.forget(A, item.id)
    dumped = json.dumps([p for _, p in await events(st)], ensure_ascii=False)
    for word in ("西湖", "钱塘", "张三", "city"):
        assert word not in dumped


async def test_preference_visible_immediately() -> None:
    """验收 5：设了偏好紧接着就读得到；改、忘之后同样立即反映。"""
    mem, _ = make()
    pref = await mem.ledger.set_preference(A, "pref.briefing", "早上八点", source_ref="form:d1")
    assert pref.subject == SELF_ID and pref.applies_to == EffectClass.OWNER_DOMAIN
    assert [p.value for p in await mem.preferences(A)] == ["早上八点"]
    again = await mem.ledger.set_preference(A, "pref.briefing", "早上七点")
    assert again.id == pref.id
    assert [p.value for p in await mem.preferences(A)] == ["早上七点"]
    same = await mem.ledger.set_preference(A, "pref.briefing", "早上七点", undo_id="und_3")
    assert same.revision_id == again.revision_id
    await mem.forget(A, pref.id)
    assert await mem.preferences(A) == []
    with pytest.raises(InvalidRequestError):
        await mem.ledger.set_preference(A, "city", "杭州")


async def test_outward_preference_is_grant() -> None:
    """验收 6：想管对外动作的偏好抛 ``PreferenceIsGrant``，不记。"""
    mem, st = make()
    with pytest.raises(PreferenceIsGrant):
        await mem.record(A, d(subject="self", predicate="pref.no_ask", value="别问我",
                              applies_to=EffectClass.OUTWARD))
    with pytest.raises(PreferenceIsGrant):
        await mem.ledger.set_preference(A, "pref.no_ask", "别问我",
                                        applies_to=EffectClass.OUTWARD)
    assert await st.collections(A) == [] and await mem.preferences(A) == []


async def test_find_by_two_char_name_and_text() -> None:
    """``find(text=)``：两个字的别名精确匹配到主语（连待核实的也带出）；也能按值检索。"""
    mem, _ = make()
    zs = await mem.entities_svc.create(A, kind="person", name="张三", aliases=("老张",),
                                       label=OWNER_LABEL)
    said = await mem.record(A, d(subject=zs.id))
    rumor = await mem.record(A, pending("下周出差", subject=zs.id, predicate="current_focus"))
    assert [a.id for a in await mem.find(A, text="老张")] == [said.id, rumor.id]
    assert [a.id for a in await mem.find(A, text="杭州")] == [said.id]
    assert [a.id for a in await mem.find(A, subject=zs.id, text="出差")] == [rumor.id]
    assert await mem.find(A, subject=zs.id, text="北京") == []
    with pytest.raises(InvalidRequestError):
        await mem.find(A, text=" ")


async def test_find_unknown_subject_does_not_create() -> None:
    """解析不到的主语返回空，不建实体。"""
    mem, st = make()
    assert await mem.find(A, subject=SubjectRef("person", "王五")) == []
    assert await mem.find(A, subject="ent_none") == []
    assert await mem.find(A, subject="self") == []
    assert await st.collections(A) == []


async def test_plan_record() -> None:
    """先算计划：new 用预先分的 id；计划与事务里重算的对不上抛 ``ConflictError``。"""
    mem, _ = make()
    plan = await mem.ledger.plan_record(A, d())
    assert plan.kind == "new"
    got = await mem.ledger.record(A, d(), plan=plan)
    assert got.id == plan.assertion_id
    assert (await mem.ledger.plan_record(A, d())).kind == "existing"
    with pytest.raises(ConflictError):
        await mem.ledger.record(A, d(value="苏州"), plan=plan)


async def test_assertion_limit() -> None:
    """断言数到上限抛 ``MemoryLimitReached``、整个事务回滚；忘掉一条后又能记。"""
    mem, st = make(Limits(max_assertions=2))
    first = await mem.record(A, d())
    await mem.record(A, d(predicate="title", value="经理"))
    with pytest.raises(MemoryLimitReached):
        await mem.record(A, d(subject=SubjectRef("person", "李四")))
    assert await mem.entities(A, q="李四") == []
    assert (await DOCS.quota(st.documents, A)).entities == 1
    await mem.forget(A, first.id)
    await mem.record(A, d(subject=SubjectRef("person", "李四")))


async def test_ledger_isolated() -> None:
    """验收 9：主人 B 用主人 A 的实体 id、断言 id、修订 id 读改忘，一律 ``NotFoundError``。"""
    mem, _ = make()
    item = await mem.record(A, pending())
    subject = str(item.subject)
    ledger = mem.ledger
    assert await mem.find(B, subject=subject) == [] and await mem.find(B, text="上海") == []
    assert await mem.entity(B, subject) is None
    calls = [
        ledger.get(B, item.id), ledger.history(B, item.id), mem.correct(B, item.id, "x"),
        ledger.confirm(B, item.id, evidence_ref="msg_1"), ledger.retract(B, item.id),
        ledger.restore(B, item.id, revision_id=item.revision_id, state="active"),
        mem.forget(B, item.id), ledger.attach_undo(B, item.id, "und_1"),
        mem.record(B, d(subject=subject)),
    ]
    for call in calls:
        with pytest.raises(NotFoundError):
            await call
    got = await mem.ledger.get(A, item.id)
    assert got.current.value == "上海" and got.undo_ids == ()


async def test_attach_undo() -> None:
    """命令层补挂撤回句柄：重复挂只留一个。"""
    mem, _ = make()
    item = await mem.record(A, d())
    await mem.ledger.attach_undo(A, item.id, "und_1")
    await mem.ledger.attach_undo(A, item.id, "und_1")
    assert (await mem.ledger.get(A, item.id)).undo_ids == ("und_1",)
