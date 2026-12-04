"""八条命令、三条查询的登记（契约稿第 13.2 节）：效应、变更、撤回、栏目、``facts`` 钩子与表单。"""

from __future__ import annotations

from dataclasses import replace

import pytest

from server.contexts.outbound.application.commands import create_draft
from server.contexts.outbound.application.inputs import CreateDraft
from server.contexts.outbound.forms import command_specs, query_specs
from server.kernel.commands import CommandContext
from server.kernel.config_sections.v2_outbound import OutboundSection
from server.kernel.gate.ports import EffectClass, Origin
from tests.server.outbound.rig import OWNER, ZHANG, Rig

TABLE = {
    "outbound.create_draft": (EffectClass.OWNER_DOMAIN, "create", True, "connections", False),
    "outbound.edit_draft": (EffectClass.OWNER_DOMAIN, "modify", True, "connections", False),
    "outbound.discard_draft": (EffectClass.OWNER_DOMAIN, "delete", False, "connections", False),
    "outbound.send_mail": (EffectClass.OUTWARD, "create", True, "connections", True),
    "outbound.send_message": (EffectClass.OUTWARD, "create", True, "connections", True),
    "outbound.send_invite": (EffectClass.OUTWARD, "create", True, "connections", True),
    "outbound.respond_invite": (EffectClass.COMMITMENT, "create", True, "calendar", True),
    "outbound.cancel_invite": (EffectClass.OUTWARD, "delete", True, "calendar", True),
}
"""命令名 →（效应，变更，undoable，栏目，有没有 facts 钩子）。"""


def test_command_table() -> None:
    """八条命令逐条照契约稿第 13.2 节；对外与承诺的都声明了 facts 钩子。"""
    rig = Rig()
    specs = {s.name: s for s in command_specs(rig.ports)}
    assert set(specs) == set(TABLE)
    for name, (effect, change, undoable, section, has_facts) in TABLE.items():
        spec = specs[name]
        assert (spec.effect, spec.change, spec.undoable, spec.form.section,
                spec.facts is not None) == (effect, change, undoable, section, has_facts), name
        assert spec.title["zh"] and spec.title["en"]


def test_queries() -> None:
    """三条查询。"""
    rig = Rig()
    assert [q.name for q in query_specs(rig.ports)] == [
        "outbound.drafts", "outbound.invitations", "outbound.sent"]


@pytest.mark.parametrize("locale", ["zh", "en"])
def test_forms_render(locale: str) -> None:
    """表单中英都能渲染；收件人是文字控件，拟稿号是引用控件，渠道与答复是下拉。"""
    rig = Rig()
    forms = {f.command: f.as_json() for f in rig.bus.forms(locale)}
    create = {f["name"]: f for f in forms["outbound.create_draft"]["fields"]}
    assert create["to"]["kind"] == "text" and create["to"]["required"]
    assert create["channel"]["kind"] == "select"
    assert set(create["channel"]["options"]) == {"mail", "message", "invite"}
    send = {f["name"]: f for f in forms["outbound.send_mail"]["fields"]}
    assert send["draft_id"]["kind"] == "ref" and not send["to"]["required"]
    respond = {f["name"]: f for f in forms["outbound.respond_invite"]["fields"]}
    assert respond["invitation_id"]["ref"] == "outbound.invitation"


async def test_form_submission_roundtrip() -> None:
    """表单交回的是文字：逗号分隔的联系人号也能建稿（「更多」里手动做得完，红线 8）。"""
    rig = Rig()
    result = await rig.bus.dispatch(OWNER, "outbound.create_draft", {
        "channel": "message", "to": f" {ZHANG} ,", "body": "到了"})
    assert result.ok, result.reason
    view = await rig.bus.query(OWNER, "outbound.drafts", {"state": "draft"})
    [draft] = view["drafts"]
    assert draft["to"] == [{"contact_id": ZHANG, "name": "张伟"}]
    assert set(draft) == {"id", "version", "channel", "to", "cc", "subject", "body", "state",
                          "decision_id", "wait_until", "on_silence", "sign_as", "created_at",
                          "updated_at", "trust", "edited_by"}


def test_section_defaults() -> None:
    """配置段的字段与默认值照稿第 5.9 节；管家能调的命令只有改稿。"""
    s = OutboundSection()
    assert (s.invitation_horizon_days, s.invitation_scan_minutes, s.invitation_refresh_minutes,
            s.max_recipients, s.body_max_chars, s.preview_chars, s.resolve_cache_seconds) == (
        30, 30, 5, 20, 20_000, 500, 60)
    assert s.butler_commands == ("outbound.edit_draft",)


async def test_limits_from_section() -> None:
    """上限取自配置段：段里收件人上限改成 1，两个收件人就拒。"""
    rig = Rig()
    ports = replace(rig.ports, settings=OutboundSection(max_recipients=1))
    model = CreateDraft.model_validate({"channel": "mail", "to": f"{ZHANG},fake.contact:3",
                                        "body": "x"})
    ctx = CommandContext(labels=(), origin=Origin.OWNER_SAID, decision_id="d",
                         idempotency_key=None)
    result = await create_draft(ports, OWNER, model, ctx)
    assert not result.ok and "1 人" in (result.reason or "")
