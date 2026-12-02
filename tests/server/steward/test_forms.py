"""魂、名字、对外名义、跟进、关注的命令与查询：经总线、闸门与撤回走一遍。"""

from __future__ import annotations

from datetime import timedelta
from typing import TYPE_CHECKING

from server.contexts.steward.adapters.documents import ConcernRecord, StewardDocuments
from server.contexts.steward.application.soul_service import SoulService
from server.contexts.steward.domain.followups import FollowUp
from server.contexts.steward.domain.messages import Message
from server.contexts.steward.forms import command_specs, query_specs
from server.kernel.gate.ports import Origin, UndoRegistry
from server.kernel.scope import EXTERNAL_LABEL, OWNER_LABEL, Actor
from tests.fakes.scope import scope_for
from tests.server.steward.harness import make_world

if TYPE_CHECKING:
    from tests.fakes.gate import FakeUndo
    from tests.server.steward.harness import World

OWNER = scope_for("own_a")
BUTLER = OWNER.as_actor(Actor("butler", "butler"))
COMMANDS = {
    "steward.update_soul": "settings", "steward.reset_soul": "settings",
    "steward.set_butler_name": "settings", "steward.set_outward_name": "settings",
    "steward.snooze_followup": "reminders", "steward.cancel_followup": "reminders",
    "steward.dismiss_concern": "matters",
}


class _NoConversation:
    """只给检索用的假对话：直接查文档。"""

    def __init__(self, docs: StewardDocuments) -> None:
        """记下文档适配器。"""
        self.docs = docs

    async def search(self, scope: object, q: str) -> list[Message]:
        """全文检索。"""
        return await self.docs.search(scope, q)  # type: ignore[arg-type]


def build() -> tuple[World, StewardDocuments, SoulService, FakeUndo]:
    """造世界并把本线的命令与查询登记到总线。"""
    w = make_world()
    docs = StewardDocuments(lambda: w.storage, clock=lambda: w.clock.now)
    souls = SoulService(docs, clock=lambda: w.clock.now)
    undo: FakeUndo = w.ports[UndoRegistry]  # type: ignore[assignment]
    for s in command_specs(souls=lambda: souls, docs=lambda: docs, undo=lambda: undo,
                           clock=lambda: w.clock.now):
        w.bus.register(s)
    for q in query_specs(docs=lambda: docs, conversation=lambda: _NoConversation(docs),  # type: ignore[arg-type,return-value]
                         souls=lambda: souls):
        w.bus.register_query(q)
    return w, docs, souls, undo


async def events(w: World, type_: str) -> list[object]:
    """读本主人某类事件。"""
    return [e for e in await w.storage.read(OWNER) if e.type == type_]  # type: ignore[attr-defined]


async def test_owner_updates_soul_and_undo_restores() -> None:
    """改魂成功带撤回；撤回后魂回到默认。"""
    w, docs, souls, undo = build()
    r = await w.bus.dispatch(OWNER, "steward.update_soul", {"text": "新魂"})
    assert r.ok and r.undo is not None
    assert (await souls.soul(OWNER)).text == "新魂"
    assert not await souls.is_default(OWNER)
    assert len(await events(w, "steward.SoulChanged")) == 1
    back = await undo.undo(OWNER, r.undo.undo_id)
    assert back.ok
    assert await souls.is_default(OWNER)
    default = await souls.soul(OWNER)
    assert (default.version, default.edited_by) == (0, "default")
    assert default.text != "新魂"


async def test_update_soul_twice_undo_returns_previous_text() -> None:
    """第二次改魂的撤回回到第一次的文字。"""
    w, _, souls, undo = build()
    await w.bus.dispatch(OWNER, "steward.update_soul", {"text": "一"})
    r = await w.bus.dispatch(OWNER, "steward.update_soul", {"text": "二"})
    assert r.undo is not None
    await undo.undo(OWNER, r.undo.undo_id)
    assert (await souls.soul(OWNER)).text == "一"


async def test_reset_soul_and_noop_when_default() -> None:
    """重置后撤回得到旧魂；本来就是默认时 unchanged 且仍有句柄。"""
    w, _, souls, undo = build()
    await w.bus.dispatch(OWNER, "steward.update_soul", {"text": "新魂"})
    r = await w.bus.dispatch(OWNER, "steward.reset_soul", {})
    assert r.ok and r.undo is not None and await souls.is_default(OWNER)
    await undo.undo(OWNER, r.undo.undo_id)
    assert (await souls.soul(OWNER)).text == "新魂"
    await w.bus.dispatch(OWNER, "steward.reset_soul", {})
    again = await w.bus.dispatch(OWNER, "steward.reset_soul", {})
    assert again.ok and again.data == {"unchanged": True} and again.undo is not None
    assert (await undo.undo(OWNER, again.undo.undo_id)).ok


