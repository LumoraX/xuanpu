"""第三版界面（U1）假服务：叠在第一、二版假服务之上，严格对齐 W4-0 第 3.3、9、12 节与 ``http-api.md``。

支持两种模式：
- ``mode="v3"``：开启第三版全部路由、``GET /v2/me`` 新键、``X-Xuanpu-Owner`` 组织切换、市场/插件、
  组织席位与目标（≤ 5 条）、隔间、进化提议、对话脱敏分享、学习洞察与第三方沙盒皮肤；
- ``mode="v2"``：第三版关着——所有第三版新路径回 404 ``not_found``，``/v2/me`` 与第二版逐字一致。

命令行启动::

    uv run python -m tests.web.v3.mock_v3 --port 8765 [--mode v3|v2] [--non-admin]
"""

from __future__ import annotations

import argparse
from typing import TYPE_CHECKING, Any

from starlette.responses import HTMLResponse, JSONResponse, Response
from starlette.routing import Route

from tests.web.v1 import _mock_auth, _mock_bus, mock_v2
from tests.web.v1._mock_state import MockError, MockState, command_result, json_object, mock_of
from tests.web.v2.mock_lines import extra_routes as v2_extra_routes
from tests.web.v3._v3_state import (
    MAX_ACTIVE_GOALS,
    V3_STATE_KEY,
    active_org_of,
    build_v3_state,
    redact_text,
    require_org_scope,
    require_v3,
    seed_v3_cards,
    v3_of,
)

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence
    from pathlib import Path

    from starlette.applications import Starlette
    from starlette.requests import Request
    from starlette.routing import BaseRoute

__all__ = ["create_v3_app", "extra_routes", "main"]

_SANDBOX_SKIN_HTML = """<!doctype html>
<html><head><meta charset="utf-8"><title>Zen Skin</title></head>
<body><main id="zen-stage">Zen Sandboxed Skin</main>
<script>window.parent.postMessage({type:"xuanpu:stage_intent",intent:"ready"},"*");</script>
</body></html>
"""


def _ok(data: Any, status: int = 200) -> Response:
    """返回 JSON 响应。"""
    return JSONResponse(data, status_code=status)


async def get_me_v3(request: Request) -> Response:
    """``GET /v2/me``：第三版开启时返回 kind、actor_owner_id 与 managed_organizations。"""
    v3 = v3_of(request)
    base_res = await _mock_auth.get_me(request)
    if v3.mode != "v3":
        return base_res
    import json

    data: dict[str, Any] = json.loads(bytes(base_res.body).decode("utf-8"))
    org = active_org_of(request, v3)
    person_id = str(data["owner_id"])
    if org is not None:
        data["owner_id"] = org["org_owner_id"]
        data["display_name"] = org["display_name"]
        data["kind"] = "organization"
        data["actor_owner_id"] = person_id
    else:
        data["kind"] = "person"
        data["actor_owner_id"] = person_id
    data["managed_organizations"] = list(v3.managed_orgs)
    return _ok(data)


async def put_preferences_v3(request: Request) -> Response:
    """``PUT /v2/me/preferences``：第三版额外持久化 skin_prefs。"""
    v3 = v3_of(request)
    if v3.mode != "v3":
        return await _mock_auth.put_preferences(request)
    body = await json_object(request)
    state = mock_of(request)
    prefs = state.me(request).setdefault("preferences", {})
    for key in ("skin", "tianyan", "skin_prefs"):
        if key in body:
            prefs[key] = body[key]
    return _ok({"preferences": dict(prefs)})


async def decide_v3(request: Request) -> Response:
    """``POST /v2/decisions/{id}``：先查第三版跨隔间/组织审批判定，否则转交原有处理。"""
    v3 = v3_of(request)
    decision_id = request.path_params["decision_id"]
    if v3.mode == "v3" and decision_id in v3.v3_decisions:
        body = await json_object(request)
        approved = bool(body.get("approved"))
        v3.v3_decisions[decision_id]["state"] = "approved" if approved else "rejected"
        return _ok(command_result(True, {"decision_id": decision_id, "approved": approved}))
    return await _mock_bus.resolve_decision(request)


