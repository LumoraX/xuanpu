"""验证 system_retry 自动重试、真实审批详情与直接决定接口、以及执行 DAG 参数摘要。"""

from __future__ import annotations

import asyncio
from typing import Any

import pytest

from server.contexts.steward.butler.approval_summary import (
    describe_pending_requests,
    format_approval_question,
    is_system_retry_only,
)
from server.kernel.telemetry.tracing.models import TraceOwner
from server.kernel.telemetry.tracing.tool_summary import summarize_tool_call

from .conftest import enable

ALICE = TraceOwner(tenant_id="acme", user_id="usr_alice")
WAKE = "artisan_round_finished"


def test_tool_summary_maps_readable_names_and_redacts_secrets() -> None:
    """DAG 摘要应将内部工具名转为中文并提取脱敏参数，不泄露密钥字段。"""
    web = summarize_tool_call("api__web__searchWeb", '{"body": {"query": "赵玲 金融 何冠良", "api_key": "sk-secret"}}')
    assert web["label"] == "联网搜索"
    assert "赵玲 金融 何冠良" in web["params"]
    assert "sk-secret" not in web["params"]

    fetch = summarize_tool_call("api__web__fetchWebpage", '{"body": {"url": "https://baike.baidu.com/item/example"}}')
    assert fetch["label"] == "抓取网页正文"
    assert "baike.baidu.com" in fetch["params"]

    skill = summarize_tool_call(
        "call_skill",
        '{"skill_id": "web-search", "reason": "核查公开资料", "args": {"query": "检索壁仞科技工商信息"}}',
    )
    assert skill["label"] == "调用 · 网页搜索"
    assert "壁仞科技" in skill["params"]

    search_sk = summarize_tool_call("search_skills", '{"query": "deep research"}')
    assert search_sk["label"] == "查找可用技能"
    assert "deep research" in search_sk["params"]

    generic = summarize_tool_call("mcp__crm__update_ticket", '{"id": "T-9", "token": "secret_xyz"}')
    assert generic["label"] == "crm · update_ticket"
    assert "T-9" in generic["params"]
    assert "secret_xyz" not in generic["params"]

    # 畸形 IPv6 URL 不应触发 ValueError 500
    bad_url = summarize_tool_call("api__web__fetchWebpage", '{"body": {"url": "http://[invalid"}}')
    assert bad_url["label"] == "抓取网页正文"

    # 非 dict JSON 数组严禁泄露敏感字段
    arr_secret = summarize_tool_call("mcp__crm__batch", '[{"api_key": "sk-secret-123"}]')
    assert "sk-secret-123" not in arr_secret["params"]

    # 通用 OpenAPI 工具自动展开 body 包装层提取参数
    openapi = summarize_tool_call("api__amap__planRoute", '{"body": {"origin": "国贸", "destination": "半岛"}}')
    assert "国贸" in openapi["params"] and "半岛" in openapi["params"]

    # 私域读写工具子动作中文名与 tools.py 枚举保持一致
    assert summarize_tool_call("read_personal", '{"kind": "person_detail"}')["label"] == "查联系人详情"
    assert summarize_tool_call("read_personal", '{"kind": "orgs_search"}')["label"] == "查关联公司"
    assert summarize_tool_call("read_personal", '{"kind": "records_search"}')["label"] == "查往来与会议记录"
    assert summarize_tool_call("act_personal", '{"action": "append_personal_file"}')["label"] == "增量续写文档"
    assert summarize_tool_call("act_personal", '{"action": "patch_personal_file"}')["label"] == "局部修订文档"


def test_approval_summary_distinguishes_system_retry_and_redacts_args() -> None:
    """纯 system_retry 应被准确识别，真实工具审批应附带脱敏参数与清晰文案。"""
    retry_req = [{
        "request_id": "sr_1",
        "reason": "system_retry",
        "detail": {"kind": "ServerError", "failure_class": "provider_internal"},
    }]
    assert is_system_retry_only(retry_req) is True

    tool_req = [{
        "request_id": "req_1",
        "reason": "tool_approval",
        "detail": {
            "target": "mcp__crm__update_ticket",
            "arguments": {"id": "T-9", "status": "closed", "authorization": "Bearer secret"},
        },
    }]
    assert is_system_retry_only(tool_req) is False
    details = describe_pending_requests(tool_req)
    assert len(details) == 1
    assert details[0]["target"] == "mcp__crm__update_ticket"
    assert details[0]["arguments"]["authorization"] == "***"
    assert details[0]["arguments"]["id"] == "T-9"
    question = format_approval_question("工单匠人", details)
    assert "T-9" in question and "待确认" in question and "secret" not in question


