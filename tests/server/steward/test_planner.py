"""规划这一侧：命令目录、管家派命令的标签与来源、坏参数与没有的工具、轮次上限。"""

from __future__ import annotations

import json
from dataclasses import replace
from datetime import UTC, datetime
from decimal import Decimal
from typing import TYPE_CHECKING, Any

import pytest

from server.contexts.memory.api import Assertion, SubjectRef
from server.contexts.steward.application.acting import (
    BUTLER,
    ButlerActions,
    ToolCatalog,
    tool_name,
)
from server.contexts.steward.application.external import ExternalLedger, ParsedExternal
from server.contexts.steward.application.planner import (
    REPLY,
    SEARCH_CONVERSATION,
    UNDERSTAND,
    WEB_SEARCH,
    PlannerLoop,
    ToolCall,
    build_messages,
    memory_from_assertions,
    parse_tool_calls,
    planning_context,
    recent_from_messages,
    tool_spec,
)
from server.contexts.steward.domain.messages import Message
from server.kernel.connectors.sources import Observation
from server.kernel.errors import InvalidRequestError, PermissionDeniedError
from server.kernel.gate.ports import EffectClass, Gate, Origin
from server.kernel.models.ports import ModelNotConfigured, ModelResponse, Usage, UsagePurpose
from server.kernel.scope import EXTERNAL_LABEL, OWNER_LABEL, Label
from tests.fakes.scope import scope_for
from tests.server.steward.harness import (
    CreateTodo,
    make_world,
    model_reply,
    register_agenda_commands,
    tool_call,
)

if TYPE_CHECKING:
    from collections.abc import Mapping

    from server.kernel.commands import CommandSpec
    from server.kernel.gate.ports import GateRequest
    from tests.fakes.gate import TableGate
    from tests.server.steward.harness import World

A = scope_for("own_a")


def specs_of(world: World) -> Mapping[str, CommandSpec]:
    """测试里直接读总线的登记表（组合根会按上下文的命令清单给）。"""
    return world.bus._commands


def last_request(world: World) -> GateRequest:
    """闸门最近一次判定的请求。"""
    gate: TableGate = world.ports[Gate]  # type: ignore[assignment]
    return list(gate.decisions.values())[-1].request


def raw_response(*tool_calls: dict[str, Any], text: str = "") -> ModelResponse:
    """直接给出 tool_calls 原样的回答（用来造坏参数）。"""
    return ModelResponse(text=text, tool_calls=list(tool_calls), citations=[],
                         usage=Usage(1, 1, Decimal("0")))


def test_tools_from_registered_commands() -> None:
    """只列已登记且在允许清单里的命令；名字把点换成双下划线，模式就是入参模型的 JSON 模式。"""
    w = make_world()
    register_agenda_commands(w)
    catalog = ToolCatalog(lambda: specs_of(w), allow=["agenda.create_todo", "agenda.not_there"])
    tools = catalog.model_tools()
    assert [t["name"] for t in tools] == ["agenda__create_todo"]
    assert tools[0]["description"] == "新建待办"
    assert tools[0]["input_schema"] == CreateTodo.model_json_schema()
    assert tool_name("agenda.create_todo") == "agenda__create_todo"
    assert catalog.command_of("agenda__create_todo") == "agenda.create_todo"
    assert catalog.command_of("agenda__update_todo") is None  # 登记了但不在允许清单
    assert catalog.command_of("agenda__not_there") is None
    assert catalog.effect_of("agenda.update_todo") is EffectClass.OWNER_DOMAIN


