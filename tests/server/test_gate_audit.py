"""过闸审计补齐：审批后执行的调用归到 resume 那一轮；人工拒绝的连接器调用补一条过闸记录。

远端 MCP 与 HTTP 连接器的拒绝分别在 ``test_remote_mcp.py``、``test_http_connector.py`` 里
（假服务的夹具在那两个模块里，测试模块之间不能互相 import）。
"""

from __future__ import annotations

import asyncio
import dataclasses
import json
import logging
from typing import Any

import pytest
import taifeng

from server.kernel.audit import AuditLog, digest_arguments
from server.kernel.connectors.connectors import ConnectorGate
from server.kernel.errors import ConflictError, InvalidRequestError
from server.kernel.gate.gate_audit import (
    ConnectorToolInfo,
    PendingRejections,
    RejectedCall,
    RejectionAudit,
)
from server.kernel.runtime.events import SubmissionIndex
from server.kernel.storage.controlplane import AuditQuery, AuditRecord, InMemoryControlPlane


async def gate_records(world: Any) -> list[Any]:
    """全部过闸记录。"""
    return list(
        await world.platform.store.query_audit("acme", AuditQuery(source="gate", limit=100))
    )


async def suspend(
    world: Any,
    step: Any,
    read_turn: Any,
    calls: list[tuple[str, str, dict[str, Any]]],
    *,
    publish: bool = True,
) -> tuple[Any, Any, list[dict[str, Any]]]:
    """发布样例业务包（``publish`` 为假时用已发布的）、开会话，让模型发起给定的调用并停在审批点。

    Returns:
        会话、挂起的那一轮、当前待办。
    """
    if publish:
        await world.publish()
    session = await world.platform.sessions.create(world.member, package="support-desk")
    world.models.script(step(calls=calls), step(text="好了"))
    turn = await world.platform.sessions.send_message(world.member, session.session_id, "改")
    events = await read_turn(turn)
    assert events[-1].msg.kind == "turn_suspended"
    return session, turn, await world.platform.sessions.pending(world.member, session.session_id)


@pytest.mark.sandbox
async def test_approved_call_is_attributed_to_the_resume_submission(
    world: Any, step: Any, read_turn: Any
) -> None:
    """审批后执行的连接器调用，过闸记录带触发重跑的那次 resume 的提交标识。"""
    await world.publish()
    session = await world.platform.sessions.create(world.member, package="support-desk")
    world.models.script(
        step(calls=[("c1", "mcp__crm__update_ticket", {"id": "T-1"})]), step(text="好了")
    )
    await read_turn(
        await world.platform.sessions.send_message(world.member, session.session_id, "改")
    )
    request_id = (await world.platform.sessions.pending(world.member, session.session_id))[0][
        "request_id"
    ]
    resumed = await world.platform.sessions.resume(
        world.member, session.session_id, {request_id: {"granted": True}}
    )
    await read_turn(resumed)
    gate = await world.platform.store.query_audit("acme", AuditQuery(source="gate", limit=100))
    assert [r.data["submission_id"] for r in gate if r.data["decision"] == "allowed"] == [
        resumed.submission_id
    ]
    assert [r.session_id for r in gate] == [session.session_id]