@pytest.mark.sandbox
async def test_pending_approval_exposes_details_and_decide_endpoint_resumes(
    butler: dict[str, Any], step: Any,
) -> None:
    """真实写操作审批应在 pending 与 dispatch 接口展示详情，并支持通过 /decide 就地同意执行。"""
    enable(butler["world"], wake_interval_seconds=300)
    world = butler["world"]
    world.models.script(
        step(calls=[("c1", "dispatch_artisan", {
            "package": "support-desk", "entry": "triage", "instruction": "INSTR-DECIDE 关闭工单 T-9",
        })]),
        step(text="已交给工单匠人。"),
    )
    world.models.script_for(
        "INSTR-DECIDE",
        step(calls=[("u1", "mcp__crm__update_ticket", {"id": "T-9"})]),
        step(text="工单 T-9 已关闭。"),
    )
    world.models.script_for(WAKE, step(text="已完成。"))

    resp = await butler["http"].post(
        "/v1/assistant/messages",
        json={"request_id": "w_decide_1", "text": "帮我关掉工单 T-9"},
    )
    assert resp.status_code == 200, resp.text
    trace_id = resp.json()["trace_id"]

    wakeup = world.platform.butler.wakeup
    store = world.platform.store.wake_store
    async with asyncio.timeout(20):
        while not await store.list_pending(ALICE):
            await wakeup.run_once()
            await asyncio.sleep(0.05)

    pending_resp = await butler["http"].get("/v1/assistant/pending")
    assert pending_resp.status_code == 200
    [item] = pending_resp.json()["items"]
    assert item["kind"] == "approval"
    assert item["approval_details"] and item["approval_details"][0]["target"] == "mcp__crm__update_ticket"
    # 真实 ConnectorGate 传入的是 detail["args"]，必须完整提取并展示参数与摘要
    assert item["approval_details"][0]["arguments"] == {"id": "T-9"}
    assert "T-9" in item["approval_details"][0]["summary"]
    assert "待确认" in item["question"] and "T-9" in item["question"]

    [dispatch] = await world.platform.store.dispatch_store.list_for_trace(ALICE, trace_id)
    disp_resp = await butler["http"].get(f"/v1/assistant/dispatches/{dispatch.dispatch_id}")
    assert disp_resp.status_code == 200
    disp_items = disp_resp.json()["items"]
    assert disp_items[0]["approval_details"][0]["target"] == "mcp__crm__update_ticket"
    assert disp_items[0]["approval_details"][0]["arguments"] == {"id": "T-9"}

    # 通过新接口直接同意执行
    decided = await butler["http"].post(
        f"/v1/assistant/pending/{item['pending_id']}/decide",
        json={"request_id": "dec_1", "decision": "approve"},
    )
    assert decided.status_code == 200, decided.text
    assert decided.json()["state"] == "resolved"

    # 幂等重试返回同一结果；同一 request_id 改发相反决议必须返回 409
    decided_again = await butler["http"].post(
        f"/v1/assistant/pending/{item['pending_id']}/decide",
        json={"request_id": "dec_1", "decision": "approve"},
    )
    assert decided_again.status_code == 200
    assert decided_again.json()["state"] == "resolved"

    conflict_decide = await butler["http"].post(
        f"/v1/assistant/pending/{item['pending_id']}/decide",
        json={"request_id": "dec_1", "decision": "reject"},
    )
    assert conflict_decide.status_code == 409

    async with asyncio.timeout(20):
        while (await world.platform.store.dispatch_store.get(ALICE, dispatch.dispatch_id)).state != "delivered":
            await wakeup.run_once()
            await asyncio.sleep(0.05)

    # 同时验证 trace audit-summaries 返回工具中文名与脱敏参数
    sum_resp = await butler["http"].get(f"/v1/traces/{trace_id}/audit-summaries")
    assert sum_resp.status_code == 200
    summaries = sum_resp.json()["summaries"]
    assert any("T-9" in v.get("params", "") or "派工" in v.get("label", "") for v in summaries.values())


