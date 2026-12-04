"""第二版界面的假服务路由（N8 T9，稿第 6 节）：经 ``tests/web/v1/mock_v2.py`` 的 ``extra_routes`` 钩子挂上。

形状照 ``docs/architecture/http-api.md`` 的「长期授权（N2）」「久不回（N3）」与「第二版接口（第 3 波）」各节，
行为照 JS 假路由 ``tests/web/v2/v2_mock.cjs``；状态在内存（``_lines_state.py``），命令在 ``_lines_commands.py``。

两种模式：

- ``"v2"``：拟稿、授权、久不回、查证、会诊、关系版图的 17 条路径（另有邀请与已发出两条只读列表），本线的十条命令，
  通用查询 ``silence.watches`` 与四条列表查询，``GET /v2/decisions`` 每项带五个新键，拍板时拟稿跟着变，
  概览「等我」的 ``due_at`` 取 ``wait_until``；「更多」多出各线的表单；对话末尾有四种新卡的种子消息；
- ``"v1"``：第二版关着——17 条路径一律 404 ``not_found``（不落到第一版同前缀的路由上回 405），其余与第一版逐字相同。

用法::

    from tests.web.v1.mock_v2 import create_app
    from tests.web.v2.mock_lines import extra_routes
    app = create_app(extra_routes=extra_routes("v2"))

命令行：``python -m tests.web.v1.mock_v2 --v2``。
"""

from __future__ import annotations

import json
from datetime import date, timedelta
from typing import TYPE_CHECKING, Any, cast

from starlette.responses import JSONResponse, Response
from starlette.routing import Route

from tests.web.v1 import _mock_bus, _mock_talk
from tests.web.v1._mock_state import MockError, command_result, json_object, mock_of
from tests.web.v2._lines_commands import run_command
from tests.web.v2._lines_state import (
    LINES_KEY,
    WAIT_KEYS,
    build_lines,
    choice_of,
    emit,
    install,
    limit_of,
    lines_of,
    utc_now,
)

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence

    from starlette.requests import Request
    from starlette.routing import BaseRoute

    from tests.web.v1._mock_state import MockState
    from tests.web.v2._lines_state import Lines

__all__ = ["LINE_PATHS", "MODES", "extra_routes"]

MODES = ("v1", "v2")
DRAFT_EDIT_KEYS = frozenset({"expected_version", "to", "cc", "subject", "body"})
GRANT_HORIZON_DAYS = 365
OWNER_UTC_OFFSET = timedelta(hours=8)
"""演示主人在上海：授权延期的「当天 23:59:59」按东八区算。"""


def _ok(data: Any) -> Response:
    """200 JSON。"""
    return JSONResponse(data)


# ---- 拟稿（N1） ----

async def list_drafts(request: Request) -> Response:
    """``GET /v2/outbound/drafts?state=&limit=``：新建的在前。"""
    lines = lines_of(request)
    state = choice_of(request, "state", ("draft", "pending", "sent", "failed", "discarded", "all"),
                      "all")
    limit = limit_of(request, 50, 200)
    rows = sorted(lines.drafts.values(), key=lambda d: d["created_at"], reverse=True)
    return _ok({"drafts": [d for d in rows if state in ("all", d["state"])][:limit]})


def _draft(request: Request) -> dict[str, Any]:
    """路径里的拟稿；没有 404 ``draft_not_found``。"""
    draft = lines_of(request).drafts.get(request.path_params["draft_id"])
    if draft is None:
        raise MockError(404, "draft_not_found", "draft not found")
    return draft


async def get_draft(request: Request) -> Response:
    """``GET /v2/outbound/drafts/{id}``。"""
    return _ok(_draft(request))


