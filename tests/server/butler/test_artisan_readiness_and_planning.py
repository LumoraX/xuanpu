"""验证管家自主规划规范：连接器自带缺失密钥反馈、首轮上下文注入、唤醒时间与暂占日程。"""

from __future__ import annotations

import io
import json
import zipfile
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
import taifeng

from server.contexts.steward.butler.engine import MAX_ITERATIONS, SKILLS_DIR
from server.contexts.steward.butler.models import ArtisanRef, DispatchRecord
from server.contexts.steward.butler.personal_guardrails import resolve_event_window
from server.contexts.steward.butler.review import Reviewer
from server.contexts.steward.butler.service import HISTORY_MESSAGES, ButlerMessageBody
from server.contexts.steward.butler.task_board import TaskBoardRecord, TaskBoardStep
from server.contexts.steward.butler.tools import ACT_PERSONAL_DESCRIPTION, PROPOSE_DESCRIPTION
from server.contexts.steward.butler.wake_models import ButlerEvent, PendingItem, WakeDecision
from server.kernel.connectors.connectors import ConnectorGate
from server.kernel.connectors.mcp_connectors import format_missing_secret_error, stdio_environment
from server.kernel.errors import SecretMissingError
from server.kernel.gate.gate_audit import ConnectorToolInfo
from server.kernel.runtime.events import SubmissionIndex
from server.kernel.telemetry.tracing.models import TraceOwner
from spec.manifest import ConnectorSpec


def _pack(files: dict[str, str]) -> bytes:
    """将内存文件字典打包成 zip 业务包归档。"""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, mode="w", compression=zipfile.ZIP_DEFLATED) as zf:
        for name, text in files.items():
            zf.writestr(name, text.encode("utf-8"))
    return buf.getvalue()


def _geo_library_archive() -> bytes:
    """构造一个声明动态密钥与工具中文名的共享技能库包。"""
    return _pack({
        "xuanpu.yaml": """
apiVersion: xuanpu/v1
kind: Package
metadata:
  name: geo-lib
  version: 1.0.0
  description: 通用地理与路线技能库
spec:
  skills:
    dir: skills
    exports: [route-calc]
  connectors:
    - name: mapsvc
      transport: http
      openapi: apis/map.yaml
      baseUrl: https://maps.example.test
      auth: {type: query, name: key, secret: custom-map-key}
      effect: read
      tools:
        - {name: planRoute, effect: read, displayName: {zh-CN: 实时路线规划}}
        - {name: checkWeather, effect: read, displayName: {zh-CN: 天气实况预报}}
""",
        "apis/map.yaml": """
openapi: 3.0.3
info: {title: Map, version: 1.0.0}
paths:
  /route:
    get:
      operationId: planRoute
      responses: {"200": {description: ok}}
  /weather:
    get:
      operationId: checkWeather
      responses: {"200": {description: ok}}
""",
        "skills/route-calc/SKILL.md": """---
name: route-calc
description: 计算通勤路线与耗时
version: 1.0.0
type: composite
tool_names: [api__mapsvc__planRoute, api__mapsvc__checkWeather]
---
# route-calc
""",
    })


def _trip_artisan_archive() -> bytes:
    """构造引用 ``geo-lib`` 共享技能库的出行匠人包。"""
    return _pack({
        "xuanpu.yaml": """
apiVersion: xuanpu/v1
kind: Package
metadata:
  name: smart-trip
  version: 1.0.0
  displayName: {zh-CN: 智能行程匠人}
  description: 规划去程返程路线与天气
spec:
  skills:
    dir: skills
    entries: [plan-trip]
    uses:
      - package: geo-lib
""",
        "skills/plan-trip/SKILL.md": """---
name: plan-trip
description: 结合位置与天气规划完整往返行程
version: 1.0.0
type: composite
entry: true
child_skills: [route-calc]
---
# plan-trip
""",
    })


def test_resolve_event_window_provisional_default() -> None:
    """缺少结束时间时默认暂占 1 小时并标注待定。"""
    start, end, desc, provisional = resolve_event_window(1_700_000_000.0, None, "半岛见何总")
    assert provisional is True
    assert end - start == 3600.0
    assert "结束时间待定" in desc and "半岛见何总" in desc

    start2, end2, desc2, provisional2 = resolve_event_window(
        1_700_000_000.0, 1_700_005_400.0, "正式评审",
    )
    assert provisional2 is False
    assert end2 == 1_700_005_400.0
    assert desc2 == "正式评审"