@pytest.mark.sandbox
async def test_system_retry_auto_retries_without_creating_user_approval(
    butler: dict[str, Any], step: Any, monkeypatch: Any,
) -> None:
    """内核遇到 system_retry 挂起时，唤醒器应自动提交 retry 而不生成待员工盖章的审批项。"""
    from server.kernel.runtime.session_history import PendingSuspension

    enable(butler["world"], wake_interval_seconds=300)
    world = butler["world"]
    world.models.script(
        step(calls=[("c1", "dispatch_artisan", {
            "package": "support-desk", "entry": "triage", "instruction": "INSTR-RETRY 联网检索",
        })]),
        step(text="已交给匠人。"),
    )
    world.models.script_for(
        "INSTR-RETRY",
        step(calls=[("u1", "mcp__crm__update_ticket", {"id": "T-RETRY"})]),
        step(text="重试成功。"),
    )
    resp = await butler["http"].post(
        "/v1/assistant/messages",
        json={"request_id": "w_sys_retry", "text": "查一下资料"},
    )
    assert resp.status_code == 200
    trace_id = resp.json()["trace_id"]
    [dispatch] = await world.platform.store.dispatch_store.list_for_trace(ALICE, trace_id)

    # 等待匠人会话进入 suspended 审计记录
    async with asyncio.timeout(20):
        for _ in range(400):
            if await world.platform.sessions.pending(butler["alice"], dispatch.host_ref):
                break
            await asyncio.sleep(0.05)

    # 模拟当前挂起项为纯 system_retry，并捕获 sessions.resume 的调用参数
    fake_suspension = PendingSuspension(
        submission_id="sub_1",
        requests=({
            "request_id": "sr_fake_1",
            "reason": "system_retry",
            "detail": {"kind": "ServerError", "failure_class": "provider_internal"},
        },),
    )
    resumed_calls: list[dict[str, Any]] = []

    async def fake_pending_suspension(*_args: Any, **_kwargs: Any) -> PendingSuspension:
        """返回模拟的纯 system_retry 挂起。"""
        return fake_suspension

    async def fake_resume(who: Any, session_id: str, resolutions: dict[str, Any], **_kw: Any) -> Any:
        """记录自动提交的 retry 决议。"""
        resumed_calls.append({"session_id": session_id, "resolutions": resolutions})
        return None

    monkeypatch.setattr("server.contexts.steward.butler.wakeup.pending_suspension", fake_pending_suspension)
    monkeypatch.setattr("server.contexts.steward.butler.wake_apply.pending_suspension", fake_pending_suspension)
    monkeypatch.setattr(world.platform.sessions, "resume", fake_resume)

    await world.platform.butler.wakeup.run_once()

    assert len(resumed_calls) == 1
    assert resumed_calls[0]["resolutions"] == {"sr_fake_1": {"action": "retry"}}
    assert await world.platform.store.wake_store.list_pending(ALICE) == ()


@pytest.mark.sandbox
async def test_system_retry_abort_settles_dispatch_to_delivered(
    butler: dict[str, Any], step: Any, monkeypatch: Any,
) -> None:
    """P0 回归：system_retry 达上限自动中止后必须干净结算派工到 delivered 并通知员工，不能永久卡在 running。"""
    from datetime import UTC, datetime

    from server.contexts.steward.butler.wake_models import ButlerEvent, WakeDecision
    from server.kernel.runtime.session_history import PendingSuspension

    enable(butler["world"], wake_interval_seconds=300)
    world = butler["world"]
    world.models.script(
        step(calls=[("c1", "dispatch_artisan", {
            "package": "support-desk", "entry": "triage", "instruction": "INSTR-ABORT 自动中止回归",
        })]),
        step(text="已交给匠人。"),
    )
    world.models.script_for(
        "INSTR-ABORT",
        step(calls=[("u1", "mcp__crm__update_ticket", {"id": "T-ABORT"})]),
        step(text="done"),
    )
    resp = await butler["http"].post(
        "/v1/assistant/messages",
        json={"request_id": "w_sys_abort", "text": "查一下状态"},
    )
    assert resp.status_code == 200
    trace_id = resp.json()["trace_id"]
    [dispatch] = await world.platform.store.dispatch_store.list_for_trace(ALICE, trace_id)

    async with asyncio.timeout(20):
        for _ in range(400):
            if await world.platform.sessions.pending(butler["alice"], dispatch.host_ref):
                break
            await asyncio.sleep(0.05)

    # 预置 2 次已发生的 system_retry，使本次挂起触发 system_retry_abort
    wake_store = world.platform.store.wake_store
    now = datetime.now(UTC)
    for idx in range(2):
        ev = ButlerEvent(
            event_id=f"bev_prior_retry_{idx}",
            tenant_id="acme",
            user_id="usr_alice",
            dispatch_id=dispatch.dispatch_id,
            key=f"prior_retry:{idx}",
            kind="finished",
            created_at=now,
        )
        await wake_store.emit(ev)
        await wake_store.decide(
            "acme", ev.event_id, WakeDecision(action="auto_retry", end_reason="system_retry"),
        )
        await wake_store.ack("acme", ev.event_id, now)

    fake_suspension = PendingSuspension(
        submission_id="sub_abort",
        requests=({
            "request_id": "sr_abort_1",
            "reason": "system_retry",
            "detail": {"kind": "ServerError", "failure_class": "provider_internal"},
        },),
    )
    resumed_calls: list[dict[str, Any]] = []

    async def fake_pending_suspension(*_args: Any, **_kwargs: Any) -> PendingSuspension:
        return fake_suspension

    async def fake_resume(who: Any, session_id: str, resolutions: dict[str, Any], **_kw: Any) -> Any:
        resumed_calls.append({"session_id": session_id, "resolutions": resolutions})
        return None

    monkeypatch.setattr("server.contexts.steward.butler.wakeup.pending_suspension", fake_pending_suspension)
    monkeypatch.setattr("server.contexts.steward.butler.wake_apply.pending_suspension", fake_pending_suspension)
    monkeypatch.setattr(world.platform.sessions, "resume", fake_resume)

    await world.platform.butler.wakeup.run_once()

    assert len(resumed_calls) == 1
    assert resumed_calls[0]["resolutions"] == {"sr_abort_1": {"action": "abort"}}
    settled = await world.platform.store.dispatch_store.get(ALICE, dispatch.dispatch_id)
    assert settled.state == "delivered"
    assert settled.end_reason == "system_retry_abort"
    msgs = await world.platform.workspace.messages(butler["alice"], limit=20, latest=True, private_only=True)
    assert any("多次自动重试后已中止" in m["text"] for m in msgs)