async def edit_draft(request: Request) -> Response:
    """``PUT /v2/outbound/drafts/{id}``：版本不符或已发、已丢 409 ``draft_conflict``；多余键 400。"""
    draft = _draft(request)
    body = await json_object(request)
    if set(body) - DRAFT_EDIT_KEYS or not isinstance(body.get("expected_version"), int):
        raise MockError(400, "invalid_request", "body is {expected_version, to?, cc?, subject?, body?}")
    if body["expected_version"] != draft["version"] or draft["state"] not in ("draft", "pending"):
        raise MockError(409, "draft_conflict", "the draft changed or can no longer be edited")
    state = mock_of(request)
    old = dict(draft)
    for key in ("to", "cc", "subject", "body"):
        if key in body:
            draft[key] = body[key]
    draft.update({"version": draft["version"] + 1, "edited_by": "owner",
                  "updated_at": utc_now(state)})
    undo = state.new_undo(f"edit draft {draft['id']}", lambda: draft.update(old))
    emit(state, request, "outbound.DraftEdited", {"draft_id": draft["id"],
                                                  "version": draft["version"]})
    return _ok(command_result(True, {"draft_id": draft["id"], "version": draft["version"],
                                     "state": draft["state"]}, undo=undo))


async def list_invitations(request: Request) -> Response:
    """``GET /v2/outbound/invitations``：假服务里没有收到的邀请。"""
    lines_of(request)
    choice_of(request, "state", ("needs_action", "answered", "all"), "all")
    return _ok({"invitations": []})


async def list_sent(request: Request) -> Response:
    """``GET /v2/outbound/sent``：由已发出的拟稿现算。"""
    lines = lines_of(request)
    limit = limit_of(request, 50, 200)
    sent = [{"id": f"sent_{d['id']}", "draft_id": d["id"], "channel": d["channel"],
             "to": [p["name"] for p in d["to"]], "sent_at": d["updated_at"], "basis": "owner_said",
             "grant_id": None, "signed_as": d["sign_as"], "receipt_ref": None}
            for d in lines.drafts.values() if d["state"] == "sent"]
    return _ok({"sent": sent[:limit]})


# ---- 长期授权（N2） ----

def _grant(request: Request) -> dict[str, Any]:
    """路径里的授权；没有 404 ``grant_not_found``。"""
    grant = lines_of(request).grants.get(request.path_params["grant_id"])
    if grant is None:
        raise MockError(404, "grant_not_found", "grant not found")
    return grant


def _move(request: Request, grant: dict[str, Any], allowed: tuple[str, ...],
          change: dict[str, Any], event: str) -> Response:
    """授权状态迁移：不在可迁的状态 409；办成推事件、回新的 ``GrantView``。"""
    if grant["state"] not in allowed:
        raise MockError(409, "grant_state_conflict", f"grant is {grant['state']}")
    grant.update(change)
    emit(mock_of(request), request, f"governance.{event}", {"grant_id": grant["id"]})
    return _ok(command_result(True, dict(grant)))


async def list_grants(request: Request) -> Response:
    """``GET /v2/grants?state=active|proposed|all``。"""
    lines = lines_of(request)
    state = choice_of(request, "state", ("active", "proposed", "all"), "all")
    return _ok({"grants": [g for g in lines.grants.values() if state in ("all", g["state"])]})


async def get_grant(request: Request) -> Response:
    """``GET /v2/grants/{id}``。"""
    return _ok(_grant(request))


async def confirm_grant(request: Request) -> Response:
    """``POST /v2/grants/{id}/confirm``：只许 ``proposed``。"""
    grant = _grant(request)
    return _move(request, grant, ("proposed",),
                 {"state": "active", "confirmed_at": utc_now(mock_of(request))}, "GrantConfirmed")


async def extend_grant(request: Request) -> Response:
    """``POST /v2/grants/{id}/extend {until: YYYY-MM-DD}``：主人本地当天 23:59:59 到期，至多今天加 365 天。"""
    grant = _grant(request)
    body = await json_object(request)
    try:
        until = date.fromisoformat(str(body.get("until")))
    except ValueError as exc:
        raise MockError(400, "grant_invalid", "until must be YYYY-MM-DD") from exc
    today = (mock_of(request).clock.now() + OWNER_UTC_OFFSET).date()
    if set(body) != {"until"} or not today < until <= today + timedelta(days=GRANT_HORIZON_DAYS):
        raise MockError(400, "grant_invalid", "until must be within 365 days")
    # 东八区当天 23:59:59 = UTC 当天 15:59:59
    utc_end = f"{until.isoformat()}T15:59:59Z"
    return _move(request, grant, ("active", "expired"), {"state": "active", "until": utc_end},
                 "GrantExtended")


async def revoke_grant(request: Request) -> Response:
    """``DELETE /v2/grants/{id}``：只许 ``active``。"""
    grant = _grant(request)
    return _move(request, grant, ("active",),
                 {"state": "revoked", "revoked_at": utc_now(mock_of(request))}, "GrantRevoked")