async def test_butler_dispatch_labels_and_origin() -> None:
    """没用外来值：主人原话引起 → OWNER_SAID；用了外来值 → EXTERNAL_DERIVED 且标签带 external。"""
    w = make_world()
    register_agenda_commands(w)
    catalog = ToolCatalog(lambda: specs_of(w), allow=["agenda.create_todo"])
    actions = ButlerActions(lambda: w.bus, catalog)

    plain = await actions.run(A, "agenda.create_todo", {"title": "买牛奶"},
                              labels=(OWNER_LABEL,), owner_words=True)
    assert plain.ok
    req = last_request(w)
    assert req.origin is Origin.OWNER_SAID
    assert req.input_labels == (OWNER_LABEL,)
    assert req.scope.actor == BUTLER
    assert req.scope.owner_id == A.owner_id

    drafted = await actions.run(A, "agenda.create_todo", {"title": "晨报里的待办"},
                                labels=(OWNER_LABEL,), owner_words=False)
    assert drafted.ok
    assert last_request(w).origin is Origin.BUTLER_DRAFTED

    ledger = ExternalLedger()
    handle = ledger.add(_obs("邮件里说要交周报"))
    refs = ledger.put_values(handle, ParsedExternal.model_validate(
        {"todos": [{"title": "交周报"}]}))
    payload, ext_labels = ledger.resolve({"title": {"$ext": refs[0]}})
    tainted = await actions.run(A, "agenda.create_todo", payload,
                                labels=(OWNER_LABEL, *ext_labels), owner_words=True)
    assert tainted.ok
    req = last_request(w)
    assert req.origin is Origin.EXTERNAL_DERIVED
    assert any(label.trust == "external" for label in req.input_labels)


async def test_butler_dispatch_drafted_for_outward_effects() -> None:
    """对外、钱、审批、承诺：哪怕是主人原话引起，来源也是 BUTLER_DRAFTED。"""
    w = make_world()
    register_agenda_commands(w)
    catalog = ToolCatalog(lambda: specs_of(w), allow=[])
    actions = ButlerActions(lambda: w.bus, catalog)
    original = specs_of(w)["agenda.create_todo"]
    w.bus._commands["agenda.create_todo"] = replace(original, effect=EffectClass.COMMITMENT,
                                                     change="none")
    result = await actions.run(A, "agenda.create_todo", {"title": "答应他"},
                               labels=(OWNER_LABEL,), owner_words=True)
    assert not result.ok  # R6 拒
    assert last_request(w).origin is Origin.BUTLER_DRAFTED
    with pytest.raises(ValueError, match="labels"):
        await actions.run(A, "agenda.create_todo", {"title": "x"}, labels=(),
                          owner_words=True)


def _obs(summary: str) -> Observation:
    """一样外来的东西。"""
    return Observation(source="fake.mail", external_id="m1", kind="mail", summary=summary,
                       ref="mail://m1", fetched_at=datetime(2026, 12, 1, tzinfo=UTC),
                       label=EXTERNAL_LABEL)


def test_parse_tool_calls_shapes() -> None:
    """JSON 串、已解析的对象、坏 JSON、非对象各自的结果。"""
    calls = parse_tool_calls(raw_response(
        {"call_id": "a", "name": "x", "arguments": '{"k": 1}'},
        {"call_id": "b", "name": "y", "arguments": {"k": 2}},
        {"call_id": "c", "name": "z", "arguments": "{oops"},
        {"call_id": "d", "name": "w", "arguments": "[1, 2]"},
        {"call_id": "e", "name": "v", "arguments": ""},
    ))
    assert calls[0] == ToolCall("a", "x", {"k": 1}, None)
    assert calls[1] == ToolCall("b", "y", {"k": 2}, None)
    assert calls[2].arguments is None and calls[2].error and "JSON" in calls[2].error
    assert calls[3].arguments is None and calls[3].error and "对象" in calls[3].error
    assert calls[4] == ToolCall("e", "v", {}, None)


def _reply_tools(round_index: int) -> list[dict[str, Any]]:
    """第 0 轮只给领会，之后给检索与回复。"""
    if round_index == 0:
        return [tool_spec(UNDERSTAND, needs_outside=False)]
    return [tool_spec(SEARCH_CONVERSATION, needs_outside=False),
            tool_spec(REPLY, needs_outside=False)]