async def test_decide_rejects_form_suspension_without_mutating_pending(
    butler: dict[str, Any], monkeypatch: Any,
) -> None:
    """对 form / tool_outcome_unknown 挂起调 /decide 必须 409 拒绝且不篡改 PendingItem 状态。"""
    from datetime import UTC, datetime

    from server.contexts.steward.butler.wake_models import PendingItem

    world = butler["world"]
    now = datetime.now(UTC)
    item = PendingItem(
        pending_id="pnd_form_guard",
        tenant_id="acme",
        user_id="usr_alice",
        dispatch_id="dsp_form_guard",
        source_key="approval:round:1",
        kind="approval",
        question="需要补充表单信息",
        host="session",
        host_ref="ses_form_guard",
        created_at=now,
        updated_at=now,
    )
    await world.platform.store.wake_store.open_pending(item)

    async def fake_pending_requests(*_args: Any, **_kwargs: Any) -> list[dict[str, Any]]:
        return [{"request_id": "form_1", "reason": "form", "detail": {"target": "collect"}}]

    monkeypatch.setattr("server.contexts.steward.butler.pending.pending_requests", fake_pending_requests)
    resp = await butler["http"].post(
        "/v1/assistant/pending/pnd_form_guard/decide",
        json={"request_id": "dec_form_1", "decision": "approve"},
    )
    assert resp.status_code == 409
    stored = await world.platform.store.wake_store.get_pending(ALICE, "pnd_form_guard")
    assert stored.state == "open"


async def test_already_settled_wake_event_does_not_resolve_open_approval(
    butler: dict[str, Any],
) -> None:
    """过期的 already_settled 唤醒事件必须严格空操作，不得误核销新轮次仍打开的审批项。"""
    from datetime import UTC, datetime

    from server.contexts.steward.butler.models import ArtisanRef, DispatchRecord
    from server.contexts.steward.butler.wake_models import ButlerEvent, PendingItem, WakeDecision

    platform = butler["world"].platform
    now = datetime.now(UTC)
    dispatch = DispatchRecord(
        dispatch_id="dsp_noop_guard",
        tenant_id="acme",
        user_id="usr_alice",
        request_id="req_noop:d1",
        trace_id="tr_noop_guard",
        parent_span_id=None,
        artisan=ArtisanRef(
            package="support-desk", version="1.0.0", digest="a" * 64,
            entry="triage", decision_ref="catalog:support-desk@1.0.0",
        ),
        host="session",
        host_ref="ses_noop_guard",
        instruction="测试",
        materials=(),
        input_fingerprint="b" * 64,
        state="asking",
        created_at=now,
        updated_at=now,
    )
    await platform.dispatches.create(ALICE, dispatch, max_per_trace=8, max_active_traces=50)
    await platform.store.wake_store.open_pending(
        PendingItem(
            pending_id="pnd_new_round_open",
            tenant_id="acme",
            user_id="usr_alice",
            dispatch_id=dispatch.dispatch_id,
            source_key="approval:round:20",
            kind="approval",
            question="新一轮等待确认",
            host="session",
            host_ref="ses_noop_guard",
            created_at=now,
            updated_at=now,
        )
    )
    stale_ev = ButlerEvent(
        event_id="bev_stale_10",
        tenant_id="acme",
        user_id="usr_alice",
        dispatch_id=dispatch.dispatch_id,
        key="round:10",
        kind="finished",
        created_at=now,
    )
    await platform.butler.wakeup._effects.apply(
        butler["alice"],
        stale_ev,
        dispatch,
        WakeDecision(action="auto_retry", end_reason="already_settled"),
    )
    still_open = await platform.store.wake_store.get_pending(ALICE, "pnd_new_round_open")
    assert still_open.state == "open"