async def run_command_v3(request: Request) -> Response:
    """``POST /v2/commands/{name}``：处理第三版 ``compartments.respond_assignment``，其余转交原总线。"""
    v3 = v3_of(request)
    name = request.path_params["name"]
    if v3.mode == "v3" and name == "compartments.respond_assignment":
        body = await json_object(request)
        asg_id = str(body.get("assignment_id") or "")
        resp = str(body.get("response") or "")
        for item in v3.assignments:
            if item["assignment_id"] == asg_id:
                item["state"] = "accepted" if resp == "accept" else "declined"
                return _ok(command_result(True, {"assignment_id": asg_id, "state": item["state"]}))
        raise MockError(404, "not_found", "assignment not found")
    return await _mock_bus.run_command(request)


# ---- 互联、组织、隔间 ----

async def issue_invite(request: Request) -> Response:
    """``POST /v2/federation/invites``：组织管理员签发成员邀请。"""
    v3, org = require_org_scope(request)
    inv_id = v3.next_id("inv")
    return _ok({"invite_id": inv_id, "org_owner_id": org["org_owner_id"], "role": "member"}, status=201)


async def accept_invite(request: Request) -> Response:
    """``POST /v2/federation/invites/accept``：个人主人接受邀请并建立隔间。"""
    v3 = require_v3(request)
    body = await json_object(request)
    realm_id = v3.next_id("rlm")
    record = {
        "realm_id": realm_id,
        "display_name": str(body.get("org_name") or "新加入的组织"),
        "kind": "organization",
        "binding_id": v3.next_id("bnd"),
        "org_owner_id": v3.next_id("own_org"),
        "state": "active",
        "opened_at": "2026-12-08T08:10:00Z",
    }
    v3.compartments.append(record)
    return _ok({"binding_id": record["binding_id"], "compartment": record}, status=201)


async def create_org(request: Request) -> Response:
    """``POST /v2/organizations``：创建新组织玄圃。"""
    v3 = require_v3(request)
    body = await json_object(request)
    name = str(body.get("display_name") or "").strip()
    if not name:
        raise MockError(400, "invalid_request", "display_name is required")
    org = {
        "org_owner_id": v3.next_id("own_org"),
        "display_name": name,
        "binding_id": v3.next_id("bnd"),
    }
    v3.managed_orgs.append(org)
    return _ok(org, status=201)


async def list_orgs(request: Request) -> Response:
    """``GET /v2/organizations``：列出管理的组织。"""
    v3 = require_v3(request)
    return _ok({"organizations": list(v3.managed_orgs)})


async def list_seats(request: Request) -> Response:
    """``GET /v2/organizations/seats``：列出组织席位。"""
    v3, _ = require_org_scope(request)
    return _ok({"seats": list(v3.seats)})


async def upsert_seat(request: Request) -> Response:
    """``POST /v2/organizations/seats``：新增或更新席位。"""
    v3, _ = require_org_scope(request)
    body = await json_object(request)
    seat = {
        "seat_id": str(body.get("seat_id") or v3.next_id("seat")),
        "name": str(body.get("name") or ""),
        "responsibility": str(body.get("responsibility") or ""),
        "sla_hours": int(body.get("sla_hours") or 24),
        "permissions": list(body.get("permissions") or []),
        "holder_kind": str(body.get("holder_kind") or "member"),
        "member_binding_id": body.get("member_binding_id"),
        "artisan_id": body.get("artisan_id"),
        "is_approver": bool(body.get("is_approver", False)),
    }
    v3.seats = [s for s in v3.seats if s["seat_id"] != seat["seat_id"]] + [seat]
    return _ok(seat, status=201)