async def test_bad_tool_arguments_and_unknown_tool() -> None:
    """坏 JSON 与不存在的工具各得一条说明错误的工具结果，循环继续，以 REPLY 收口。"""
    w = make_world()
    w.model.script = [
        model_reply(tool_call(UNDERSTAND, literal="你好", goal="打招呼", confidence=0.9,
                              is_commission=False)),
        raw_response({"call_id": "bad", "name": SEARCH_CONVERSATION, "arguments": "{oops"},
                     {"call_id": "ghost", "name": "delete_everything", "arguments": "{}"}),
        model_reply(tool_call(REPLY, text="你好。", claims=[], asks_owner=False)),
    ]
    executed: list[ToolCall] = []

    async def execute(call: ToolCall) -> str:
        """不该走到这里：坏参数与没有的工具都由循环自己回。"""
        executed.append(call)
        return "ok"

    loop = PlannerLoop(lambda: w.model, tier="balanced", max_rounds=5)
    result = await loop.run(A, messages=[{"role": "user", "content": "你好"}],
                            tools_for=_reply_tools, execute=execute,
                            purpose=UsagePurpose.OWNER_TASK, commission_id=lambda: None,
                            input_labels=(OWNER_LABEL,))
    assert executed == []
    assert result.intent is not None and result.intent.goal == "打招呼"
    assert result.reply is not None and result.reply.text == "你好。"
    assert not result.exhausted and result.rounds == 3
    third = w.model.calls[2].request.messages
    tool_msgs = {m["tool_call_id"]: m["content"] for m in third if m["role"] == "tool"}
    assert "JSON" in tool_msgs["bad"]
    assert "delete_everything" in tool_msgs["ghost"]
    assistant = [m for m in third if m["role"] == "assistant"]
    assert assistant[-1]["tool_calls"][0]["call_id"] == "bad"


async def test_invalid_understand_and_reply_are_reported_back() -> None:
    """领会或回复的参数不合模式：回一条错误，循环继续。"""
    w = make_world()
    w.model.script = [
        model_reply(tool_call(UNDERSTAND, literal="x")),  # 缺 goal 等必填
        model_reply(tool_call(UNDERSTAND, literal="x", goal="y", confidence=0.5,
                              is_commission=False)),
        model_reply(tool_call(REPLY, text=3)),
        model_reply(text="好的。"),
    ]

    async def execute(call: ToolCall) -> str:
        """这里不会被调。"""
        raise AssertionError(call)

    seen: list[str] = []

    async def on_intent(intent: Any) -> str:
        """领会成功后的钩子：交回给模型看的结果。"""
        seen.append(intent.goal)
        return "已归位"

    loop = PlannerLoop(lambda: w.model, tier="balanced", max_rounds=5)
    result = await loop.run(A, messages=[{"role": "user", "content": "x"}],
                            tools_for=lambda i: [tool_spec(UNDERSTAND, needs_outside=False),
                                                 tool_spec(REPLY, needs_outside=False)],
                            execute=execute, purpose=UsagePurpose.OWNER_TASK,
                            commission_id=lambda: None,
                            input_labels=(OWNER_LABEL,), on_intent=on_intent)
    assert seen == ["y"]
    assert result.reply is not None and result.reply.text == "好的。"
    assert result.rounds == 4
    second = [m for m in w.model.calls[1].request.messages if m["role"] == "tool"]
    assert "领会" in second[-1]["content"]
    third = [m for m in w.model.calls[2].request.messages if m["role"] == "tool"]
    assert third[-1]["content"] == "已归位"


async def test_round_limit_finishes_turn() -> None:
    """模型每轮都调检索、从不收口：到 max_rounds 收口为 exhausted。"""
    w = make_world()
    w.model.script = [model_reply(tool_call(SEARCH_CONVERSATION, q="预算"))
                      for _ in range(3)]
    count = 0

    async def execute(call: ToolCall) -> str:
        """假检索。"""
        nonlocal count
        count += 1
        return "没找到"

    loop = PlannerLoop(lambda: w.model, tier="balanced", max_rounds=3)
    result = await loop.run(A, messages=[{"role": "user", "content": "找预算"}],
                            tools_for=_reply_tools, execute=execute,
                            purpose=UsagePurpose.OWNER_TASK,
                            commission_id=lambda: "com_1",
                            input_labels=(OWNER_LABEL,))
    ids = [c.commission_id for c in w.model.calls]
    assert result.exhausted and result.reply is None and result.rounds == 3
    assert len(w.model.calls) == 3
    assert ids == ["com_1"] * 3
    # 第 0 轮只给领会：调检索算「这一轮没有的工具」，不执行
    assert count == 2


def _msg(i: int, role: str, text: str, label: Any) -> Message:
    """一条对话消息。"""
    return Message(f"m{i}", role, text, datetime(2026, 12, 1, tzinfo=UTC), (), (), (),  # type: ignore[arg-type]
                   label, i)