async def grant_uses(request: Request) -> Response:
    """``GET /v2/grants/{id}/uses?limit=``：新的在前。"""
    grant = _grant(request)
    limit = limit_of(request, 50, 200)
    return _ok({"uses": lines_of(request).uses.get(grant["id"], [])[:limit]})


# ---- 久不回（N3） ----

async def get_silence(request: Request) -> Response:
    """``GET /v2/silence/settings``。"""
    return _ok(lines_of(request).silence)


async def put_silence(request: Request) -> Response:
    """``PUT /v2/silence/settings {enabled?, hours?}``：``hours`` 不在 1–168 时 400。"""
    lines = lines_of(request)
    body = await json_object(request)
    hours = body.get("hours")
    bad_hours = "hours" in body and (isinstance(hours, bool) or not isinstance(hours, int)
                                     or not 1 <= hours <= 168)
    bad_enabled = "enabled" in body and not isinstance(body["enabled"], bool)
    if set(body) - {"enabled", "hours"} or bad_hours or bad_enabled:
        raise MockError(400, "invalid_request", "body is {enabled?: bool, hours?: 1..168}")
    state = mock_of(request)
    old = dict(lines.silence)
    lines.silence.update({**body, "updated_at": utc_now(state)})
    undo = state.new_undo("silence settings", lambda: lines.silence.update(old))
    waiting = sum(1 for w in lines.watches if w["state"] == "waiting")
    return _ok(command_result(True, {**lines.silence, "pending_with_wait": waiting}, undo=undo))


# ---- 查证（N4）、会诊（N7） ----

INQUIRY_STATES = {"open": ("open", "running"), "resolved": ("resolved", "failed", "cancelled"),
                  "shelved": ("shelved",)}


async def list_inquiries(request: Request) -> Response:
    """``GET /v2/inquiries?state=&limit=``：最新开的在前。"""
    lines = lines_of(request)
    state = choice_of(request, "state", ("open", "resolved", "shelved", "all"), "all")
    limit = limit_of(request, 50, 50)
    rows = sorted(lines.inquiries.values(), key=lambda i: i["opened_at"], reverse=True)
    picked = [i for i in rows if state == "all" or i["state"] in INQUIRY_STATES[state]]
    return _ok({"inquiries": picked[:limit]})


async def get_inquiry(request: Request) -> Response:
    """``GET /v2/inquiries/{id}``。"""
    inquiry = lines_of(request).inquiries.get(request.path_params["inquiry_id"])
    if inquiry is None:
        raise MockError(404, "inquiry_not_found", "inquiry not found")
    return _ok(inquiry)


async def get_consult(request: Request) -> Response:
    """``GET /v2/workshop/consults/{id}``。"""
    consult = lines_of(request).consults.get(request.path_params["consult_id"])
    if consult is None:
        raise MockError(404, "consult_not_found", "consult not found")
    return _ok(consult)


# ---- 关系版图（N5） ----

def _int_param(request: Request, name: str, default: int, top: int) -> int:
    """整数查询参数：1 到 top；不合法 400。"""
    raw = request.query_params.get(name, str(default))
    if not raw.isdigit() or not 1 <= int(raw) <= top:
        raise MockError(400, "invalid_request", f"{name} must be 1..{top}")
    return int(raw)


def related_data(request: Request) -> dict[str, Any]:
    """关系：``entity_id`` 与 ``q`` 恰好给一个；按跳数截到 ``hops``、条数截到 ``limit``。"""
    lines = lines_of(request)
    params = request.query_params
    if bool(params.get("entity_id")) == bool(params.get("q")):
        raise MockError(400, "invalid_request", "give exactly one of entity_id or q")
    hops = _int_param(request, "hops", 2, 3)
    limit = _int_param(request, "limit", 20, 100)
    rows = [r for r in lines.relations["relations"] if r["hops"] <= hops][:limit]
    return {"relations": rows, "semantic": lines.relations["semantic"]}


async def related(request: Request) -> Response:
    """``GET /v2/memory/related``。"""
    return _ok(related_data(request))