@pytest.mark.sandbox
async def test_rejected_call_leaves_a_gate_record(world: Any, step: Any, read_turn: Any) -> None:
    """人工拒绝的连接器调用补一条过闸记录：归到挂起的那一轮，参数只记摘要，工具没有被调用。

    摘要是闸门发起审批时按原始参数算好、放进待办的那一个：参数里有键名像凭据的字段时，审计
    里记下的参数已经脱敏，按它算会不一样。
    """
    arguments = {"id": "T-1", "note": "客户的机密备注", "api_token": "tok-raw"}
    session, suspended, pending = await suspend(
        world, step, read_turn, [("c1", "mcp__crm__update_ticket", arguments)]
    )
    resumed = await world.platform.sessions.resume(
        world.member, session.session_id, {pending[0]["request_id"]: {"granted": False}}
    )
    events = await read_turn(resumed)
    assert events[-1].msg.kind == "turn_completed"
    assert world.calls() == []

    [record] = await gate_records(world)
    assert (record.kind, record.session_id, record.actor) == (
        "connector_call", session.session_id, "engine",
    )  # fmt: skip
    data = record.data
    assert (data["decision"], data["detail"], data["is_error"]) == (
        "rejected", "rejected_by_user", False,
    )  # fmt: skip
    assert (data["connector"], data["transport"], data["tool"], data["effect"]) == (
        "crm", "stdio", "update_ticket", "write",
    )  # fmt: skip
    assert (data["call_id"], data["thread_id"]) == ("c1", pending[0]["detail"]["thread_id"])
    assert data["submission_id"] == suspended.submission_id
    assert data["submission_id"] != resumed.submission_id
    assert data["duration_ms"] == 0
    assert data["arguments_digest"] == digest_arguments(arguments)
    assert pending[0]["detail"]["arguments_digest"] == digest_arguments(arguments)
    assert pending[0]["detail"]["args"]["api_token"] == "[已脱敏]"
    assert "args" not in data and "arguments" not in data
    assert "机密备注" not in json.dumps(data, ensure_ascii=False)


@pytest.mark.sandbox
async def test_mixed_decisions_only_record_the_rejected_call(
    world: Any, step: Any, read_turn: Any
) -> None:
    """一次挂起两个请求、一个批准一个拒绝：只为被拒的补记录；批准的那个之后过闸、记 allowed。

    两条记录的字段集合一致（共用同一个构造函数）。
    """
    session, suspended, pending = await suspend(
        world, step, read_turn,
        [
            ("c1", "mcp__crm__update_ticket", {"id": "T-1"}),
            ("c2", "mcp__crm__update_ticket", {"id": "T-2"}),
        ],
    )  # fmt: skip
    by_call = {item["detail"]["call_id"]: item["request_id"] for item in pending}
    resumed = await world.platform.sessions.resume(
        world.member,
        session.session_id,
        {by_call["c1"]: {"granted": True}, by_call["c2"]: {"granted": False, "reason": "不改"}},
    )
    events = await read_turn(resumed)
    assert events[-1].msg.kind == "turn_completed"
    assert world.calls() == [{"name": "update_ticket", "arguments": {"id": "T-1"}}]

    gate = {record.data["call_id"]: record for record in await gate_records(world)}
    assert {call_id: r.data["decision"] for call_id, r in gate.items()} == {
        "c1": "allowed", "c2": "rejected",
    }  # fmt: skip
    assert gate["c1"].data["submission_id"] == resumed.submission_id
    assert gate["c2"].data["submission_id"] == suspended.submission_id
    assert gate["c2"].data["detail"] == "rejected_by_user"
    assert set(gate["c1"].data) == set(gate["c2"].data)


@pytest.mark.sandbox
async def test_rejecting_a_non_connector_request_leaves_no_gate_record(
    world: Any, step: Any, read_turn: Any
) -> None:
    """严格审批下脚本也要审批：拒绝的是沙盒脚本，不是连接器工具，不补过闸记录。"""
    await world.publish(approval="strict")
    session = await world.platform.sessions.create(world.member, package="support-desk")
    world.models.script(
        step(
            calls=[
                (
                    "c1",
                    "run_script",
                    {"skill_id": "triage", "script_name": "stamp", "args": {"label": "ok"}},
                )
            ]
        ),
        step(text="不盖章了"),
    )
    events = await read_turn(
        await world.platform.sessions.send_message(world.member, session.session_id, "盖章")
    )
    assert events[-1].msg.kind == "turn_suspended"
    [item] = await world.platform.sessions.pending(world.member, session.session_id)
    assert item["detail"]["scope"] != "tool_use"

    resumed = await world.platform.sessions.resume(
        world.member, session.session_id, {item["request_id"]: {"granted": False}}
    )
    assert (await read_turn(resumed))[-1].msg.kind == "turn_completed"
    assert await gate_records(world) == []


async def outcome(read_turn: Any, resuming: Any) -> Any:
    """一次送回的结局：读完的事件种类；平台按重复送回拒绝时是 ``"invalid_request"``。"""
    try:
        turn = await resuming
    except (InvalidRequestError, ConflictError):
        return "invalid_request"
    if getattr(turn, "replayed", False):
        return "replayed"
    return [event.msg.kind for event in await read_turn(turn, timeout=10)]