def _assertion(aid: str, provenance: str, label: Any, state: str = "active") -> Assertion:
    """一条断言。"""
    return Assertion(SubjectRef("self", "主人"), "住在", "杭州", provenance,  # type: ignore[arg-type]
                     "conversation", None, label, aid, datetime(2026, 12, 1, tzinfo=UTC),
                     state, "rev")  # type: ignore[arg-type]


def test_planning_context_keeps_only_trusted() -> None:
    """进规划的对话只收 owner/verified 标签；记忆只收生效的 owner_said/verified。"""
    verified = Label(OWNER_LABEL.compartment, "verified")
    recent = recent_from_messages([_msg(1, "owner", "早", OWNER_LABEL),
                                   _msg(2, "butler", "邮件说……", EXTERNAL_LABEL),
                                   _msg(3, "butler", "查实了", verified)])
    assert recent == [("owner", "早"), ("butler", "查实了")]
    memory = memory_from_assertions([
        _assertion("a1", "owner_said", OWNER_LABEL),
        _assertion("a2", "pending", OWNER_LABEL),
        _assertion("a3", "verified", verified),
        _assertion("a4", "owner_said", EXTERNAL_LABEL),
        _assertion("a5", "owner_said", OWNER_LABEL, state="retracted"),
    ])
    assert [aid for aid, _ in memory] == ["a1", "a3"]
    assert "杭州" in memory[0][1]


def test_web_search_only_when_needed() -> None:
    """不需要到外面时要 web_search 是程序员的错。"""
    with pytest.raises(ValueError, match="web_search"):
        tool_spec(WEB_SEARCH, needs_outside=False)
    assert tool_spec(WEB_SEARCH, needs_outside=True)["name"] == WEB_SEARCH


async def test_reply_with_actions_waits_for_results() -> None:
    """reply 与动手的工具挤在一次里：先执行动手的，reply 退回；执行出的 InvalidRequestError 化成结果。"""
    w = make_world()
    w.model.script = [
        model_reply(tool_call(UNDERSTAND, literal="x", goal="y", confidence=0.5,
                              is_commission=False),
                    tool_call(SEARCH_CONVERSATION, q="预算"),
                    tool_call(REPLY, text="找到了。")),
        model_reply(tool_call(UNDERSTAND, literal="x", goal="另一个", confidence=0.5,
                              is_commission=False),
                    tool_call(REPLY, text="没找到。")),
    ]

    async def execute(call: ToolCall) -> str:
        """检索出错。"""
        raise InvalidRequestError("没有外来值 ext:9.answer")

    loop = PlannerLoop(lambda: w.model, tier="balanced", max_rounds=5)
    result = await loop.run(A, messages=[{"role": "user", "content": "x"}],
                            tools_for=lambda i: [tool_spec(UNDERSTAND, needs_outside=False),
                                                 tool_spec(SEARCH_CONVERSATION,
                                                           needs_outside=False),
                                                 tool_spec(REPLY, needs_outside=False)],
                            execute=execute, purpose=UsagePurpose.OWNER_TASK,
                            commission_id=lambda: None,
                            input_labels=(OWNER_LABEL,))
    assert result.reply is not None and result.reply.text == "没找到。"
    assert result.intent is not None and result.intent.goal == "y"  # 只认第一次领会
    tool_msgs = [m["content"] for m in w.model.calls[1].request.messages if m["role"] == "tool"]
    assert "ext:9.answer" in tool_msgs[1]
    assert "单独调用" in tool_msgs[2]


async def test_empty_answer_leaves_reply_to_caller() -> None:
    """模型既不调工具也不说话：reply 为 None，不算轮次用完。"""
    w = make_world()
    w.model.script = [model_reply(text="  ")]

    async def execute(call: ToolCall) -> str:
        """不会被调。"""
        raise AssertionError(call)

    loop = PlannerLoop(lambda: w.model, tier="balanced", max_rounds=2)
    result = await loop.run(A, messages=[{"role": "user", "content": "x"}],
                            tools_for=_reply_tools, execute=execute,
                            purpose=UsagePurpose.OWNER_TASK, commission_id=lambda: None,
                            input_labels=(OWNER_LABEL,))
    assert result.reply is None and not result.exhausted and result.rounds == 1