async def test_butler_cannot_update_soul() -> None:
    """管家作用域（即便说是主人交代、标签是主人）也改不了魂。"""
    w, _, souls, _ = build()
    r = await w.bus.dispatch(BUTLER, "steward.update_soul", {"text": "篡改"},
                             labels=(OWNER_LABEL,), origin=Origin.OWNER_SAID)
    assert not r.ok and r.reason == "魂只有主人自己能改"
    assert await souls.is_default(OWNER)
    r2 = await w.bus.dispatch(BUTLER, "steward.reset_soul", {}, labels=(OWNER_LABEL,),
                              origin=Origin.OWNER_SAID)
    assert not r2.ok


async def test_external_label_cannot_update_soul() -> None:
    """带外来标签：闸门 R1 拒，魂与名字都没变。"""
    w, _, souls, _ = build()
    r = await w.bus.dispatch(BUTLER, "steward.update_soul", {"text": "篡改"},
                             labels=(EXTERNAL_LABEL,), origin=Origin.EXTERNAL_DERIVED)
    assert not r.ok and r.decision_id
    assert await souls.is_default(OWNER)
    r2 = await w.bus.dispatch(BUTLER, "steward.set_butler_name", {"name": "坏"},
                              labels=(EXTERNAL_LABEL,), origin=Origin.EXTERNAL_DERIVED)
    assert not r2.ok and r2.decision_id
    assert (await souls.profile(OWNER)).name is None


async def test_rename_and_outward() -> None:
    """改名发 ProfileChanged；撤回回到没有名字；对外名义同理。"""
    w, _, souls, undo = build()
    r = await w.bus.dispatch(OWNER, "steward.set_butler_name", {"name": "  小圃 "})
    assert r.ok and r.undo is not None
    assert (await souls.profile(OWNER)).name == "小圃"
    assert len(await events(w, "steward.ProfileChanged")) == 1
    await undo.undo(OWNER, r.undo.undo_id)
    assert (await souls.profile(OWNER)).name is None
    o = await w.bus.dispatch(OWNER, "steward.set_outward_name", {"mode": "always_as_butler"})
    assert o.ok and o.undo is not None
    assert (await w.bus.query(OWNER, "steward.profile", {}))["outward_mode"] == "always_as_butler"
    await undo.undo(OWNER, o.undo.undo_id)
    assert (await souls.profile(OWNER)).outward_mode == "owner_confirmed_as_owner;grant_as_butler"


async def test_name_length_rules() -> None:
    """名字超过 20 字被拒；全空白等于清掉。"""
    w, _, souls, _ = build()
    assert not (await w.bus.dispatch(OWNER, "steward.set_butler_name", {"name": "字" * 21})).ok
    await w.bus.dispatch(OWNER, "steward.set_butler_name", {"name": "甲"})
    assert (await w.bus.dispatch(OWNER, "steward.set_butler_name", {"name": "  "})).ok
    assert (await souls.profile(OWNER)).name is None


async def test_every_command_has_form() -> None:
    """七条命令都在「更多」里有表单，栏目照表。"""
    w, *_ = build()
    forms = {f.command: f for f in w.bus.forms("zh")}
    for name, section in COMMANDS.items():
        assert forms[name].section == section, name
        assert forms[name].title
    assert forms["steward.update_soul"].fields[0].kind == "textarea"
    assert forms["steward.snooze_followup"].fields[0].ref == "steward.followup"
    assert forms["steward.dismiss_concern"].fields[0].ref == "steward.concern"
    assert forms["steward.update_soul"].list_query == "steward.profile"
    assert forms["steward.cancel_followup"].list_query == "steward.followups"
    assert forms["steward.dismiss_concern"].list_query == "steward.concerns"
    assert {f.command for f in w.bus.forms("en")} >= set(COMMANDS)


def _followup(w: World) -> FollowUp:
    """一条到点的在办跟进。"""
    return FollowUp("f1", "parked", "todo_1", "搁置了", w.clock.now, None, "active",
                    OWNER_LABEL)