@pytest.mark.sandbox
async def test_repeated_rejection_is_recorded_once(world: Any, step: Any, read_turn: Any) -> None:
    """同一个拒绝送回两次：第二次审计已经显示核销过，平台按不合法拒绝，不再补第二条记录。"""
    session, _, pending = await suspend(
        world, step, read_turn, [("c1", "mcp__crm__update_ticket", {"id": "T-1"})]
    )
    resolutions = {pending[0]["request_id"]: {"granted": False}}
    await read_turn(
        await world.platform.sessions.resume(world.member, session.session_id, resolutions)
    )
    replay = await world.platform.sessions.resume(world.member, session.session_id, resolutions)
    assert replay.replayed
    assert [r.data["decision"] for r in await gate_records(world)] == ["rejected"]


@pytest.mark.sandbox
async def test_quick_or_concurrent_repeats_are_recorded_once(
    world: Any, step: Any, read_turn: Any
) -> None:
    """同一个拒绝紧跟着再送一次（第一次的结论还没进审计），或两次同时送：都只记一条。

    第二次要么被平台按重复送回拒绝（审计已经显示核销过），要么读到待办还在、登记了，再被内核
    拒绝；只有内核确认核销的那一次补记录。
    """
    session, _, pending = await suspend(
        world, step, read_turn, [("c1", "mcp__crm__update_ticket", {"id": "T-1"})]
    )
    sessions, sid = world.platform.sessions, session.session_id
    resolutions = {pending[0]["request_id"]: {"granted": False}}
    first = await sessions.resume(world.member, sid, resolutions)
    second = await outcome(read_turn, sessions.resume(world.member, sid, resolutions))
    assert (await read_turn(first, timeout=10))[-1].msg.kind == "turn_completed"
    assert second in ("invalid_request", "conflict", "replayed", ["suspension_resolve_rejected"])
    assert [r.data["call_id"] for r in await gate_records(world)] == ["c1"]

    session, _, pending = await suspend(
        world, step, read_turn, [("c2", "mcp__crm__update_ticket", {"id": "T-2"})], publish=False
    )
    resolutions = {pending[0]["request_id"]: {"granted": False}}
    both = await asyncio.gather(
        outcome(read_turn, sessions.resume(world.member, session.session_id, resolutions)),
        outcome(read_turn, sessions.resume(world.member, session.session_id, resolutions)),
    )
    assert sum(1 for kinds in both if isinstance(kinds, list) and "turn_completed" in kinds) == 1
    assert [r.data["call_id"] for r in await gate_records(world)] == ["c1", "c2"]


@pytest.mark.sandbox
async def test_concurrent_repeats_during_partial_resolution_are_recorded_once(
    world: Any, step: Any, read_turn: Any
) -> None:
    """两个待办、同时送两次「拒绝 c1」：两次都可能读到 c1 还没核销而提交，内核也两次都受理
    （部分核销期间已核销的再送也受理）；只按第一次新核销的补一条。"""
    session, suspended, pending = await suspend(
        world, step, read_turn,
        [
            ("c1", "mcp__crm__update_ticket", {"id": "T-1"}),
            ("c2", "mcp__crm__update_ticket", {"id": "T-2"}),
        ],
    )  # fmt: skip
    by_call = {item["detail"]["call_id"]: item["request_id"] for item in pending}
    resolutions = {by_call["c1"]: {"granted": False}}
    both = await asyncio.gather(
        outcome(read_turn, world.platform.sessions.resume(world.member, session.session_id, resolutions)),
        outcome(read_turn, world.platform.sessions.resume(world.member, session.session_id, resolutions)),
    )  # fmt: skip
    assert all(kinds in ("invalid_request", "conflict", "replayed", ["suspension_partially_resolved"]) for kinds in both), (
        both
    )
    [record] = await gate_records(world)
    assert (record.data["call_id"], record.data["submission_id"]) == (
        "c1", suspended.submission_id,
    )  # fmt: skip


