"""没有主人消息的一轮 ``TurnRunner.run_scheduled``（契约稿第 6.1 节规则 1–7；W3-0b 计划 Task 14）。

第二版总线 + ``TableGate`` 第二版表，``SenderExtension`` 经 ``TurnHandle.run`` 派对外示例命令
``demo.send``：来源只能是管家拟的、不带证据，停在门前，回复以管家消息写进对话。
"""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from server.contexts.steward.application import turn as turn_module
from server.contexts.steward.application.acting import ButlerActions
from server.contexts.steward.application.planner import UNDERSTAND
from server.contexts.steward.domain.messages import DecisionCard
from server.kernel.gate.ports import Origin
from server.kernel.models.ports import ModelNotConfigured, UsagePurpose
from server.kernel.scope import EXTERNAL_LABEL, OWNER_LABEL
from tests.contracts.steward_extension_suite import (
    BRIEF,
    DEMO_SEND,
    SOURCE,
    SYSTEM,
    scheduled_rig,
)
from tests.fakes.steward_extension import ProbeExtension
from tests.server.steward.harness import model_reply, tool_call
from tests.server.steward.turn_rig import answer

if TYPE_CHECKING:
    from typing import Any

    from server.kernel.models.ports import ModelResponse


def _script() -> list[ModelResponse]:
    """派一条对外消息、再回复。"""
    return [model_reply(tool_call("sender_send", to="合伙人", text="上周小结")),
            answer("拟好了，等你看。")]


async def test_scheduled_turn_never_owner_said() -> None:
    """OC 命令的来源是管家拟的、没有证据；不写主人消息；回复以管家消息进对话、带等我卡。"""
    s = scheduled_rig(ProbeExtension())
    cid = await s.open_commission()
    before = await s.messages()
    s.r.w.model.script = _script()
    await s.run(cid)
    sent = [q for q in s.gate.requests if q.action == DEMO_SEND]
    assert len(sent) == 1
    assert sent[0].origin == Origin.BUTLER_DRAFTED and sent[0].evidence_ref is None
    assert sent[0].scope.actor.kind == "butler"
    after = await s.messages()
    assert [m for m in after if m.role == "owner"] == [m for m in before if m.role == "owner"]
    new = [m for m in after if m not in before]
    assert len(new) == 1 and new[0].role == "butler"
    assert new[0].text.startswith(f"到点办的事：{BRIEF}\n\n拟好了，等你看。")
    assert new[0].commission_ids == (cid,) and new[0].reply_to is None
    assert [type(c) for c in new[0].cards] == [DecisionCard]
    call = s.r.w.model.calls[0]
    assert call.purpose == UsagePurpose.OWNER_TASK and call.commission_id == cid
    assert call.request.messages[-1]["content"].startswith(f"到点的事（{SOURCE}）：{BRIEF}")
    assert "主人这句话" not in call.request.messages[-1]["content"]


async def test_scheduled_turn_same_source_noop() -> None:
    """同一 ``source`` 办完再调：不调模型、对话不多消息。"""
    s = scheduled_rig()
    cid = await s.open_commission()
    s.r.w.model.script = _script()
    await s.run(cid)
    calls, count = len(s.r.w.model.calls), len(await s.messages())
    await s.run(cid)
    assert len(s.r.w.model.calls) == calls and len(await s.messages()) == count


async def test_scheduled_resume_after_crash(monkeypatch: pytest.MonkeyPatch) -> None:
    """写回复前退出，再调：派命令的幂等键相同、只判一次，最后恰好一条管家消息。"""
    s = scheduled_rig()
    cid = await s.open_commission()
    real = turn_module.post_butler_message

    async def boom(*args: Any, **kwargs: Any) -> Any:
        """模拟写回复前进程退出。"""
        raise RuntimeError("退出")

    monkeypatch.setattr(turn_module, "post_butler_message", boom)
    s.r.w.model.script = _script()
    with pytest.raises(RuntimeError):
        await s.run(cid)
    monkeypatch.setattr(turn_module, "post_butler_message", real)
    s.r.w.model.script = _script()
    await s.run(cid)
    keys = [r.idempotency_key for r in s.gate.requests
            if r.action == DEMO_SEND]
    assert len(keys) == 1 and keys[0] is not None and keys[0].startswith(f"{SOURCE}:")
    assert s.sender.results[0].decision_id == s.sender.results[1].decision_id
    butler = [m for m in await s.messages() if m.role == "butler"]
    assert len(butler) == 1


