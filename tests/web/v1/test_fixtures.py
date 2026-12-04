"""第一版夹具先过 schema：舞台事件、概览、对话消息、表单逐份校验，其余夹具核对形状与彼此一致。"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from jsonschema import Draft202012Validator, FormatChecker

from tests.fakes.experience_samples import STAGE_EVENT_INVALID

FIXTURES = Path(__file__).with_name("fixtures")
SPEC = Path(__file__).resolve().parents[3] / "spec"

LOCALES = ("zh", "en")
ALL_KINDS = {"text", "textarea", "number", "bool", "date", "datetime", "select",
             "multiselect", "file", "secret", "ref"}
SECTIONS_BUT_GRANTS = {"files", "matters", "todos", "calendar", "reminders", "people",
                       "connections", "records", "settings"}
LIVE_QUERIES = {"governance.records", "governance.pending_decisions", "governance.undoables",
                "connections.list"}
"""假服务按内存状态现算的查询；其余查询的结果来自 ``queries.json``。"""


def _validator(relative: str) -> Draft202012Validator:
    """按 ``spec/`` 下的一份 schema 造带格式检查的校验器。"""
    schema = json.loads((SPEC / relative).read_text(encoding="utf-8"))
    Draft202012Validator.check_schema(schema)
    return Draft202012Validator(schema, format_checker=FormatChecker())


STAGE = _validator("experience/v1/stage-event.schema.json")
OVERVIEW = _validator("experience/v1/overview.schema.json")
MESSAGE = _validator("experience/v1/conversation-message.schema.json")
FORM = _validator("forms/v1.schema.json")


def load(name: str) -> Any:
    """读一份夹具。"""
    return json.loads((FIXTURES / f"{name}.json").read_text(encoding="utf-8"))


def _errors(validator: Draft202012Validator, instance: Any) -> list[str]:
    """校验错误的可读列表（空表示合法）。"""
    return [error.message for error in validator.iter_errors(instance)]


def test_stream_envelopes_are_well_formed() -> None:
    """事件流夹具：信封字段齐全、seq 递增、stage 要么合法要么 null，event_ref 指回本条事件。"""
    events = load("stream")
    keys = {"event_id", "seq", "type", "actor", "at", "commission_id", "causation_id",
            "payload", "trust", "stage"}
    seqs = [event["seq"] for event in events]
    assert seqs == sorted(set(seqs)) and seqs[0] >= 1
    for event in events:
        assert set(event) == keys, event["event_id"]
        assert event["trust"] in {"owner", "verified", "external", "inferred"}
        if event["stage"] is not None:
            assert _errors(STAGE, event["stage"]) == [], event["event_id"]
            assert event["stage"]["event_ref"] == event["event_id"]
            assert event["stage"]["commission_id"] == event["commission_id"]


def test_stream_covers_the_commission_story() -> None:
    """事件流夹具讲完一件委托：开、两个匠人接力、验收、回复、收口；另有第二件委托与不属委托的事件。"""
    events = load("stream")
    types = [event["type"] for event in events]
    for needed in ("steward.CommissionOpened", "workshop.JobAccepted", "steward.ReplySent",
                   "steward.CommissionClosed"):
        assert needed in types, needed
    jobs = [event for event in events if event["type"] == "workshop.JobStarted"]
    first, relay = jobs[0], jobs[1]
    assert "relay_from" not in first["payload"]
    assert relay["payload"]["relay_from"] == first["payload"]["job_id"]
    commissions = {event["commission_id"] for event in events}
    assert None in commissions
    assert len(commissions - {None}) >= 2


def test_stage_fixture_matches_stream() -> None:
    """舞台夹具：每条合法、含一条等主人定的，且正是事件流里各条 stage 的投影。"""
    stage = load("stage")
    events = load("stream")
    for item in stage["events"]:
        assert _errors(STAGE, item) == [], item
    assert any(item["waiting_for_owner"] for item in stage["events"])
    assert stage["events"] == [e["stage"] for e in events if e["stage"] is not None]
    assert stage["last_seq"] == events[-1]["seq"]


def test_missing_event_ref_sample_is_rejected() -> None:
    """缺 ``event_ref`` 的反例不放夹具，取共用样本；它必须过不了 schema。"""
    assert "event_ref" not in STAGE_EVENT_INVALID[0]
    assert _errors(STAGE, STAGE_EVENT_INVALID[0]) != []


@pytest.mark.parametrize("name", ["overview", "overview-unavailable"])
def test_overview_fixtures_are_valid(name: str) -> None:
    """两份概览都合法。"""
    assert _errors(OVERVIEW, load(name)) == []


def test_overview_fills_every_block() -> None:
    """概览四块都有项；等我至少两项且有拍板类；通知里有打断类。"""
    overview = load("overview")
    for block in ("today", "waiting", "in_progress", "notifications"):
        assert overview[block], block
    assert "unavailable" not in overview
    assert len(overview["waiting"]) >= 2
    assert any(item["kind"] == "decision" and item["ref"] for item in overview["waiting"])
    assert any("interrupt" in item["kind"] for item in overview["notifications"])


def test_overview_unavailable_variant() -> None:
    """取不到通知的概览：通知块为空并列进 ``unavailable``。"""
    overview = load("overview-unavailable")
    assert overview["unavailable"] == ["notifications"]
    assert overview["notifications"] == []


def test_message_seed_is_valid() -> None:
    """对话种子：最早与最近的消息都合法，六种卡片（含两种提议卡）都出现，填充句两种角色都有。"""
    seed = load("messages-seed")
    messages = seed["early"] + seed["recent"]
    for message in messages:
        assert _errors(MESSAGE, message) == [], message["id"]
    ids = [message["id"] for message in messages]
    assert len(ids) == len(set(ids))
    kinds = {card["kind"] for message in messages for card in message["cards"]}
    assert kinds == {"result", "decision", "concern", "undo", "soul_proposal", "profile_proposal"}
    assert seed["filler"]["owner"] and seed["filler"]["butler"]


@pytest.mark.parametrize("locale", LOCALES)
def test_forms_are_valid(locale: str) -> None:
    """每种语言的表单都过 ``spec/forms/v1.schema.json``，命令名不重复。"""
    forms = load(f"forms.{locale}")["forms"]
    for form in forms:
        assert _errors(FORM, form) == [], form["command"]
    commands = [form["command"] for form in forms]
    assert len(commands) == len(set(commands))


def _skeleton(form: dict[str, Any]) -> tuple[Any, ...]:
    """表单里与语言无关的部分：命令、栏、查询、字段名、控件、必填、选项、引用。"""
    fields = tuple((f["name"], f["kind"], f["required"], tuple(f["options"]), f["ref"])
                   for f in form["fields"])
    return form["command"], form["section"], form["list_query"], fields


def test_forms_match_across_locales() -> None:
    """中英两份只差文案：结构一致，标题与标签都翻了。"""
    zh, en = load("forms.zh")["forms"], load("forms.en")["forms"]
    assert [_skeleton(f) for f in zh] == [_skeleton(f) for f in en]
    for left, right in zip(zh, en, strict=True):
        assert left["title"] != right["title"], left["command"]
        for a, b in zip(left["fields"], right["fields"], strict=True):
            assert a["label"] != b["label"], (left["command"], a["name"])


def test_forms_cover_sections_and_kinds() -> None:
    """表单覆盖除长期授权外的九栏、全部十一种控件；含 outward 命令与带列表查询的待办表单。"""
    forms = load("forms.zh")["forms"]
    assert {form["section"] for form in forms} == SECTIONS_BUT_GRANTS
    assert {field["kind"] for form in forms for field in form["fields"]} == ALL_KINDS
    assert any("outward" in form["command"] for form in forms)
    todo = next(form for form in forms if form["command"] == "agenda.create_todo")
    assert todo["section"] == "todos" and todo["list_query"] == "agenda.todos"


def test_every_list_query_has_a_result() -> None:
    """每个表单的列表查询要么在 ``queries.json`` 里、要么由假服务现算；结果是带数组字段的对象。"""
    queries = load("queries")
    for form in load("forms.zh")["forms"]:
        name = form["list_query"]
        if name is None or name in LIVE_QUERIES:
            continue
        assert name in queries, name
        assert any(isinstance(value, list) for value in queries[name].values()), name
    todos = queries["agenda.todos"]["todos"]
    assert todos and all({"id", "title"} <= set(todo) for todo in todos)


def test_governance_seed_is_consistent() -> None:
    """等我定的事与概览「等我」里的拍板项一一对应；撤回卡的撤回号可撤。"""
    queries = load("queries")
    pending = {d["decision_id"] for d in queries["governance.pending_decisions"]["decisions"]}
    waiting = {item["ref"] for item in load("overview")["waiting"] if item["kind"] == "decision"}
    assert pending == waiting
    undoable = {u["undo_id"] for u in queries["governance.undoables"]["undoables"]}
    seed = load("messages-seed")
    cards = [card for message in seed["recent"] for card in message["cards"]]
    assert {c["undo_id"] for c in cards if c["kind"] == "undo"} <= undoable
    assert {c["decision_id"] for c in cards if c["kind"] == "decision"} <= pending


def test_account_and_settings_shapes() -> None:
    """「我」用到的夹具形状与 http-api.md 第一版接口一致（主干上还没有的魂、名字照 W0b 第 9 节）。"""
    me = load("me")
    assert set(me) == {"owner_id", "email", "display_name", "locale", "timezone",
                       "model_configured", "login_methods", "preferences"}
    assert me["login_methods"] and all(set(m) == {"kind", "email", "verified"}
                                       and m["kind"] in {"password", "google", "feishu"}
                                       for m in me["login_methods"])
    assert set(me["preferences"]) == {"skin", "tianyan"}
    assert set(load("soul")) == {"text", "version", "is_default"}
    assert set(load("profile")) == {"name", "outward_mode", "outward_asked", "onboarding"}
    assert set(load("provider")) == {"configured", "provider", "display_name", "models",
                                     "supports_web_search", "key_hint", "base_url_host"}
    usage = load("usage")
    assert set(usage) == {"month", "timezone", "state", "cap", "totals", "by_purpose", "search",
                          "by_day", "priced"}
    assert set(usage["by_purpose"]) == {"owner_task", "proactive", "verification", "artisan",
                                        "onboarding", "indexing"}
    # 照真服务 ``server/kernel/models/usage.py`` 的 ``_totals_view``：金额字段叫 cost_estimate
    bucket_keys = {"input_tokens", "output_tokens", "calls", "cost_estimate"}
    assert set(usage["totals"]) == bucket_keys
    assert all(set(b) == bucket_keys for b in usage["by_purpose"].values())
    assert all(set(d) == {"date"} | bucket_keys for d in usage["by_day"])
    assert set(usage["search"]) == {"calls", "cost_estimate"}


NOTIFICATION_KEYS = {"notification_id", "kind", "urgency", "title", "body", "ref", "state",
                     "reason", "read", "merged_count", "at"}
SETTINGS_KEYS = {"brief_time", "quiet_start", "quiet_end", "daily_limit", "email_enabled",
                 "self_message_enabled", "email_available", "self_message_available",
                 "remaining_today"}


def test_notification_shapes() -> None:
    """通知夹具：列表项十一个字段、翻页游标、设置九个字段（照 ``server/kernel/notify``）。"""
    notifications = load("notifications")
    assert set(notifications) == {"items", "next_after", "settings", "remaining_today",
                                  "email_available"}
    for item in notifications["items"]:
        assert set(item) == NOTIFICATION_KEYS, item["notification_id"]
        assert item["urgency"] in {"interrupt", "digest"}
        assert item["state"] in {"delivered", "deferred"}
    assert set(notifications["settings"]) == SETTINGS_KEYS
    assert notifications["remaining_today"] == notifications["settings"]["remaining_today"]


CONNECTION_KEYS = {"id", "provider", "account", "status", "connected_at", "last_ok_at",
                   "capabilities"}
ASSERTION_KEYS = {"id", "subject", "predicate", "predicate_text", "value", "provenance",
                  "source_kind", "source_ref", "confidence", "recorded_at", "state",
                  "revision_id", "label", "valid_from", "valid_to", "applies_to"}


def test_connections_memory_artifacts_shapes() -> None:
    """连接、记忆与成果夹具的形状；成果的每个版本都有文件内容。"""
    connections = load("connections")
    assert set(connections) == {"connections", "primary", "search"}
    for item in connections["connections"]:
        assert set(item) == CONNECTION_KEYS
        assert item["provider"] in {"google", "feishu", "search-key"}
        assert item["status"] in {"active", "needs_reauth"}
        for cap in item["capabilities"]:
            assert set(cap) == {"kind", "reads", "writes", "enabled", "granted"}
            assert cap["writes"] in {"none", "self_only"}
    assert set(connections["primary"]) == {"calendar", "todo", "contact"}
    assert set(connections["search"]) == {"enabled", "provider", "key_connection_id"}
    for item in load("memory")["assertions"]:
        assert set(item) == ASSERTION_KEYS, item["id"]
        assert set(item["label"]) == {"trust", "sensitivity"}
        assert item["provenance"] in {"owner_said", "verified", "pending", "inferred"}
        assert item["state"] in {"active", "corrected", "retracted"}
    artifacts = load("artifacts")
    for artifact in artifacts["artifacts"]:
        assert {"id", "file_id", "version", "name", "content_type", "job_id", "commission_id",
                "artisan_id", "created_at", "versions"} <= set(artifact)
        stored = artifacts["files"][artifact["file_id"]]["versions"]
        assert {str(v["version"]) for v in artifact["versions"]} <= set(stored)