async def handover_seat(request: Request) -> Response:
    """``POST /v2/organizations/seats/{seat_id}/handover``：席位换人交接。"""
    v3, _ = require_org_scope(request)
    seat_id = request.path_params["seat_id"]
    body = await json_object(request)
    for seat in v3.seats:
        if seat["seat_id"] == seat_id:
            seat["holder_kind"] = str(body.get("holder_kind") or seat["holder_kind"])
            seat["member_binding_id"] = body.get("member_binding_id")
            seat["artisan_id"] = body.get("artisan_id")
            return _ok(seat)
    raise MockError(404, "not_found", "seat not found")


async def list_goals(request: Request) -> Response:
    """``GET /v2/organizations/goals``：列出组织目标。"""
    v3, _ = require_org_scope(request)
    return _ok({"goals": list(v3.goals)})


async def set_goal(request: Request) -> Response:
    """``POST /v2/organizations/goals``：新建组织目标（生效上限 5 条）。"""
    v3, _ = require_org_scope(request)
    body = await json_object(request)
    active = [g for g in v3.goals if g["state"] == "active"]
    if len(active) >= MAX_ACTIVE_GOALS:
        raise MockError(429, "quota_exceeded", "at most 5 active organization goals")
    goal = {
        "goal_id": v3.next_id("goal"),
        "title": str(body.get("title") or ""),
        "why": str(body.get("why") or ""),
        "deadline": str(body.get("deadline") or "2026-12-31"),
        "responsible_seat_id": str(body.get("responsible_seat_id") or "seat_contract"),
        "criteria": body.get("criteria"),
        "priority": int(body.get("priority") or 1),
        "state": "active",
    }
    v3.goals.append(goal)
    return _ok(goal, status=201)


async def retire_goal(request: Request) -> Response:
    """``DELETE /v2/organizations/goals/{goal_id}``：停用组织目标。"""
    v3, _ = require_org_scope(request)
    goal_id = request.path_params["goal_id"]
    for goal in v3.goals:
        if goal["goal_id"] == goal_id:
            goal["state"] = "retired"
            return _ok(goal)
    raise MockError(404, "not_found", "goal not found")


async def list_assignments(request: Request) -> Response:
    """``GET /v2/organizations/assignments``：列出席位交办。"""
    v3, _ = require_org_scope(request)
    return _ok({"assignments": list(v3.assignments)})


async def dispatch_assignment(request: Request) -> Response:
    """``POST /v2/organizations/assignments``：手动派活到席位。"""
    v3, _ = require_org_scope(request)
    body = await json_object(request)
    asg = {
        "assignment_id": v3.next_id("asg"),
        "seat_id": str(body.get("seat_id") or "seat_contract"),
        "commission_id": None,
        "brief": str(body.get("brief") or ""),
        "state": "dispatched",
        "due_at": body.get("due_at"),
    }
    v3.assignments.append(asg)
    return _ok(asg, status=201)


async def list_compartments(request: Request) -> Response:
    """``GET /v2/compartments``：列出个人主人的组织隔间。"""
    v3 = require_v3(request)
    return _ok({"compartments": list(v3.compartments)})


async def exit_compartment(request: Request) -> Response:
    """``POST /v2/compartments/{realm_id}/exit``：退出隔间并清理工作缓存。"""
    v3 = require_v3(request)
    realm_id = request.path_params["realm_id"]
    for comp in v3.compartments:
        if comp["realm_id"] == realm_id:
            comp["state"] = "exited"
            comp["cache_purged_at"] = "2026-12-08T08:30:00Z"
            return _ok(comp)
    raise MockError(404, "not_found", "compartment not found")


async def compartment_goals(request: Request) -> Response:
    """``GET /v2/compartments/{realm_id}/goals``：成员查看与自己席位有关的组织目标。"""
    v3 = require_v3(request)
    return _ok({"goals": [g for g in v3.goals if g["state"] == "active"]})


# ---- 官方市场与插件宿主 ----