async def test_scheduled_crash_after_post_does_not_post_twice(
        monkeypatch: pytest.MonkeyPatch) -> None:
    """回复已写进对话、记「办完」前退出，再调：不重复写那条管家消息。"""
    s = scheduled_rig()
    cid = await s.open_commission()
    s.r.w.model.script = _script()
    real_put = turn_module.TurnProgress.put

    async def put(self: Any, kind: str, ref: str, key: str = "") -> None:
        """记「办完」时退出。"""
        if kind == "scheduled":
            raise RuntimeError("退出")
        await real_put(self, kind, ref, key)

    monkeypatch.setattr(turn_module.TurnProgress, "put", put)
    with pytest.raises(RuntimeError):
        await s.run(cid)
    monkeypatch.setattr(turn_module.TurnProgress, "put", real_put)
    s.r.w.model.script = _script()
    await s.run(cid)
    assert len([m for m in await s.messages() if m.role == "butler"]) == 1


@pytest.mark.parametrize("labels", [(EXTERNAL_LABEL,), (), (OWNER_LABEL, EXTERNAL_LABEL)])
async def test_scheduled_labels_must_be_trusted(labels: tuple[Any, ...]) -> None:
    """标签为空或有外来的：``ValueError``，不调模型。"""
    s = scheduled_rig()
    with pytest.raises(ValueError):
        await s.r.runner.run_scheduled(SYSTEM, commission_id="cm_1", brief=BRIEF,
                                       source=SOURCE, labels=labels)
    assert s.r.w.model.calls == []


@pytest.mark.parametrize("brief", ["", "字" * 201], ids=["empty", "too_long"])
async def test_scheduled_brief_length(brief: str) -> None:
    """交代为空或超 200 字：``ValueError``。"""
    s = scheduled_rig()
    with pytest.raises(ValueError):
        await s.r.runner.run_scheduled(SYSTEM, commission_id="cm_1", brief=brief,
                                       source=SOURCE, labels=(OWNER_LABEL,))


async def test_scheduled_no_understand() -> None:
    """第 0 轮就没有 understand、有扩展工具。"""
    s = scheduled_rig(ProbeExtension())
    cid = await s.open_commission()
    s.r.w.model.script = [answer("好。")]
    await s.run(cid)
    names = [t["name"] for t in s.r.w.model.calls[0].request.tools]
    assert UNDERSTAND not in names
    assert "probe_echo" in names and "sender_send" in names


async def test_scheduled_model_not_configured_raises() -> None:
    """模型没配：往外抛，对话不多消息，不记「办完」。"""
    s = scheduled_rig()
    cid = await s.open_commission()
    count = len(await s.messages())
    s.r.w.model.script = [ModelNotConfigured("没配")]
    with pytest.raises(ModelNotConfigured):
        await s.run(cid)
    assert len(await s.messages()) == count
    s.r.w.model.script = [answer("好。")]
    await s.run(cid)
    assert len(await s.messages()) == count + 1


async def test_scheduled_catalog_command_has_no_owner_text(
        monkeypatch: pytest.MonkeyPatch) -> None:
    """到点的一轮经命令目录派命令：主人原话是 ``None``（与 ``TurnHandle.run`` 一致），不是空串。"""
    s = scheduled_rig()
    cid = await s.open_commission()
    seen: list[str | None] = []
    real_run = ButlerActions.run

    async def spy(self: ButlerActions, scope: Any, command: str, payload: Any,
                  **kwargs: Any) -> Any:
        """记下主人原话再转给真的。"""
        seen.append(kwargs["owner_text"])
        return await real_run(self, scope, command, payload, **kwargs)

    monkeypatch.setattr(ButlerActions, "run", spy)
    s.r.w.model.script = [model_reply(tool_call("agenda__create_todo", title="交周报")),
                          answer("记下了。")]
    await s.run(cid)
    assert seen == [None]