@pytest.mark.sandbox
async def test_resume_the_kernel_refuses_leaves_no_gate_record(
    world: Any, step: Any, read_turn: Any
) -> None:
    """内核整次拒绝的送回（夹了不存在的待办、另一项答复形状不对）：什么都没核销，被拒的那条
    也不补记录；之后批准它，只有一条 allowed，没有 rejected。"""
    session, suspended, pending = await suspend(
        world, step, read_turn,
        [
            ("c1", "mcp__crm__update_ticket", {"id": "T-1"}),
            ("c2", "mcp__crm__update_ticket", {"id": "T-2"}),
        ],
    )  # fmt: skip
    by_call = {item["detail"]["call_id"]: item["request_id"] for item in pending}
    for resolutions in (
        {by_call["c1"]: {"granted": False}, "req_nope": {"granted": True}},
        {by_call["c1"]: {"granted": False}, by_call["c2"]: True},
    ):
        refused = await read_turn(
            await world.platform.sessions.resume(world.member, session.session_id, resolutions),
            timeout=10,
        )
        assert [event.msg.kind for event in refused] == ["suspension_resolve_rejected"]
    assert await gate_records(world) == []
    still = await world.platform.sessions.pending(world.member, session.session_id)
    assert len(still) == 2

    await read_turn(
        await world.platform.sessions.resume(
            world.member,
            session.session_id,
            {by_call["c1"]: {"granted": True}, by_call["c2"]: {"granted": False}},
        )
    )
    gate = await gate_records(world)
    assert sorted((r.data["call_id"], r.data["decision"]) for r in gate) == [
        ("c1", "allowed"), ("c2", "rejected"),
    ]  # fmt: skip


@pytest.mark.sandbox
async def test_partial_then_repeat_plus_new_rejection(
    world: Any, step: Any, read_turn: Any
) -> None:
    """先单独拒 c1（部分核销），再送 {c1 重复, c2 拒绝}：平台按重复送回拒绝整次送回，什么都
    不提交；再单独拒 c2，c2 补上，c1 只有第一次那一条。"""
    session, suspended, pending = await suspend(
        world, step, read_turn,
        [
            ("c1", "mcp__crm__update_ticket", {"id": "T-1"}),
            ("c2", "mcp__crm__update_ticket", {"id": "T-2"}),
        ],
    )  # fmt: skip
    by_call = {item["detail"]["call_id"]: item["request_id"] for item in pending}
    sessions, sid = world.platform.sessions, session.session_id
    partial = await read_turn(
        await sessions.resume(world.member, sid, {by_call["c1"]: {"granted": False}}), timeout=10
    )
    assert partial[-1].msg.kind == "suspension_partially_resolved"
    both = {by_call["c1"]: {"granted": False}, by_call["c2"]: {"granted": False}}
    with pytest.raises(ConflictError):
        await sessions.resume(world.member, sid, both)
    remaining = await sessions.pending(world.member, sid)
    assert [item["request_id"] for item in remaining] == [by_call["c2"]]
    done = await read_turn(
        await sessions.resume(world.member, sid, {by_call["c2"]: {"granted": False}}), timeout=10
    )
    assert done[-1].msg.kind == "turn_completed"
    gate = await gate_records(world)
    assert [(r.data["call_id"], r.data["submission_id"]) for r in gate] == [
        ("c1", suspended.submission_id), ("c2", suspended.submission_id),
    ]  # fmt: skip


@pytest.mark.sandbox
async def test_resending_a_settled_approval_is_refused(
    world: Any, step: Any, read_turn: Any
) -> None:
    """先批 c1（部分核销、c1 执行），再送 {c1 批准, c2 拒绝}：内核会受理并把 c1 再执行一次，
    平台在提交之前按审计拦下（400），工具只执行一次。"""
    session, _, pending = await suspend(
        world, step, read_turn,
        [
            ("c1", "mcp__crm__update_ticket", {"id": "T-1"}),
            ("c2", "mcp__crm__update_ticket", {"id": "T-2"}),
        ],
    )  # fmt: skip
    by_call = {item["detail"]["call_id"]: item["request_id"] for item in pending}
    sessions, sid = world.platform.sessions, session.session_id
    await read_turn(await sessions.resume(world.member, sid, {by_call["c1"]: {"granted": True}}))
    again = {by_call["c1"]: {"granted": True}, by_call["c2"]: {"granted": False}}
    with pytest.raises(ConflictError) as caught:
        await sessions.resume(world.member, sid, again)
    assert caught.value.code == "conflict"
    assert world.calls() == [{"name": "update_ticket", "arguments": {"id": "T-1"}}]
    assert [r.data["decision"] for r in await gate_records(world)] == ["allowed"]