async def market_items(request: Request) -> Response:
    """``GET /v2/market/items``：搜索官方市场。"""
    v3 = require_v3(request)
    q = (request.query_params.get("q") or "").strip().lower()
    kind = (request.query_params.get("kind") or "").strip()
    items = [
        item for item in v3.market_items
        if (not kind or item["kind"] == kind)
        and (not q or q in item["plugin_id"].lower() or q in str(item["display_name"]).lower())
    ]
    return _ok({"items": items})


async def market_inspect(request: Request) -> Response:
    """``POST /v2/market/inspect``：预检非官方插件归档风险。"""
    v3 = require_v3(request)
    token = v3.next_id("tok_risk")
    return _ok({
        "install_token": token,
        "risk_report": {
            "plugin_id": "third.party.uploaded",
            "display_name": "外部上传插件",
            "version": "0.1.0",
            "signed_by_official": False,
            "warnings": ["not_from_official_market", "requests_network:hooks.example.org"],
            "permissions": {"network": ["hooks.example.org"], "memory_write": [], "effects": []},
            "requires_risk_acceptance": True,
        },
    })


async def market_install(request: Request) -> Response:
    """``POST /v2/market/install``：安装官方或已确认风险的外部插件。"""
    v3 = require_v3(request)
    body = await json_object(request)
    plugin_id = str(body.get("plugin_id") or "")
    official = next((m for m in v3.market_items if m["plugin_id"] == plugin_id), None)
    if official is None and not body.get("risk_accepted"):
        raise MockError(403, "plugin_risk_not_accepted", "external plugin requires risk_accepted=true")
    installed = {
        "plugin_id": plugin_id,
        "version": str(body.get("version") or (official["version"] if official else "0.1.0")),
        "kind": official["kind"] if official else "connection",
        "isolation": official["isolation"] if official else "process",
        "enabled": True,
        "source": "official_market" if official else "external_confirmed",
        "granted_permissions": official["permissions"] if official else {"network": [], "memory_write": [], "effects": []},
        "installed_at": "2026-12-08T08:20:00Z",
        "previous_version": None,
    }
    v3.installed_plugins[plugin_id] = installed
    return _ok(installed, status=201)


async def list_plugins(request: Request) -> Response:
    """``GET /v2/plugins``：列出本主人已装插件。"""
    v3 = require_v3(request)
    return _ok({"plugins": list(v3.installed_plugins.values())})


async def toggle_plugin(request: Request) -> Response:
    """``POST /v2/plugins/{plugin_id}/toggle``：启停插件。"""
    v3 = require_v3(request)
    pid = request.path_params["plugin_id"]
    plugin = v3.installed_plugins.get(pid)
    if plugin is None:
        raise MockError(404, "not_found", "plugin not found")
    body = await json_object(request)
    plugin["enabled"] = bool(body.get("enabled"))
    return _ok(plugin)


async def rollback_plugin(request: Request) -> Response:
    """``POST /v2/plugins/{plugin_id}/rollback``：一键退回上一版。"""
    v3 = require_v3(request)
    pid = request.path_params["plugin_id"]
    plugin = v3.installed_plugins.get(pid)
    if plugin is None:
        raise MockError(404, "not_found", "plugin not found")
    prev = plugin.get("previous_version")
    if not prev:
        raise MockError(409, "conflict", "no previous version")
    plugin["version"] = prev
    plugin["previous_version"] = None
    return _ok(plugin)


async def uninstall_plugin(request: Request) -> Response:
    """``DELETE /v2/plugins/{plugin_id}?data_action=keep|export|delete``：卸载插件。"""
    v3 = require_v3(request)
    pid = request.path_params["plugin_id"]
    action = request.query_params.get("data_action") or ""
    if action not in ("keep", "export", "delete"):
        raise MockError(400, "invalid_request", "data_action must be keep, export, or delete")
    if pid not in v3.installed_plugins:
        raise MockError(404, "not_found", "plugin not found")
    del v3.installed_plugins[pid]
    return _ok({"plugin_id": pid, "data_action": action, "data_items": 1,
                "export_ref": "exp_plg_1" if action == "export" else None})