def test_autonomous_planning_limits_and_skill_budget() -> None:
    """验证迭代上限、历史窗口、渐进式披露入口 SKILL.md 体积预算与工具描述去冲突满足自主规划规范。"""
    assert MAX_ITERATIONS == 24
    assert HISTORY_MESSAGES == 12
    skill_dir = Path(SKILLS_DIR) / "butler"
    skill_path = skill_dir / "SKILL.md"
    # 入口 SKILL.md 采用超薄常驻骨架 + references/*.md 渐进式按需披露，严格压在 5 KB 以内
    assert skill_path.stat().st_size <= 5 * 1024
    for ref_name in ("personal-ops.md", "orchestration.md", "wakeup-review.md", "ops-and-forge.md"):
        ref_file = skill_dir / "references" / ref_name
        assert ref_file.is_file() and ref_file.stat().st_size > 200
        assert f"references/{ref_name}" in skill_path.read_text(encoding="utf-8")
    # PROPOSE_DESCRIPTION 不再夹带旧分流器的保守追问/只提草稿指令
    for legacy in ("日程缺少起止时间请追问", "只提草稿，不说已创建", "不擅自修改"):
        assert legacy not in PROPOSE_DESCRIPTION
    # ACT_PERSONAL_DESCRIPTION 内置 capture_bundle 结构，无需回读 propose
    for key in ("record_kind", "orgs", "persons", "relations"):
        assert key in ACT_PERSONAL_DESCRIPTION


async def test_butler_progressive_disclosure_and_prompt_cache_stability(
    butler: dict[str, Any], step: Any,
) -> None:
    """验证渐进式披露（read_skill 读取 references）与 Prompt Cache 前缀稳定性：
    1. 按需读取 references/wakeup-review.md 成功，越界路径 ../SOUL.md 被拒绝；
    2. 同一轮内调用 read_skill 前后 system_prompt 与 tools 完全不变（纯尾部追加，零缓存击穿）；
    3. 跨不同对话轮次 system_prompt 与 tools 逐字节一致，支持跨轮前缀缓存复用。
    """
    from taifeng.loop.prompt_fingerprint import (
        compute_prompt_fingerprint,
        detect_structural_break_reason,
    )

    world = butler["world"]
    platform = world.platform
    world.models.script(
        step(calls=[
            ("rs_ok", "read_skill", {"skill_id": "butler", "path": "references/wakeup-review.md"}),
            ("rs_bad", "read_skill", {"skill_id": "butler", "path": "../SOUL.md"}),
        ]),
        step(text="已按专项手册完成核对。"),
    )
    resp1 = await butler["http"].post(
        "/v1/assistant/messages",
        json={"request_id": "prog_cache_1", "text": "说明下唤醒复核规则"},
    )
    assert resp1.status_code == 200, resp1.text
    assert len(world.models.requests) >= 2
    req_iter1, req_iter2 = world.models.requests[-2], world.models.requests[-1]

    # 1. read_skill 返回手册正文并拦截越界路径
    req2_dump = str(req_iter2)
    assert "被唤醒一轮" in req2_dump
    assert "path_outside_skill" in req2_dump

    # 2. 同轮渐进披露不改写 system_prompt / tools（零 Prompt Cache 前缀失效）
    assert req_iter1.system_prompt == req_iter2.system_prompt
    assert req_iter1.tools == req_iter2.tools
    pool = await platform.butler.engines.pool("acme", include_soul=True)
    snap = pool.skill_registry.snapshot()
    entry = snap.get("butler")
    assert entry is not None
    fp1 = compute_prompt_fingerprint(
        snapshot=snap, entry_skill=entry, instructions=[], history=[], tools=list(req_iter1.tools),
    )
    fp2 = compute_prompt_fingerprint(
        snapshot=snap, entry_skill=entry, instructions=[], history=[], tools=list(req_iter2.tools),
    )
    assert detect_structural_break_reason(fp1, fp2, []) is None

    # 3. 跨轮次 system_prompt 与 tools 逐字节一致，跨轮命中前缀缓存
    world.models.script(step(text="好的，已收到。"))
    resp2 = await butler["http"].post(
        "/v1/assistant/messages",
        json={"request_id": "prog_cache_2", "text": "你好"},
    )
    assert resp2.status_code == 200, resp2.text
    req_turn2 = world.models.requests[-1]
    assert req_turn2.system_prompt == req_iter1.system_prompt
    assert req_turn2.tools == req_iter1.tools