@pytest.mark.sandbox
async def test_approve_one_then_reject_the_other(world: Any, step: Any, read_turn: Any) -> None:
    """先批 c1（部分核销、c1 执行），再单独拒 c2：c2 补上，归到挂起的那一轮。"""
    session, suspended, pending = await suspend(
        world, step, read_turn,
        [
            ("c1", "mcp__crm__update_ticket", {"id": "T-1"}),
            ("c2", "mcp__crm__update_ticket", {"id": "T-2"}),
        ],
    )  # fmt: skip
    by_call = {item["detail"]["call_id"]: item["request_id"] for item in pending}
    sessions, sid = world.platform.sessions, session.session_id
    first = await sessions.resume(world.member, sid, {by_call["c1"]: {"granted": True}})
    await read_turn(first, timeout=10)
    await read_turn(await sessions.resume(world.member, sid, {by_call["c2"]: {"granted": False}}))
    gate = {r.data["call_id"]: r.data for r in await gate_records(world)}
    assert (gate["c1"]["decision"], gate["c1"]["submission_id"]) == (
        "allowed", first.submission_id,
    )  # fmt: skip
    assert (gate["c2"]["decision"], gate["c2"]["submission_id"]) == (
        "rejected", suspended.submission_id,
    )  # fmt: skip
    assert world.calls() == [{"name": "update_ticket", "arguments": {"id": "T-1"}}]