async def list_ui_plugins(request: Request) -> Response:
    """``GET /v2/plugins/ui``：返回本主人已启用的第三方前端皮肤描述符。"""
    v3 = require_v3(request)
    return _ok({"items": list(v3.ui_plugins)})


async def plugin_ui_asset(request: Request) -> Response:
    """``GET /v2/plugins/ui/{plugin_id}/assets/{path:path}``：返回沙盒皮肤 HTML。"""
    require_v3(request)
    return HTMLResponse(_SANDBOX_SKIN_HTML)


# ---- 进化与学习洞察 ----

async def list_proposals(request: Request) -> Response:
    """``GET /v2/evolution/proposals``：列出本事提议。"""
    v3 = require_v3(request)
    return _ok({"proposals": list(v3.proposals.values())})


async def approve_proposal(request: Request) -> Response:
    """``POST /v2/evolution/proposals/{proposal_id}/approve``：同意启用。"""
    v3 = require_v3(request)
    pid = request.path_params["proposal_id"]
    prop = v3.proposals.get(pid)
    if prop is None:
        raise MockError(404, "not_found", "proposal not found")
    prop["state"] = "approved"
    return _ok(prop)


async def reject_proposal(request: Request) -> Response:
    """``POST /v2/evolution/proposals/{proposal_id}/reject``：拒绝提议。"""
    v3 = require_v3(request)
    pid = request.path_params["proposal_id"]
    prop = v3.proposals.get(pid)
    if prop is None:
        raise MockError(404, "not_found", "proposal not found")
    prop["state"] = "rejected"
    return _ok(prop)


async def preview_share(request: Request) -> Response:
    """``POST /v2/evolution/shares/preview``：生成逐句脱敏预览。"""
    v3 = require_v3(request)
    body = await json_object(request)
    ids = list(body.get("message_ids") or [])
    if not ids:
        raise MockError(400, "invalid_request", "message_ids is required")
    state = mock_of(request)
    by_id = {m["id"]: m for m in state.messages}
    turns: list[dict[str, Any]] = []
    total = 0
    for msg_id in ids:
        msg = by_id.get(msg_id)
        raw = str(msg["text"]) if msg else f"联系张三 lin.zhou@example.com（{msg_id}）"
        redacted, cnt = redact_text(raw)
        total += cnt
        turns.append({
            "role": str(msg["role"]) if msg else "owner",
            "redacted_text": redacted,
            "replacements_count": cnt,
        })
    preview_id = v3.next_id("shr")
    preview = {
        "preview_id": preview_id,
        "message_ids": ids,
        "turns": turns,
        "redacted_entities": total,
        "expires_at": "2026-12-08T09:00:00Z",
    }
    v3.share_previews[preview_id] = preview
    return _ok(preview)


async def confirm_share(request: Request) -> Response:
    """``POST /v2/evolution/shares/confirm``：确认分享脱敏预览。"""
    v3 = require_v3(request)
    body = await json_object(request)
    preview_id = str(body.get("preview_id") or "")
    if preview_id not in v3.share_previews:
        raise MockError(404, "not_found", "preview not found")
    del v3.share_previews[preview_id]
    return _ok({"trajectory_id": v3.next_id("trj"), "preview_id": preview_id})


async def learning_insights(request: Request) -> Response:
    """``GET /v2/learning/insights``：返回纠偏学到的偏好与本机匿名计数。"""
    v3 = require_v3(request)
    return _ok(v3.insights)


