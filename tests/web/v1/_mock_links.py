"""假服务：连接（连上、断开、选正本、联网搜索）与管家记了什么（看、改、忘）。

形状照真服务 ``server/api/v2/connections.py``、``server/api/v2/memory.py``（文档 http-api.md 的「连接」「管家记了什么」）。
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any
from urllib.parse import urlencode

from starlette.responses import JSONResponse, RedirectResponse, Response
from starlette.routing import Route

from tests.web.v1._mock_state import MockError, command_result, json_object, mock_of

if TYPE_CHECKING:
    from starlette.requests import Request

    from tests.web.v1._mock_state import MockState

OAUTH_PROVIDERS = frozenset({"google", "feishu"})
"""要跳到第三方授权的连接。"""

NONCE_COOKIE = "xp_conn_nonce"
COOKIE_PATH = "/v2/connections"
RETURN_PATH = "/more/connections"
PRIMARY_KINDS = ("calendar", "todo", "contact")
MEMORY_STATES = frozenset({"verified", "retracted"})
MEMORY_LIMIT_MAX = 200
VALUE_MAX = 2000

DEFAULT_CAPABILITIES: dict[str, list[tuple[str, str]]] = {
    "google": [("calendar", "self_only"), ("contact", "none"), ("mail", "none")],
    "feishu": [("calendar", "none"), ("todo", "self_only"), ("message", "none")],
}
"""授权后默认打开的能力与写的范围。"""

NOTICES = {"feishu": "remove Xuanpu's authorization in Feishu yourself"}
"""对方没有撤销接口时提醒主人自己去移除。"""


async def _optional_body(request: Request) -> dict[str, Any]:
    """请求体可省：没有体按空对象算。"""
    if not await request.body():
        return {}
    return await json_object(request)


def _overview(state: MockState) -> dict[str, Any]:
    """连接总览（可改的那份）。"""
    overview: dict[str, Any] = state.data["connections"]
    return overview


def _find(state: MockState, connection_id: str) -> dict[str, Any]:
    """按 id 找连接；没有 404。"""
    for item in _overview(state)["connections"]:
        if item["id"] == connection_id:
            found: dict[str, Any] = item
            return found
    raise MockError(404, "not_found", f"connection {connection_id} not found")


async def list_connections(request: Request) -> Response:
    """总览：连接与能力、各类正本、搜索设置（不含任何密钥）。"""
    state = mock_of(request)
    state.me(request)
    return JSONResponse(_overview(state))


def _search_view(state: MockState) -> dict[str, Any]:
    """搜索设置：开不开、哪一家、搜索密钥连接的 id。"""
    view: dict[str, Any] = _overview(state)["search"]
    return view


def set_search(state: MockState, provider: str, payload: dict[str, Any]) -> dict[str, Any]:
    """切换搜索（``search-key`` 要 API 密钥，只留连接、不留密钥）；交回带撤回的 ``CommandResult``。"""
    overview = _overview(state)
    if provider == "search-key":
        if set(payload) != {"api_key"} or not isinstance(payload["api_key"], str) \
                or not payload["api_key"]:
            raise MockError(400, "invalid_request", "body must be {api_key: non-empty string}")
        old_key = next((c for c in overview["connections"] if c["provider"] == "search-key"), None)
        if old_key is None:
            old_key = {"id": state.next_id("conn"), "provider": "search-key", "account": "search",
                       "status": "active", "connected_at": state.clock.stamp(),
                       "last_ok_at": None, "capabilities": [
                           {"kind": "search", "reads": True, "writes": "none", "enabled": True,
                            "granted": True}]}
            overview["connections"].append(old_key)
        key_id = old_key["id"]
    else:
        if payload:
            raise MockError(400, "invalid_request", "search-model takes no fields")
        key_id = overview["search"]["key_connection_id"]
    old = dict(overview["search"])
    overview["search"] = {"enabled": True, "provider": provider, "key_connection_id": key_id}
    undo = state.new_undo("web search", lambda: overview.__setitem__("search", old))
    return command_result(True, dict(overview["search"]), undo=undo)


async def start_connection(request: Request) -> Response:
    """开始连一家：Google、飞书回 ``data.authorize_url`` 并写 nonce cookie；搜索两家当场生效；其余 404。"""
    state = mock_of(request)
    state.me(request)
    provider = request.path_params["provider"]
    payload = await _optional_body(request)
    if provider in ("search-model", "search-key"):
        return JSONResponse(set_search(state, provider, payload))
    if provider not in OAUTH_PROVIDERS:
        raise MockError(404, "not_found", f"unknown provider {provider}")
    if set(payload) - {"capabilities"}:
        raise MockError(400, "invalid_request", "only capabilities is accepted")
    attempt = state.next_id("cst")
    nonce = state.next_id("nonce")
    state.oauth[attempt] = {"kind": "connection", "provider": provider, "nonce": nonce}
    url = f"/v2/connections/{provider}/callback?" + urlencode({"code": "mock", "state": attempt})
    response = JSONResponse(command_result(True, {"authorize_url": url}))
    response.set_cookie(NONCE_COOKIE, nonce, httponly=True, samesite="lax", path=COOKIE_PATH)
    return response


def _connect(state: MockState, provider: str, account: str) -> dict[str, str]:
    """授权回来：加一条连接，交回跳回界面的查询串（同类已有别家当正本时问以哪家为准）。"""
    overview = _overview(state)
    now = state.clock.stamp()
    connection_id = state.next_id("conn")
    pairs = DEFAULT_CAPABILITIES[provider]
    overview["connections"].append({
        "id": connection_id, "provider": provider, "account": account, "status": "active",
        "connected_at": now, "last_ok_at": now,
        "capabilities": [{"kind": kind, "reads": True, "writes": writes, "enabled": True,
                          "granted": True} for kind, writes in pairs]})
    kinds = {kind for kind, _ in pairs}
    ask = [kind for kind in PRIMARY_KINDS if kind in kinds and overview["primary"][kind]]
    query = {"status": "connected", "connection": connection_id}
    if ask:
        query["ask_primary"] = ",".join(ask)
    return query


def _callback_query(state: MockState, request: Request, provider: str) -> dict[str, str]:
    """回调要办的事，交回跳回界面的查询串。"""
    params = request.query_params
    attempt = state.oauth.pop(params.get("state", ""), None)
    error = params.get("error")
    if error is not None:
        reason = "admin_approval" if "admin" in error else (
            "denied" if error == "access_denied" else "failed")
        return {"status": "error", "reason": reason}
    if not params.get("code") or not params.get("state"):
        return {"status": "error", "reason": "failed"}
    if attempt is None or attempt.get("provider") != provider \
            or attempt.get("nonce") != request.cookies.get(NONCE_COOKIE):
        return {"status": "error", "reason": "expired"}
    return _connect(state, provider, state.me(request)["email"])


async def connection_callback(request: Request) -> Response:
    """对方授权后跳回：一律 303 到 ``/more/connections?status=…``，清掉 nonce cookie。"""
    state = mock_of(request)
    state.me(request)
    provider = request.path_params["provider"]
    if provider not in OAUTH_PROVIDERS:
        raise MockError(404, "not_found", f"{provider} has no callback")
    query = _callback_query(state, request, provider)
    response = RedirectResponse(f"{RETURN_PATH}?{urlencode(query)}", status_code=303)
    response.delete_cookie(NONCE_COOKIE, path=COOKIE_PATH, httponly=True, samesite="lax")
    return response


async def delete_connection(request: Request) -> Response:
    """断开：Google 撤销对方授权；飞书不能撤销，给 ``notice``；不能撤回。"""
    state = mock_of(request)
    state.me(request)
    overview = _overview(state)
    match = _find(state, request.path_params["connection_id"])
    overview["connections"].remove(match)
    for kind in PRIMARY_KINDS:
        if overview["primary"][kind] == match["id"]:
            overview["primary"][kind] = None
    if overview["search"]["key_connection_id"] == match["id"]:
        overview["search"] = {"enabled": False, "provider": "search-model",
                              "key_connection_id": None}
    data: dict[str, Any] = {"provider": match["provider"], "revoked": match["provider"] == "google"}
    if match["provider"] in NOTICES:
        data["notice"] = NOTICES[match["provider"]]
    return JSONResponse(command_result(True, data))


async def put_primary(request: Request) -> Response:
    """定某一类以哪个连接为准：两个字段都必填（null 用玄圃自己的）；连接不是自己的 404。"""
    state = mock_of(request)
    state.me(request)
    body = await json_object(request)
    if set(body) != {"kind", "connection_id"} or body["kind"] not in PRIMARY_KINDS \
            or not (body["connection_id"] is None or isinstance(body["connection_id"], str)):
        raise MockError(400, "invalid_request",
                        "body must be {kind: calendar|todo|contact, connection_id: id|null}")
    kind, connection_id = body["kind"], body["connection_id"]
    if connection_id is not None:
        _find(state, connection_id)
    primary = _overview(state)["primary"]
    previous = primary[kind]
    primary[kind] = connection_id
    undo = state.new_undo(f"primary {kind}", lambda: primary.__setitem__(kind, previous))
    return JSONResponse(command_result(
        True, {"kind": kind, "connection_id": connection_id, "previous": previous}, undo=undo))


def _assertion(state: MockState, assertion_id: str) -> dict[str, Any]:
    """按 id 找一条记忆；没有 404。"""
    for item in state.data["memory"]["assertions"]:
        if item["id"] == assertion_id:
            found: dict[str, Any] = item
            return found
    raise MockError(404, "not_found", f"assertion {assertion_id} not found")


def _memory_limit(raw: str | None) -> int:
    """``limit``：1 到 200，缺省 20；不合法 400。"""
    if raw is None:
        return 20
    if not raw.isdigit() or not 1 <= int(raw) <= MEMORY_LIMIT_MAX:
        raise MockError(400, "invalid_request", "limit must be 1..200")
    return int(raw)


async def list_memory(request: Request) -> Response:
    """找断言：``subject`` 精确筛，``q`` 在值、谓词文字、主语里找子串；默认只给在用的。"""
    state = mock_of(request)
    state.me(request)
    params = request.query_params
    limit = _memory_limit(params.get("limit"))
    rows = state.data["memory"]["assertions"]
    if params.get("include_inactive") != "true":
        rows = [row for row in rows if row["state"] == "active"]
    if params.get("subject"):
        rows = [row for row in rows if row["subject"] == params["subject"]]
    if "q" in params:
        query = params["q"].strip().lower()
        if not query:
            raise MockError(400, "invalid_request", "q must not be blank")
        rows = [row for row in rows if query in
                f"{row['subject']} {row['predicate_text']} {row['value']}".lower()]
    return JSONResponse({"assertions": rows[:limit]})


def _patch_change(state: MockState, body: dict[str, Any]) -> tuple[dict[str, Any], str] | None:
    """请求体对应的改动（字段 → 新值）与摘要；新值超长交回 None（命令没办成）。"""
    if "value" in body:
        if len(body["value"]) > VALUE_MAX:
            return None
        return {"value": body["value"], "revision_id": state.next_id("rev"),
                "provenance": "owner_said", "recorded_at": state.clock.stamp()}, "correct"
    if body["state"] == "verified":
        return {"provenance": "verified"}, "confirm"
    return {"state": "retracted"}, "retract"


async def patch_memory(request: Request) -> Response:
    """改正、证实或撤回：请求体 ``{value}`` 与 ``{state}`` 只能给一个，否则 400；都带撤回。"""
    state = mock_of(request)
    state.me(request)
    item = _assertion(state, request.path_params["assertion_id"])
    body = await json_object(request)
    valid_value = set(body) == {"value"} and isinstance(body["value"], str)
    valid_state = set(body) == {"state"} and body["state"] in MEMORY_STATES
    if not (valid_value or valid_state):
        raise MockError(400, "invalid_request",
                        "send exactly one of {value} or {state: verified|retracted}")
    change = _patch_change(state, body)
    if change is None:
        return JSONResponse(command_result(False, {}, reason="the value is too long"))
    fields, verb = change
    old = {key: item[key] for key in fields}
    item.update(fields)
    undo = state.new_undo(f"memory {verb} {item['id']}", lambda: item.update(old))
    return JSONResponse(command_result(True, dict(item), undo=undo))


async def delete_memory(request: Request) -> Response:
    """忘掉一条：删干净，不能撤回。"""
    state = mock_of(request)
    state.me(request)
    item = _assertion(state, request.path_params["assertion_id"])
    state.data["memory"]["assertions"].remove(item)
    return JSONResponse(command_result(True, {"assertion_id": item["id"], "forgotten": True}))


async def reorganize_plan(request: Request) -> Response:
    """信息重新整理预览假接口。"""
    state = mock_of(request)
    state.me(request)
    return JSONResponse({"summary": "当前没有需要整理的条目。", "actions": []})


async def reorganize_apply(request: Request) -> Response:
    """信息重新整理执行假接口。"""
    state = mock_of(request)
    state.me(request)
    return JSONResponse({"applied": [], "failed": [], "undo_ids": []})


def routes() -> list[Route]:
    """这一组的路由。"""
    return [
        Route("/v2/connections", list_connections, methods=["GET"]),
        Route("/v2/connections/primary", put_primary, methods=["PUT"]),
        Route("/v2/connections/{provider}/start", start_connection, methods=["POST"]),
        Route("/v2/connections/{provider}/callback", connection_callback, methods=["GET"]),
        Route("/v2/connections/{connection_id}", delete_connection, methods=["DELETE"]),
        Route("/v2/memory/reorganize/plan", reorganize_plan, methods=["POST"]),
        Route("/v2/memory/reorganize/apply", reorganize_apply, methods=["POST"]),
        Route("/v2/memory", list_memory, methods=["GET"]),
        Route("/v2/memory/{assertion_id}", patch_memory, methods=["PATCH"]),
        Route("/v2/memory/{assertion_id}", delete_memory, methods=["DELETE"]),
    ]