async def test_secret_kept_out_and_labels_carried() -> None:
    """secret 的对话与记忆不进规划；规划每次调用的 input_labels 就是上下文里数据的标签。"""
    verified = Label(OWNER_LABEL.compartment, "verified")
    secret = Label(OWNER_LABEL.compartment, "owner", "secret")
    ctx = planning_context(
        "我的密码记了吗",
        messages=[_msg(1, "owner", "银行密码是 SECRET-9", secret),
                  _msg(2, "butler", "查实了", verified)],
        assertions=[_assertion("a1", "owner_said", OWNER_LABEL),
                    _assertion("a2", "owner_said", secret)],
        handles=[], today="2026-12-01")
    assert ctx.labels == (OWNER_LABEL, verified)
    assert ctx.recent == [("butler", "查实了")]
    assert [aid for aid, _ in ctx.trusted_memory] == ["a1"]
    assert recent_from_messages([_msg(1, "owner", "x", secret)]) == []
    assert memory_from_assertions([_assertion("a2", "owner_said", secret)]) == []

    w = make_world()
    w.model.script = [model_reply(tool_call(SEARCH_CONVERSATION, q="密码")),
                      model_reply(text="记着。")]

    async def execute(call: ToolCall) -> str:
        """假检索。"""
        return "没找到"

    loop = PlannerLoop(lambda: w.model, tier="balanced", max_rounds=3)
    messages = build_messages(ctx, system_prompt="魂")
    await loop.run(A, messages=messages,
                   tools_for=lambda i: [tool_spec(SEARCH_CONVERSATION, needs_outside=False)],
                   execute=execute, purpose=UsagePurpose.OWNER_TASK,
                   commission_id=lambda: None, input_labels=ctx.labels)
    assert [c.request.input_labels for c in w.model.calls] == [ctx.labels] * 2
    assert "SECRET-9" not in json.dumps(list(w.model.calls[0].request.messages),
                                        ensure_ascii=False)


async def test_refused_tool_and_hook_become_tool_results() -> None:
    """execute 与 on_intent 抛平台错误：化成工具结果，循环继续；没配模型照常往外抛。"""
    w = make_world()
    w.model.script = [
        model_reply(tool_call(UNDERSTAND, literal="x", goal="y", confidence=0.5,
                              is_commission=False),
                    tool_call(SEARCH_CONVERSATION, q="预算")),
        model_reply(tool_call(REPLY, text="办不了。")),
    ]

    async def execute(call: ToolCall) -> str:
        """被拒。"""
        raise PermissionDeniedError("不许")

    async def on_intent(intent: Any) -> str:
        """归位被拒。"""
        raise PermissionDeniedError("归位不许")

    loop = PlannerLoop(lambda: w.model, tier="balanced", max_rounds=3)
    tools = [tool_spec(UNDERSTAND, needs_outside=False),
             tool_spec(SEARCH_CONVERSATION, needs_outside=False),
             tool_spec(REPLY, needs_outside=False)]
    result = await loop.run(A, messages=[{"role": "user", "content": "x"}],
                            tools_for=lambda i: tools, execute=execute,
                            purpose=UsagePurpose.OWNER_TASK, commission_id=lambda: None,
                            input_labels=(OWNER_LABEL,), on_intent=on_intent)
    assert result.reply is not None and result.reply.text == "办不了。"
    assert result.intent is not None
    tool_msgs = [m["content"] for m in w.model.calls[1].request.messages if m["role"] == "tool"]
    assert "归位不许" in tool_msgs[0] and "不许" in tool_msgs[1]

    w.model.script = [model_reply(tool_call(SEARCH_CONVERSATION, q="预算"))]

    async def unconfigured(call: ToolCall) -> str:
        """解析器那次调用发现没配模型。"""
        raise ModelNotConfigured("还没配模型密钥")

    with pytest.raises(ModelNotConfigured):
        await loop.run(A, messages=[{"role": "user", "content": "x"}],
                       tools_for=lambda i: tools, execute=unconfigured,
                       purpose=UsagePurpose.OWNER_TASK, commission_id=lambda: None,
                       input_labels=(OWNER_LABEL,))