def extra_routes(*, mode: str = "v3", is_admin: bool = True) -> Callable[[MockState], Sequence[BaseRoute]]:
    """构造挂到 ``mock_v2.create_app`` 的第三版额外路由钩子。"""
    v2_hook = v2_extra_routes("v2")

    def _build(state: MockState) -> Sequence[BaseRoute]:
        v2_routes = list(v2_hook(state))
        v3_state = build_v3_state(mode=mode, is_admin=is_admin)
        setattr(state, V3_STATE_KEY, v3_state)
        if mode == "v3":
            seed_v3_cards(state)
        v3_routes: list[BaseRoute] = [
            Route("/v2/me", get_me_v3, methods=["GET"]),
            Route("/v2/me/preferences", put_preferences_v3, methods=["PUT"]),
            Route("/v2/decisions/{decision_id}", decide_v3, methods=["POST"]),
            Route("/v2/commands/{name}", run_command_v3, methods=["POST"]),
            Route("/v2/federation/invites", issue_invite, methods=["POST"]),
            Route("/v2/federation/invites/accept", accept_invite, methods=["POST"]),
            Route("/v2/organizations", create_org, methods=["POST"]),
            Route("/v2/organizations", list_orgs, methods=["GET"]),
            Route("/v2/organizations/seats", list_seats, methods=["GET"]),
            Route("/v2/organizations/seats", upsert_seat, methods=["POST"]),
            Route("/v2/organizations/seats/{seat_id}/handover", handover_seat, methods=["POST"]),
            Route("/v2/organizations/goals", list_goals, methods=["GET"]),
            Route("/v2/organizations/goals", set_goal, methods=["POST"]),
            Route("/v2/organizations/goals/{goal_id}", retire_goal, methods=["DELETE"]),
            Route("/v2/organizations/assignments", list_assignments, methods=["GET"]),
            Route("/v2/organizations/assignments", dispatch_assignment, methods=["POST"]),
            Route("/v2/compartments", list_compartments, methods=["GET"]),
            Route("/v2/compartments/{realm_id}/exit", exit_compartment, methods=["POST"]),
            Route("/v2/compartments/{realm_id}/goals", compartment_goals, methods=["GET"]),
            Route("/v2/market/items", market_items, methods=["GET"]),
            Route("/v2/market/inspect", market_inspect, methods=["POST"]),
            Route("/v2/market/install", market_install, methods=["POST"]),
            Route("/v2/plugins/ui", list_ui_plugins, methods=["GET"]),
            Route("/v2/plugins/ui/{plugin_id}/assets/{path:path}", plugin_ui_asset, methods=["GET"]),
            Route("/v2/plugins", list_plugins, methods=["GET"]),
            Route("/v2/plugins/{plugin_id}/toggle", toggle_plugin, methods=["POST"]),
            Route("/v2/plugins/{plugin_id}/rollback", rollback_plugin, methods=["POST"]),
            Route("/v2/plugins/{plugin_id}", uninstall_plugin, methods=["DELETE"]),
            Route("/v2/evolution/proposals", list_proposals, methods=["GET"]),
            Route("/v2/evolution/proposals/{proposal_id}/approve", approve_proposal, methods=["POST"]),
            Route("/v2/evolution/proposals/{proposal_id}/reject", reject_proposal, methods=["POST"]),
            Route("/v2/evolution/shares/preview", preview_share, methods=["POST"]),
            Route("/v2/evolution/shares/confirm", confirm_share, methods=["POST"]),
            Route("/v2/learning/insights", learning_insights, methods=["GET"]),
        ]
        return [*v3_routes, *v2_routes]

    return _build


def create_v3_app(*, mode: str = "v3", is_admin: bool = True, static_dir: Path | None = None,
                  messages: int = 30) -> Starlette:
    """创建第三版假服务 ASGI 应用。"""
    return mock_v2.create_app(
        static_dir=static_dir,
        messages=messages,
        extra_routes=extra_routes(mode=mode, is_admin=is_admin),
    )


def main(argv: list[str] | None = None) -> None:
    """命令行启动第三版假服务。"""
    import uvicorn

    parser = argparse.ArgumentParser(description="xuanpu /v2 third-version mock server")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--mode", choices=("v3", "v2"), default="v3")
    parser.add_argument("--non-admin", action="store_true")
    args = parser.parse_args(argv)
    app = create_v3_app(mode=args.mode, is_admin=not args.non_admin)
    uvicorn.run(app, host=args.host, port=args.port, log_level="warning")


if __name__ == "__main__":
    main()