async def test_connector_runtime_reports_missing_secret_and_unlocks_on_dispatch(
    butler: dict[str, Any], step: Any, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """密钥归属连接器运行时：列表/解析不查 SecretVault，缺密钥时由运行时回传结构化反馈。"""
    world = butler["world"]
    platform = world.platform
    await platform.packages.publish(world.admin, _geo_library_archive(), activate=True)
    await platform.packages.publish(world.admin, _trip_artisan_archive(), activate=True)

    # 监控 SecretVault.get：验证 /v1/assistant/artisans、_payload 与 list_artisans 均不碰密钥库
    vault_calls: list[tuple[str, str]] = []
    orig_get = platform.vault.get

    async def spy_get(tenant_id: str, name: str) -> str:
        vault_calls.append((tenant_id, name))
        return str(await orig_get(tenant_id, name))

    monkeypatch.setattr(platform.vault, "get", spy_get)

    resp = await butler["http"].get("/v1/assistant/artisans")
    assert resp.status_code == 200
    smart = next(i for i in resp.json()["items"] if i["package"] == "smart-trip")
    assert "ready" not in smart and "missing_secrets" not in smart
    assert "mapsvc" in smart["connectors"]

    payload_raw = await platform.butler._payload(
        butler["alice"],
        ButlerMessageBody(request_id="pl_1", text="明天去半岛"),
    )
    payload = json.loads(payload_raw)
    assert any(a["package"] == "smart-trip" for a in payload["available_artisans"])
    assert "pending_items" in payload

    world.models.script(
        step(calls=[("la1", "list_artisans", {})]),
        step(text="已查看可用匠人。"),
    )
    list_resp = await butler["http"].post(
        "/v1/assistant/messages",
        json={"request_id": "list_artisans_no_vault", "text": "有哪些匠人可用"},
    )
    assert list_resp.status_code == 200, list_resp.text
    list_tool_text = str(world.models.requests[-1])
    assert "smart-trip" in list_tool_text and "mapsvc" in list_tool_text
    assert "missing_secrets" not in list_tool_text
    assert vault_calls == []

    # 真正调用该匠人时，由连接器运行时抛出含密钥名与清单解锁能力的结构化 SecretMissingError
    session = await platform.sessions.create(
        butler["alice"], package="smart-trip", entry="plan-trip",
    )
    with pytest.raises(SecretMissingError) as exc_info:
        await platform.sessions.send_message(butler["alice"], session.session_id, "查路线")
    msg = exc_info.value.message
    assert "custom-map-key" in msg
    assert "mapsvc" in msg
    assert "实时路线规划" in msg and "天气实况预报" in msg

    # 管家通过 dispatch_artisan 派工时，直接收到上述结构化失败反馈并能据此给出备选答复
    world.models.script(
        step(calls=[("d1", "dispatch_artisan", {
            "package": "smart-trip",
            "entry": "plan-trip",
            "instruction": "帮我查明天去半岛酒店的往返路线与天气",
        })]),
        step(text="行程匠人当前缺少地图配置，我先按经验预留往返时间，如需实时路线可补充配置。"),
    )
    chat_resp = await butler["http"].post(
        "/v1/assistant/messages",
        json={"request_id": "dsp_missing_key_1", "text": "明天去半岛查路线"},
    )
    assert chat_resp.status_code == 200, chat_resp.text
    feedback_text = str(world.models.requests[-1])
    assert "custom-map-key" in feedback_text
    assert "实时路线规划" in feedback_text and "天气实况预报" in feedback_text


async def test_mcp_stdio_and_runtime_gate_report_structured_missing_secret(
    butler: dict[str, Any],
) -> None:
    """stdio 连接器启动与运行时调用期缺失密钥均应返回含连接器名与解锁能力的结构化提示。"""
    platform = butler["world"].platform
    spec = ConnectorSpec.model_validate({
        "name": "map-mcp",
        "transport": "stdio",
        "command": ["python3", "server.py"],
        "env": {"MAP_API_KEY": {"secret": "mcp-map-key"}},
        "effect": "read",
        "tools": [
            {"name": "plan_route", "effect": "read", "displayName": {"zh-CN": "MCP 实时路线"}},
            {"name": "check_poi", "effect": "read", "displayName": {"zh-CN": "周边地点查询"}},
        ],
    })
    with pytest.raises(SecretMissingError) as exc_info:
        await stdio_environment(spec, base_env={}, tenant_id="acme", vault=platform.vault)
    err_msg = exc_info.value.message
    assert "mcp-map-key" in err_msg
    assert "map-mcp" in err_msg
    assert "MCP 实时路线" in err_msg and "周边地点查询" in err_msg
    # 幂等保护：二次包装不会重复叠加连接器后缀
    assert format_missing_secret_error(exc_info.value, spec).message == err_msg

    # 运行时调用期密钥缺失（如中途被删除）同样通过 ConnectorGate 返回结构化引导
    async def missing_invoke(_args: dict[str, Any]) -> tuple[str, bool]:
        raise SecretMissingError("密钥 'live-map-key' 尚未配置")

    class _AllowPolicy(taifeng.PermissionPolicy):
        async def check(self, request: taifeng.PermissionRequest) -> taifeng.PermissionDecision:
            _ = request
            return taifeng.PermissionDecision(granted=True, mode="allow", reason="test")

    submissions = SubmissionIndex()
    submissions.register_thread("th_1", "ses_1", "usr_alice")
    gate = ConnectorGate(
        invoke=missing_invoke,
        info=ConnectorToolInfo(
            connector="map-mcp", transport="stdio", tool="plan_route", effect="read",
        ),
        full_name="mcp__map-mcp__plan_route",
        tenant_id="acme",
        policy=_AllowPolicy(),
        audit=platform.audit,
        submissions=submissions,
        timeout_seconds=5.0,
        spec=spec,
    )
    res = await gate(
        {}, taifeng.ToolContext(call_id="c1", cancel=taifeng.CancellationToken(), thread_id="th_1"),
    )
    assert res.is_error is True
    assert "live-map-key" in res.output
    assert "map-mcp" in res.output
    assert "MCP 实时路线" in res.output


async def test_payload_includes_all_pending_items_including_approval_and_ruling(
    butler: dict[str, Any],
) -> None:
    """_payload() 自动注入全部未决项（question / approval / ruling），不再漏掉审批与裁决。"""
    platform = butler["world"].platform
    wake_store = platform.store.wake_store
    now = datetime.now(UTC)

    items = [
        PendingItem(
            pending_id="p_q1", tenant_id="acme", user_id="usr_alice",
            dispatch_id="dsp_1", source_key="ask:1", kind="question",
            question="请问要订几份？", host="session", host_ref="ses_q1",
            created_at=now, updated_at=now,
        ),
        PendingItem(
            pending_id="p_a1", tenant_id="acme", user_id="usr_alice",
            dispatch_id="dsp_2", source_key="appr:1", kind="approval",
            question="工单匠人准备关闭工单 T-9，需要你确认", host="session", host_ref="ses_a1",
            created_at=now, updated_at=now,
        ),
        PendingItem(
            pending_id="p_r1", tenant_id="acme", user_id="usr_alice",
            dispatch_id="dsp_3", source_key="ruling:g1:0", kind="ruling",
            question="两位专家结论矛盾，请裁决方案 A 或 B", host="session", host_ref="ses_r1",
            created_at=now, updated_at=now,
        ),
    ]
    for item in items:
        await wake_store.open_pending(item)

    payload_raw = await platform.butler._payload(
        butler["alice"],
        ButlerMessageBody(request_id="pl_pending_all", text="现在有哪些需要我处理的？"),
    )
    payload = json.loads(payload_raw)
    assert {i["kind"] for i in payload["pending_items"]} == {"question", "approval", "ruling"}
    assert [q["pending_id"] for q in payload["pending_questions"]] == ["p_q1"]


async def test_create_event_without_end_at_succeeds_and_is_undoable(
    butler: dict[str, Any], step: Any,
) -> None:
    """管家面对「结束时间未知」的赴约请求可直接暂占日程并支持一键撤回。"""
    world = butler["world"]
    world.models.script(
        step(calls=[("e1", "act_personal", {
            "action": "create_event",
            "title": "半岛见何总",
            "start_at": "2026-11-29T14:30:00+08:00",
            "description": "地点：半岛酒店",
        })]),
        step(text="已为你暂占明天 14:30-15:30（结束时间待定）并检查冲突。"),
    )
    resp = await butler["http"].post(
        "/v1/assistant/messages",
        json={"request_id": "evt_tentative_1", "text": "明天下午2:30到半岛找何总，结束时间未知"},
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    events = await world.platform.workspace.list(butler["alice"], kind="event")
    assert len(events) == 1
    ev = events[0]["data"]
    assert ev["title"] == "半岛见何总"
    assert float(ev["end_at"]) - float(ev["start_at"]) == 3600.0
    assert "结束时间待定" in ev["description"]

    # 验证一键撤回能够将暂占日程移入回收站
    actions = body.get("executed_actions") or []
    assert len(actions) == 1 and actions[0]["undoable"] is True
    action_id = actions[0]["action_id"]
    undo_resp = await butler["http"].post(
        f"/v1/assistant/actions/evt_tentative_1/{action_id}/undo",
    )
    assert undo_resp.status_code == 200, undo_resp.text
    assert undo_resp.json()["state"] == "undone"
    assert await world.platform.workspace.list(butler["alice"], kind="event") == []


async def test_review_wake_payload_includes_now_and_timezone(
    butler: dict[str, Any], step: Any,
) -> None:
    """唤醒复核（review.py）输入必须携带 now/timezone、活跃任务板、可用匠人名册与本人偏好。"""
    world = butler["world"]
    platform = world.platform
    now = datetime.now(UTC)
    owner = TraceOwner(tenant_id="acme", user_id="usr_alice")
    await platform.store.task_board_store.upsert(
        owner,
        TaskBoardRecord(
            board_id="btb_wake_tz",
            tenant_id="acme",
            user_id="usr_alice",
            trace_id="tr_wake_tz",
            title="半岛赴约全周期安排",
            focus="等待行程匠人返回路线后补建出发提醒",
            status="active",
            steps=(
                TaskBoardStep(id="s1", title="暂占会面日程", status="done"),
                TaskBoardStep(id="s2", title="补建通勤时间块与出发提醒", status="pending"),
            ),
            created_at=now,
            updated_at=now,
        ),
    )
    dispatch = DispatchRecord(
        dispatch_id="dsp_wake_tz",
        tenant_id="acme",
        user_id="usr_alice",
        request_id="req_wake_tz:d1",
        trace_id="tr_wake_tz",
        parent_span_id=None,
        artisan=ArtisanRef(
            package="smart-trip",
            version="1.0.0",
            digest="a" * 64,
            entry="plan-trip",
            decision_ref="catalog:smart-trip@1.0.0",
            display_name="智能行程匠人",
        ),
        host="session",
        host_ref="ses_wake_tz",
        instruction="规划明天下午去半岛的行程",
        materials=(),
        input_fingerprint="b" * 64,
        state="running",
        created_at=now,
        updated_at=now,
    )
    event = ButlerEvent(
        event_id="ev_wake_tz",
        tenant_id="acme",
        user_id="usr_alice",
        dispatch_id=dispatch.dispatch_id,
        key="round:1",
        kind="finished",
        created_at=now,
    )
    base = WakeDecision(
        action="deliver",
        passed=True,
        checks={"terminal": True, "succeeded": True},
        artisan_text="预计驾车 35 分钟到达半岛酒店。",
        final_state="completed",
        end_reason="ok",
    )
    world.models.script(step(text="已结合时间基准复核行程结果并收口。"))
    reviewer = Reviewer(platform, platform.butler.engines)
    decision = await reviewer.review(butler["alice"], event, dispatch, base, can_answer=True)
    assert decision.review == "已结合时间基准复核行程结果并收口。"
    req_text = str(world.models.requests[-1])
    assert '"purpose": "artisan_round_finished"' in req_text
    assert '"timezone": "Asia/Shanghai"' in req_text
    assert '"now": "20' in req_text
    assert "半岛赴约全周期安排" in req_text
    assert '"active_dispatches"' in req_text
    assert '"available_artisans"' in req_text
    assert '"personal"' in req_text


async def test_dynamic_relay_hop_preserves_original_employee_words_and_sibling_dispatches(
    butler: dict[str, Any], step: Any,
) -> None:
    """动态接力第 2 跳唤醒应回溯主人原始提问，并注入仍在运行中的同 trace 兄弟派工。"""
    world = butler["world"]
    platform = world.platform
    alice = butler["alice"]
    now = datetime.now(UTC)
    owner = TraceOwner(tenant_id="acme", user_id="usr_alice")
    await platform.workspace.append_message(
        alice, "user", "明天下午2:30去半岛见何总，顺便调研公司近况", "req_root_relay:user",
    )
    ref_trip = ArtisanRef(
        package="smart-trip", version="1.0.0", digest="a" * 64,
        entry="plan-trip", decision_ref="catalog:smart-trip@1.0.0",
    )
    ref_web = ArtisanRef(
        package="web-research", version="1.0.0", digest="b" * 64,
        entry="research", decision_ref="catalog:web-research@1.0.0",
    )
    await platform.dispatches.create(
        owner,
        DispatchRecord(
            dispatch_id="dsp_hop1", tenant_id="acme", user_id="usr_alice",
            request_id="req_root_relay:d1", trace_id="tr_relay_ctx",
            parent_span_id=None, artisan=ref_trip, host="session",
            host_ref="ses_hop1", instruction="查路线", materials=(),
            input_fingerprint="c" * 64, state="delivered", created_at=now, updated_at=now,
        ),
        max_per_trace=8, max_active_traces=50,
    )
    await platform.dispatches.create(
        owner,
        DispatchRecord(
            dispatch_id="dsp_sibling_running", tenant_id="acme", user_id="usr_alice",
            request_id="req_root_relay:d2", trace_id="tr_relay_ctx",
            parent_span_id=None, artisan=ref_web, host="session",
            host_ref="ses_sib", instruction="调研何总公司", materials=(),
            input_fingerprint="d" * 64, state="running", created_at=now, updated_at=now,
        ),
        max_per_trace=8, max_active_traces=50,
    )
    hop2 = DispatchRecord(
        dispatch_id="dsp_hop2", tenant_id="acme", user_id="usr_alice",
        request_id="wake-ev_hop1:d1", trace_id="tr_relay_ctx",
        parent_span_id=None, artisan=ref_trip, host="session",
        host_ref="ses_hop2", instruction="生成行程简报", materials=(),
        input_fingerprint="e" * 64, state="running", created_at=now, updated_at=now,
    )
    await platform.dispatches.create(owner, hop2, max_per_trace=8, max_active_traces=50)
    ev = ButlerEvent(
        event_id="ev_hop2", tenant_id="acme", user_id="usr_alice",
        dispatch_id=hop2.dispatch_id, key="round:1", kind="finished", created_at=now,
    )
    base = WakeDecision(
        action="deliver", passed=True, checks={"terminal": True, "succeeded": True},
        artisan_text="行程简报已完成。", final_state="completed", end_reason="ok",
    )
    world.models.script(step(text="已整合原需求并等待兄弟调研完成后统一收口。"))
    reviewer = Reviewer(platform, platform.butler.engines)
    await reviewer.review(alice, ev, hop2, base, can_answer=True)
    req_text = str(world.models.requests[-1])
    assert "明天下午2:30去半岛见何总，顺便调研公司近况" in req_text
    assert "dsp_sibling_running" in req_text
    assert "web-research" in req_text


async def test_connector_gate_write_secret_missing_returns_error_not_outcome_unknown(
    butler: dict[str, Any],
) -> None:
    """写/对外连接器在发请求前缺密钥时应直接返回结构化错误，不得误升级为 TOOL_OUTCOME_UNKNOWN。"""
    platform = butler["world"].platform

    class _AllowPolicy(taifeng.PermissionPolicy):
        async def check(self, request: taifeng.PermissionRequest) -> taifeng.PermissionDecision:
            _ = request
            return taifeng.PermissionDecision(granted=True, mode="allow", reason="test")

    spec = ConnectorSpec.model_validate({
        "name": "crm",
        "transport": "http",
        "openapi": "openapi.yaml",
        "tools": [
            {"name": "update_ticket", "effect": "write", "displayName": {"zh-CN": "更新工单"}},
        ],
    })

    async def fail_secret(_args: dict[str, Any]) -> tuple[str, bool]:
        raise SecretMissingError("缺少密钥 'CRM_API_KEY'")

    submissions = SubmissionIndex()
    submissions.register_thread("thr_w", "ses_w", "usr_alice")
    gate = ConnectorGate(
        invoke=fail_secret,
        info=ConnectorToolInfo(connector="crm", transport="http", tool="update_ticket", effect="write"),
        full_name="api__crm__update_ticket",
        tenant_id="acme",
        policy=_AllowPolicy(),
        audit=platform.audit,
        submissions=submissions,
        timeout_seconds=10.0,
        spec=spec,
    )
    ctx = taifeng.ToolContext(
        call_id="c_write_sec",
        thread_id="thr_w",
        cancel=taifeng.CancellationToken(),
        extras={},
    )
    res = await gate({"id": "T-1"}, ctx)
    assert res.is_error is True
    assert "CRM_API_KEY" in res.output
    assert "（连接器 crm）" in res.output
    assert "更新工单" in res.output


async def test_review_catches_turn_timeout_and_preserves_executed_actions(
    butler: dict[str, Any], monkeypatch: Any,
) -> None:
    """唤醒复核遇到 TurnTimeout 不应逃逸造成重复重放，且需保留已执行的私域动作供一键撤回。"""
    from server.contexts.steward.butler.engine import TurnTimeout

    world = butler["world"]
    platform = world.platform
    now = datetime.now(UTC)
    dispatch = DispatchRecord(
        dispatch_id="dsp_wake_to",
        tenant_id="acme",
        user_id="usr_alice",
        request_id="req_to:d1",
        trace_id="tr_wake_to",
        parent_span_id=None,
        artisan=ArtisanRef(
            package="smart-trip", version="1.0.0", digest="a" * 64,
            entry="plan-trip", decision_ref="catalog:smart-trip@1.0.0",
        ),
        host="session",
        host_ref="ses_to",
        instruction="查路线",
        materials=(),
        input_fingerprint="f" * 64,
        state="running",
        created_at=now,
        updated_at=now,
    )
    event = ButlerEvent(
        event_id="ev_wake_to", tenant_id="acme", user_id="usr_alice",
        dispatch_id=dispatch.dispatch_id, key="round:1", kind="finished", created_at=now,
    )
    base = WakeDecision(
        action="deliver", passed=True, checks={"terminal": True, "succeeded": True},
        artisan_text="行程完成。", final_state="completed", end_reason="ok",
    )

    async def fake_run(turn: Any, _payload: str, **_kw: Any) -> str:
        turn.executed_actions.append({
            "action_id": "act_partial_1", "action": "create_todo",
            "title": "已新建待办", "summary": "提前出发", "undoable": True,
        })
        raise TurnTimeout(30.0)

    reviewer = Reviewer(platform, platform.butler.engines)
    monkeypatch.setattr(platform.butler.engines, "run", fake_run)
    decision = await reviewer.review(butler["alice"], event, dispatch, base, can_answer=True)
    assert decision.action == "deliver"
    assert len(decision.executed_actions) == 1
    assert decision.executed_actions[0]["action_id"] == "act_partial_1"


@pytest.mark.sandbox
async def test_wake_blocks_group_writes_and_bundle_updates_and_counts_only_relay_hops(
    butler: dict[str, Any],
) -> None:
    """编组成员唤醒禁止私域写入/单独接力；唤醒 capture_bundle 禁止覆盖既有档案；接力跳数仅计 wake- 跳。"""
    import pytest

    from server.contexts.steward.butler.personal_guardrails import (
        assert_wake_personal_action_allowed,
    )
    from server.contexts.steward.butler.tools import _refusal
    from server.contexts.steward.butler.turn import ButlerTurn, WakeContext
    from server.kernel.errors import InvalidRequestError, NotFoundError

    now = datetime.now(UTC)
    ref = ArtisanRef(
        package="support-desk", version="1.0.0", digest="a" * 64,
        entry="triage", decision_ref="catalog:support-desk@1.0.0",
    )
    grp_dispatch = DispatchRecord(
        dispatch_id="dsp_grp_m1", tenant_id="acme", user_id="usr_alice",
        request_id="grp:g1:0:0", trace_id="tr_grp_m1", parent_span_id=None,
        artisan=ref, host="session", host_ref="ses_gm1", instruction="调研",
        materials=(), group_id="grp_1", input_fingerprint="a" * 64,
        state="running", created_at=now, updated_at=now,
    )
    grp_turn = ButlerTurn(
        who=butler["alice"], request_id="wake-ev_g1", trace_id="tr_grp_m1",
        timezone="Asia/Shanghai",
        wake=WakeContext(dispatch=grp_dispatch, artisan_text="ok", can_answer=True, passed=True),
    )
    assert _refusal("act_personal", grp_turn) is not None
    assert _refusal("dispatch_artisan", grp_turn) is not None

    solo_dispatch = grp_dispatch.model_copy(update={"dispatch_id": "dsp_solo_1", "group_id": None})
    solo_turn = ButlerTurn(
        who=butler["alice"], request_id="wake-ev_s1", trace_id="tr_solo_1",
        timezone="Asia/Shanghai",
        wake=WakeContext(dispatch=solo_dispatch, artisan_text="ok", can_answer=True, passed=True),
    )
    with pytest.raises(InvalidRequestError, match="既有联系人"):
        assert_wake_personal_action_allowed(
            solo_turn,
            "capture_bundle",
            {"bundle": {"persons": [{"action": "update", "person_id": "p_old", "profile": {"name": "何总"}}]}},
        )
    with pytest.raises(InvalidRequestError, match="既有公司"):
        assert_wake_personal_action_allowed(
            solo_turn,
            "capture_bundle",
            {"bundle": {"orgs": [{"action": "update", "org_id": "o_old", "profile": {"name": "半岛"}}]}},
        )
    with pytest.raises(InvalidRequestError, match="既有个人文件"):
        assert_wake_personal_action_allowed(
            solo_turn,
            "capture_bundle",
            {"bundle": {"record": {"attachment_file_ids": ["file_preexisting"]}}},
        )

    # 验证唤醒接力在无效匠人时不残留孤儿产物，且超长说明拼接接力后缀后不越过 INSTRUCTION_MAX
    platform = butler["world"].platform
    owner = TraceOwner(tenant_id="acme", user_id="usr_alice")
    await platform.dispatches.create(
        owner,
        DispatchRecord(
            dispatch_id="dsp_init_1", tenant_id="acme", user_id="usr_alice",
            request_id="req_par:d1", trace_id="tr_hop_count",
            parent_span_id=None, artisan=ref, host="session",
            host_ref="ses_init_1", instruction="初始任务", materials=(),
            input_fingerprint="1" * 64, state="delivered", created_at=now, updated_at=now,
        ),
        max_per_trace=8, max_active_traces=50,
    )
    hop_turn = ButlerTurn(
        who=butler["alice"], request_id="wake-ev_hop_test", trace_id="tr_hop_count",
        timezone="Asia/Shanghai",
        wake=WakeContext(dispatch=solo_dispatch, artisan_text="阶段成果", can_answer=True, passed=True),
    )
    hop_turn.note_root("ex.root_hop")
    with pytest.raises(NotFoundError):
        await platform.butler.tools._dispatch(
            hop_turn, {"package": "nonexistent-pkg", "entry": "missing", "instruction": "无效派工"}, "c_hop_bad",
        )
    assert await platform.trace_artifacts.list_for_trace(owner, "tr_hop_count") == ()
    long_instr = "深入分析并整理结论" * 500
    res_ok = await platform.butler.tools._dispatch(
        hop_turn, {"package": "support-desk", "entry": "triage", "instruction": long_instr}, "c_hop_ok",
    )
    assert res_ok.is_error is False, res_ok.output
    assert len(await platform.trace_artifacts.list_for_trace(owner, "tr_hop_count")) == 1