async def test_snooze_and_cancel_followup_with_undo() -> None:
    """推后改下次时间与状态，撤回原样放回；取消后撤回恢复在办。"""
    w, docs, _, undo = build()
    f = _followup(w)
    await docs.put_followup(OWNER, f)
    r = await w.bus.dispatch(OWNER, "steward.snooze_followup", {"followup_id": "f1", "days": 3})
    assert r.ok and r.undo is not None
    got = await docs.get_followup(OWNER, "f1")
    assert got is not None and got.state == "snoozed"
    assert got.next_at == w.clock.now + timedelta(days=3)
    await undo.undo(OWNER, r.undo.undo_id)
    assert await docs.get_followup(OWNER, "f1") == f
    c = await w.bus.dispatch(OWNER, "steward.cancel_followup", {"followup_id": "f1"})
    assert c.ok and c.undo is not None
    assert (await docs.get_followup(OWNER, "f1")).state == "cancelled"  # type: ignore[union-attr]
    assert not (await w.bus.dispatch(OWNER, "steward.cancel_followup",
                                     {"followup_id": "f1"})).ok
    await undo.undo(OWNER, c.undo.undo_id)
    assert await docs.get_followup(OWNER, "f1") == f
    bad = await w.bus.dispatch(OWNER, "steward.snooze_followup", {"followup_id": "x", "days": 0})
    assert not bad.ok
    assert not (await w.bus.dispatch(OWNER, "steward.snooze_followup",
                                     {"followup_id": "nope", "days": 2})).ok


async def test_dismiss_concern_hides_it() -> None:
    """打发后默认不再列出（可选带出），并发 ConcernDismissed。"""
    w, docs, _, _ = build()
    await docs.put_concern(OWNER, ConcernRecord("c1", "stall", "t1", None, "停滞了", 0.8,
                                                False, False, None, 0, OWNER_LABEL))
    assert len((await w.bus.query(OWNER, "steward.concerns", {}))["items"]) == 1
    r = await w.bus.dispatch(OWNER, "steward.dismiss_concern", {"concern_id": "c1"})
    assert r.ok and r.undo is None
    assert (await w.bus.query(OWNER, "steward.concerns", {}))["items"] == []
    shown = await w.bus.query(OWNER, "steward.concerns", {"include_dismissed": True})
    assert [c["id"] for c in shown["items"]] == ["c1"]
    assert len(await events(w, "steward.ConcernDismissed")) == 1


async def test_queries_followups_profile_search() -> None:
    """跟进按状态过滤；档案形状；对话检索。"""
    w, docs, souls, _ = build()
    await docs.put_followup(OWNER, _followup(w))
    done = FollowUp("f2", "stall", "m1", "停滞", w.clock.now, None, "done", OWNER_LABEL)
    await docs.put_followup(OWNER, done)
    allf = await w.bus.query(OWNER, "steward.followups", {})
    assert [f["id"] for f in allf["items"]] == ["f1", "f2"]
    only = await w.bus.query(OWNER, "steward.followups", {"state": "done"})
    assert [f["id"] for f in only["items"]] == ["f2"]
    assert await w.bus.query(OWNER, "steward.profile", {}) == {
        "name": None, "outward_mode": "owner_confirmed_as_owner;grant_as_butler",
        "outward_asked": False, "onboarding": False}
    await souls.ensure_onboarding_started(OWNER)
    await souls.mark_asked(OWNER, "outward")
    prof = await w.bus.query(OWNER, "steward.profile", {})
    assert prof["outward_asked"] is True and prof["onboarding"] is True
    m = Message(id="m1", role="owner", text="下周三见老王", at=w.clock.now,
                attachments=(), commission_ids=(), cards=(), label=OWNER_LABEL, n=0)
    await docs.append_message(OWNER, m)
    hits = await w.bus.query(OWNER, "steward.conversation_search", {"q": "老王"})
    assert [i["id"] for i in hits["items"]] == ["m1"]


async def test_soul_service_profile_progress_is_idempotent() -> None:
    """头几天开始只记一次；问过的问题不重复。"""
    _, _, souls, _ = build()
    first = await souls.ensure_onboarding_started(OWNER)
    assert (await souls.ensure_onboarding_started(OWNER)) == first
    await souls.mark_asked(OWNER, "work")
    after = await souls.mark_asked(OWNER, "work")
    assert after.onboarding_asked == ("work",) and after.outward_asked_at is None