@pytest.mark.sandbox
async def test_backfill_write_failure_does_not_fail_the_resume(
    world: Any, step: Any, read_turn: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """补记写库失败：送回照常续跑，控制面的 suspension_resolved_by 照写，指标计一次 write。"""
    session, _, pending = await suspend(
        world, step, read_turn, [("c1", "mcp__crm__update_ticket", {"id": "T-1"})]
    )
    original = world.platform.audit.gate

    async def failing(tenant_id: str, kind: str, data: Any, **kwargs: Any) -> None:
        """人工拒绝的补记写不进去，别的照常。"""
        if data.get("decision") == "rejected":
            raise RuntimeError("控制面写不进去")
        await original(tenant_id, kind, data, **kwargs)

    monkeypatch.setattr(world.platform.audit, "gate", failing)
    request_id = pending[0]["request_id"]
    resumed = await world.platform.sessions.resume(
        world.member, session.session_id, {request_id: {"granted": False}}
    )
    assert (await read_turn(resumed))[-1].msg.kind == "turn_completed"
    assert await gate_records(world) == []
    [resolved_by] = await world.platform.store.query_audit(
        "acme", AuditQuery(kind="suspension_resolved_by")
    )
    assert resolved_by.data["decisions"] == {request_id: False}
    metrics = world.platform.metrics.render().decode("utf-8")
    assert 'xuanpu_gate_backfill_failures_total{stage="write"} 1.0' in metrics


@pytest.mark.sandbox
async def test_incomplete_is_counted_only_after_the_resume_is_submitted(
    world: Any, step: Any, read_turn: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """待办缺调用信息、补不上：送回提交给内核失败时不计（什么都没提交）；提交成功之后才计一次
    incomplete。"""
    session, _, pending = await suspend(
        world, step, read_turn, [("c1", "mcp__crm__update_ticket", {"id": "T-1"})]
    )
    sessions = world.platform.sessions
    rejections = sessions._rejections  # noqa: SLF001
    original = rejections.prepare

    async def without_call_id(*args: Any, **kwargs: Any) -> PendingRejections:
        """照常取待办，再去掉其中的 call_id（审计里的待办记录不完整）。"""
        prepared = await original(*args, **kwargs)
        broken = tuple(
            {**item, "detail": {k: v for k, v in item["detail"].items() if k != "call_id"}}
            for item in prepared.requests
        )
        return dataclasses.replace(prepared, requests=broken)

    monkeypatch.setattr(rejections, "prepare", without_call_id)
    live = sessions._live[("acme", session.session_id)]  # noqa: SLF001

    async def refuse(op: Any) -> str:
        """内核不收这次提交。"""
        raise RuntimeError("内核不收")

    monkeypatch.setattr(live.engine, "submit", refuse)
    resolutions = {pending[0]["request_id"]: {"granted": False}}
    with pytest.raises(RuntimeError, match="内核不收"):
        await sessions.resume(world.member, session.session_id, resolutions)
    stage = 'xuanpu_gate_backfill_failures_total{stage="incomplete"}'
    assert f"{stage} 0.0" in world.platform.metrics.render().decode("utf-8")

    monkeypatch.delattr(live.engine, "submit")
    with pytest.raises(ConflictError, match="核实"):
        await sessions.resume(world.member, session.session_id, resolutions)
    assert f"{stage} 0.0" in world.platform.metrics.render().decode("utf-8")
    assert await gate_records(world) == []


# ---------------------------------------------------------------------------
# 补记本身：喂一条构造的挂起记录与一份连接器登记
# ---------------------------------------------------------------------------

REGISTRY = {
    "mcp__docs__update_doc": ConnectorToolInfo(
        connector="docs", transport="remote", tool="update_doc", effect="write"
    ),
    "mcp__crm__update_ticket": ConnectorToolInfo(
        connector="crm", transport="stdio", tool="update_ticket", effect="write"
    ),
}


def permission(request_id: str, target: str, *, scope: str = "tool_use", **detail: Any) -> Any:
    """一条审批待办，形状照内核 ``turn_suspended`` 事件里的 ``pending`` 项。"""
    args = {"id": request_id}
    fields = {
        "call_id": f"call-{request_id}",
        "thread_id": "thr_1",
        "args": args,
        "arguments_digest": digest_arguments(args),
    }
    return {
        "request_id": request_id,
        "reason": "permission",
        "related_call_id": f"call-{request_id}",
        "detail": {"scope": scope, "target": target, "reason": "审批", **fields, **detail},
    }


async def suspended_store(*pending: Any) -> InMemoryControlPlane:
    """审计里有一次挂起（挂起那一轮是 ``sub_suspended``）的控制面。"""
    store = InMemoryControlPlane()
    record = AuditRecord(
        tenant_id="acme",
        source="engine",
        kind="turn_suspended",
        at=1.0,
        actor="engine",
        session_id="ses_1",
        stream="st_1",
        seq=1,
        data={"submission_id": "sub_suspended", "record_id": "sr_1", "pending": list(pending)},
    )
    await store.append_audit([record])
    return store


async def test_only_connector_tools_are_picked_and_transport_comes_from_the_registry() -> None:
    """表单、非 tool_use 的审批、登记里没有的工具都跳过；连接器工具的传输按登记，不按前缀。"""
    store = await suspended_store(
        permission("r1", "mcp__docs__update_doc"),
        {"request_id": "r2", "reason": "form", "detail": {"target": "mcp__docs__update_doc"}},
        permission("r3", "mcp__docs__update_doc", scope="shell_exec"),
        permission("r4", "mcp__other__tool"),
        permission("r5", "mcp__crm__update_ticket"),
    )
    audit = AuditLog(store)
    stages: list[str] = []
    rejections = RejectionAudit(store=store, audit=audit, on_failure=stages.append)
    resolutions = {
        "r1": {"granted": False},
        "r2": {"answer": "表单答案"},
        "r3": {"granted": False},
        "r4": {"granted": False},
        "r5": {"granted": True},
    }
    pending = await rejections.prepare("acme", "ses_1", resolutions, user_id="usr_1")
    assert [item["request_id"] for item in pending.requests] == ["r1", "r2", "r3", "r4"]
    calls = rejections.calls(pending, REGISTRY.get)
    assert [(c.call_id, c.info.transport, c.submission_id) for c in calls] == [
        ("call-r1", "remote", "sub_suspended")
    ]
    assert await rejections.record(calls) == 1
    [record] = await store.query_audit("acme", AuditQuery(source="gate"))
    assert (record.session_id, record.data["transport"], record.data["decision"]) == (
        "ses_1", "remote", "rejected",
    )  # fmt: skip
    assert record.user_id == "usr_1"
    assert stages == []


async def test_failures_are_logged_and_counted_not_raised(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """待办缺调用信息、写不进过闸记录、等不到内核的结论：都记 error 日志并计数（经
    ``on_failure`` 报出是哪个环节），不往上抛；一条写失败不影响其余的。读不到待办则照常上抛：
    整次送回失败，什么都还没提交。"""
    caplog.set_level(logging.INFO)
    store = await suspended_store(
        permission("r1", "mcp__docs__update_doc"),
        permission("r2", "mcp__docs__update_doc", args=None, arguments_digest=None),
        permission("r3", "mcp__crm__update_ticket"),
    )
    written: list[str] = []

    class FlakyAudit:
        """第一条过闸记录写失败，之后的照常写。"""

        async def gate(self, tenant_id: str, kind: str, data: Any, **kwargs: Any) -> None:
            if not written:
                written.append("failed")
                raise RuntimeError("控制面写不进去")
            written.append(data["call_id"])

    stages: list[str] = []
    rejections = RejectionAudit(
        store=store,
        audit=FlakyAudit(),  # type: ignore[arg-type]
        on_failure=stages.append,
    )
    rejected = {"granted": False}
    pending = await rejections.prepare(
        "acme", "ses_1", {"r1": rejected, "r2": rejected, "r3": rejected}, user_id=None
    )
    # r2 缺参数补不上；内核确认之后 r1 写失败，r3 照常写进去
    watch = rejections.watch(pending, REGISTRY.get)
    assert watch is not None
    await watch.resolved(frozenset({"r1", "r2", "r3"}))
    assert written == ["failed", "call-r3"]
    assert stages == ["incomplete", "write"]
    # 另一次送回等不到结论：它要补的每一条计一次
    other = rejections.watch(pending, REGISTRY.get)
    assert other is not None
    other.abandoned()
    assert stages == ["incomplete", "write", "incomplete", "unconfirmed", "unconfirmed"]

    async def broken(*args: Any, **kwargs: Any) -> Any:
        raise RuntimeError("控制面读不出来")

    store.query_audit = broken  # type: ignore[method-assign]
    with pytest.raises(RuntimeError, match="读不出来"):
        await rejections.prepare("acme", "ses_1", {"r1": rejected}, user_id=None)
    assert len(stages) == 5
    errors = [r.getMessage() for r in caplog.records if r.levelno == logging.ERROR]
    assert len(errors) == 4


async def test_watch_only_records_what_the_kernel_settled_this_time() -> None:
    """内核确认核销的待办里没有的（之前已经核销过）不补；被内核整次拒绝的什么都不补。"""
    store = await suspended_store(
        permission("r1", "mcp__docs__update_doc"), permission("r2", "mcp__crm__update_ticket")
    )
    stages: list[str] = []
    rejections = RejectionAudit(store=store, audit=AuditLog(store), on_failure=stages.append)
    rejected = {"granted": False}
    pending = await rejections.prepare(
        "acme", "ses_1", {"r1": rejected, "r2": rejected}, user_id=None
    )
    refused = rejections.watch(pending, REGISTRY.get)
    assert refused is not None
    refused.refused("invalid_payload_shape")
    watch = rejections.watch(pending, REGISTRY.get)
    assert watch is not None
    await watch.resolved(frozenset({"r2"}))
    records = await store.query_audit("acme", AuditQuery(source="gate"))
    assert [r.data["call_id"] for r in records] == ["call-r2"]
    assert stages == []


def hanging_gate(audit: Any) -> tuple[ConnectorGate, asyncio.Event]:
    """一个直接放行、调用一发出就卡住不回的闸门；返回闸门与「调用已经发出」的信号。"""
    sent = asyncio.Event()

    async def invoke(args: dict[str, Any]) -> tuple[str, bool]:
        """调用发出后一直等，直到被取消。"""
        sent.set()
        await asyncio.Event().wait()
        raise AssertionError("不该走到这里")

    gate = ConnectorGate(
        invoke=invoke,
        info=REGISTRY["mcp__crm__update_ticket"],
        full_name="mcp__crm__update_ticket",
        tenant_id="acme",
        policy=taifeng.PermissionPolicy(default_mode="allow"),
        audit=audit,
        submissions=SubmissionIndex(),
        timeout_seconds=30,
    )
    return gate, sent


def tool_context() -> taifeng.ToolContext:
    """一次工具调用的上下文：归属 ``sub_1`` 那一轮。"""
    return taifeng.ToolContext(
        call_id="c1",
        cancel=taifeng.CancellationToken(),
        thread_id="thr_1",
        extras={"submission_id": "sub_1"},
    )


async def test_call_cut_off_by_cancellation_leaves_a_gate_record() -> None:
    """调用发出之后、结果回来之前整个任务被取消（关闭会话、停机）：写一条 ``detail=cancelled``
    的过闸记录，取消照常往上传；字段集合与别的过闸记录一致。"""
    store = InMemoryControlPlane()
    gate, sent = hanging_gate(AuditLog(store))
    task = asyncio.ensure_future(gate({"id": "T-1"}, tool_context()))
    await asyncio.wait_for(sent.wait(), 5)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    [record] = await store.query_audit("acme", AuditQuery(source="gate"))
    data = record.data
    assert (record.kind, data["decision"], data["is_error"], data["detail"]) == (
        "connector_call", "allowed", True, "cancelled",
    )  # fmt: skip
    assert (data["call_id"], data["submission_id"]) == ("c1", "sub_1")
    assert data["arguments_digest"] == digest_arguments({"id": "T-1"})
    backfilled = RejectedCall(
        tenant_id="acme",
        session_id="ses_1",
        request_id="r1",
        info=REGISTRY["mcp__crm__update_ticket"],
        call_id="c1",
        thread_id="thr_1",
        arguments_digest="sha256:0",
        submission_id=None,
        user_id=None,
    )
    assert set(data) == set(backfilled.gate_data())


async def test_cut_off_call_record_survives_a_second_cancel_and_write_failures(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """写过闸记录时又被取消一次：写入不被打断，取消照常往上传。写不进去：只记 error 日志，
    往上传的仍是取消，不是写入的错误。"""
    store = InMemoryControlPlane()
    release = asyncio.Event()
    audit = AuditLog(store)
    original = audit.gate

    async def slow(tenant_id: str, kind: str, data: Any, **kwargs: Any) -> None:
        """等放行之后才照常写。"""
        await release.wait()
        await original(tenant_id, kind, data, **kwargs)

    audit.gate = slow  # type: ignore[method-assign]
    gate, sent = hanging_gate(audit)
    task = asyncio.ensure_future(gate({"id": "T-1"}, tool_context()))
    await asyncio.wait_for(sent.wait(), 5)
    task.cancel()
    await asyncio.sleep(0.01)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    release.set()
    for _ in range(100):
        if await store.query_audit("acme", AuditQuery(source="gate")):
            break
        await asyncio.sleep(0.01)
    [record] = await store.query_audit("acme", AuditQuery(source="gate"))
    assert record.data["detail"] == "cancelled"

    async def broken(*args: Any, **kwargs: Any) -> None:
        raise RuntimeError("控制面写不进去")

    audit.gate = broken  # type: ignore[method-assign]
    gate, sent = hanging_gate(audit)
    task = asyncio.ensure_future(gate({"id": "T-2"}, tool_context()))
    await asyncio.wait_for(sent.wait(), 5)
    caplog.set_level(logging.ERROR)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert any("被取消" in r.getMessage() for r in caplog.records if r.levelno == logging.ERROR)


async def test_pending_from_before_the_upgrade_falls_back_to_the_audited_args(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """升级前就已挂起的待办没有参数摘要：按待办里记下的参数算，并记 warning。"""
    caplog.set_level(logging.WARNING)
    store = await suspended_store(permission("r1", "mcp__docs__update_doc", arguments_digest=None))
    stages: list[str] = []
    rejections = RejectionAudit(store=store, audit=AuditLog(store), on_failure=stages.append)
    pending = await rejections.prepare("acme", "ses_1", {"r1": {"granted": False}}, user_id=None)
    [call] = rejections.calls(pending, REGISTRY.get)
    assert call.arguments_digest == digest_arguments({"id": "r1"})
    assert any("没有参数摘要" in r.getMessage() for r in caplog.records)
    assert stages == []