def contradictions_data(request: Request) -> dict[str, Any]:
    """矛盾：``state`` 缺省 ``open``；``subject`` 是实体号或名字。"""
    lines = lines_of(request)
    state = choice_of(request, "state", ("open", "resolved", "all"), "open")
    subject = request.query_params.get("subject")
    rows = [c for c in lines.contradictions if state in ("all", c["state"])
            and subject in (None, c["subject_id"], c["subject_name"])]
    return {"contradictions": rows}


async def contradictions(request: Request) -> Response:
    """``GET /v2/memory/contradictions``。"""
    return _ok(contradictions_data(request))


async def semantic(request: Request) -> Response:
    """``GET /v2/memory/semantic``。"""
    return _ok(lines_of(request).semantic)


# ---- 判定、概览、通用查询 ----

def _with_wait(state: MockState, decision: dict[str, Any]) -> dict[str, Any]:
    """一件在等的事加上五个新键（没登记的都是 ``null``）。"""
    extras = cast("Lines", state.data[LINES_KEY]).extras.get(decision["decision_id"], {})
    return {**decision, **{key: extras.get(key) for key in WAIT_KEYS}}


async def decisions(request: Request) -> Response:
    """``GET /v2/decisions``：第二版形状，每项带五个新键。"""
    lines_of(request)
    state = mock_of(request)
    pending = state.data["queries"]["governance.pending_decisions"]["decisions"]
    return _ok({"decisions": [_with_wait(state, d) for d in pending]})


async def decide(request: Request) -> Response:
    """``POST /v2/decisions/{id}``：照第一版拍板，再让引用这件的拟稿跟着变（批了发出、拒了丢掉），盯守撤下。"""
    lines = lines_of(request)
    response = await _mock_bus.decide(request)
    approved = (await request.json())["approved"]
    decision_id = request.path_params["decision_id"]
    state = mock_of(request)
    for draft in lines.drafts.values():
        if draft["decision_id"] == decision_id and draft["state"] == "pending":
            draft["state"] = "sent" if approved else "discarded"
            event = "outbound.Sent" if approved else "outbound.DraftDiscarded"
            emit(state, request, event, {"draft_id": draft["id"]})
    lines.watches[:] = [w for w in lines.watches if w["decision_id"] != decision_id]
    return response


async def overview(request: Request) -> Response:
    """``GET /v2/overview``：照第一版，「等我」里第二版判定的 ``due_at`` 取 ``wait_until``。"""
    lines = lines_of(request)
    body = json.loads(bytes((await _mock_talk.overview(request)).body))
    for item in body["waiting"]:
        wait_until = lines.extras.get(item.get("ref") or "", {}).get("wait_until")
        if item["kind"] == "decision" and wait_until:
            item["due_at"] = wait_until
    return _ok(body)


def _query(request: Request, name: str) -> dict[str, Any] | None:
    """本线的通用查询（外层键照各线的查询处理函数）；不是本线的交回 None。"""
    lines = lines_of(request)
    simple: dict[str, Callable[[], dict[str, Any]]] = {
        "silence.watches": lambda: {"watches": [
            w for w in lines.watches
            if request.query_params.get("state", "waiting") in ("all", w["state"])]},
        "grants.list": lambda: {"grants": list(lines.grants.values())},
        "outbound.drafts": lambda: {"drafts": list(lines.drafts.values())},
        "outbound.invitations": lambda: {"invitations": []},
        "inquiry.list": lambda: {"inquiries": list(lines.inquiries.values())},
        "memory.contradictions": lambda: contradictions_data(request),
        "memory.related": lambda: related_data(request),
        "memory.semantic_status": lambda: dict(lines.semantic),
    }
    handler = simple.get(name)
    return handler() if handler is not None else None


async def run_query(request: Request) -> Response:
    """``GET /v2/queries/{name}``：本线的查询在这里答，其余交第一版。"""
    data = _query(request, request.path_params["name"])
    if data is None:
        return await _mock_bus.run_query(request)
    return _ok({"data": data})


LINE_PATHS: tuple[tuple[str, str, Callable[[Request], Any]], ...] = (
    ("GET", "/v2/outbound/drafts", list_drafts),
    ("GET", "/v2/outbound/drafts/{draft_id}", get_draft),
    ("PUT", "/v2/outbound/drafts/{draft_id}", edit_draft),
    ("GET", "/v2/grants", list_grants),
    ("GET", "/v2/grants/{grant_id}", get_grant),
    ("POST", "/v2/grants/{grant_id}/confirm", confirm_grant),
    ("POST", "/v2/grants/{grant_id}/extend", extend_grant),
    ("DELETE", "/v2/grants/{grant_id}", revoke_grant),
    ("GET", "/v2/grants/{grant_id}/uses", grant_uses),
    ("GET", "/v2/silence/settings", get_silence),
    ("PUT", "/v2/silence/settings", put_silence),
    ("GET", "/v2/inquiries", list_inquiries),
    ("GET", "/v2/inquiries/{inquiry_id}", get_inquiry),
    ("GET", "/v2/workshop/consults/{consult_id}", get_consult),
    ("GET", "/v2/memory/related", related),
    ("GET", "/v2/memory/contradictions", contradictions),
    ("GET", "/v2/memory/semantic", semantic),
)
"""稿第 6 节验收 1 的 17 条路径（不含 N6 的推送）。"""

async def push_key(request: Request) -> Response:
    """``GET /v2/push/key``：假公钥（推送的真行为由 N6 的 ``push_behavior.cjs`` 测）。"""
    del request
    return _ok({"public_key": "BMock-public-key", "enabled": False})


async def push_subscriptions(request: Request) -> Response:
    """``GET /v2/push/subscriptions``：假服务里没有登记过的设备。"""
    del request
    return _ok({"subscriptions": []})


async def push_subscribe(request: Request) -> Response:
    """``POST /v2/push/subscriptions``：登记成功，交回固定的订阅号。"""
    del request
    return JSONResponse({"id": "psub_mock"}, status_code=201)


async def push_no_content(request: Request) -> Response:
    """``DELETE /v2/push/subscriptions/{id}``、``POST /v2/push/receipts``：204。"""
    del request
    return Response(status_code=204)


async def push_sw(request: Request) -> Response:
    """``GET /v2/push/sw.js``：空的 Service Worker（真文件由 N6 的测试核）。"""
    del request
    return Response("", media_type="text/javascript", headers={"Service-Worker-Allowed": "/"})


EXTRA_PATHS: tuple[tuple[str, str, Callable[[Request], Any]], ...] = (
    ("GET", "/v2/outbound/invitations", list_invitations),
    ("GET", "/v2/outbound/sent", list_sent),
    ("GET", "/v2/push/key", push_key),
    ("GET", "/v2/push/subscriptions", push_subscriptions),
    ("POST", "/v2/push/subscriptions", push_subscribe),
    ("DELETE", "/v2/push/subscriptions/{subscription_id}", push_no_content),
    ("POST", "/v2/push/receipts", push_no_content),
    ("GET", "/v2/push/sw.js", push_sw),
)
"""http-api.md 里页面不取、只为补齐文档路径的：N1 另两条只读列表、N6 的推送六条（合并 N6 后补）。"""


async def _off(request: Request) -> Response:
    """第二版关着：新路径一律 404。"""
    raise MockError(404, "not_found", "the second version is off")


def _routes_v2() -> list[BaseRoute]:
    """第二版模式的全部路由。"""
    own = [Route(path, endpoint, methods=[method])
           for method, path, endpoint in (*LINE_PATHS, *EXTRA_PATHS)]
    return [
        *own,
        Route("/v2/commands/{name}", run_command, methods=["POST"]),
        Route("/v2/queries/{name}", run_query, methods=["GET"]),
        Route("/v2/decisions", decisions, methods=["GET"]),
        Route("/v2/decisions/{decision_id}", decide, methods=["POST"]),
        Route("/v2/overview", overview, methods=["GET"]),
    ]


def extra_routes(mode: str = "v2") -> Callable[[MockState], Sequence[BaseRoute]]:
    """给 ``create_app(extra_routes=...)`` 的挂载钩子（见文件头）。"""
    if mode not in MODES:
        raise ValueError(f"mode must be one of {MODES}")

    def mount(state: MockState) -> Sequence[BaseRoute]:
        """第二版摆好状态并交回路由；第一版只交回 404 路由。"""
        if mode == "v1":
            return [Route(path, _off, methods=[method])
                    for method, path, _ in (*LINE_PATHS, *EXTRA_PATHS)]
        install(state, build_lines())
        return _routes_v2()

    return mount
