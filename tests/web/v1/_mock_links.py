"""假服务：连接（连上、断开、选正本）与管家记了什么（看、改、忘）。"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from starlette.responses import JSONResponse, RedirectResponse, Response
from starlette.routing import Route

from tests.web.v1._mock_state import MockError, command_result, json_object, mock_of

if TYPE_CHECKING:
    from starlette.requests import Request

    from tests.web.v1._mock_state import MockState

REDIRECT_PROVIDERS = frozenset({"google", "feishu"})
"""要跳到第三方授权的连接。"""

SEARCH_PROVIDERS = frozenset({"search-model", "search-key"})
"""不跳转、当场连上的搜索连接。"""

PRIMARY_KINDS = frozenset({"calendar", "todos", "contacts"})
MEMORY_STATES = frozenset({"verified", "retracted"})

CAPABILITIES: dict[str, tuple[list[str], list[str]]] = {
    "google": (["calendar", "contacts", "email"], ["calendar.write"]),
    "feishu": (["calendar", "todos"], ["todos.write"]),
    "search-model": (["web"], []),
    "search-key": (["web"], []),
}


def _connections(state: MockState) -> list[dict[str, Any]]:
    """连接列表（可改）。"""
    items: list[dict[str, Any]] = state.data["connections"]["connections"]
    return items


def _add_connection(state: MockState, provider: str, account: str) -> dict[str, Any]:
    """加一条连接。"""
    can_read, can_do = CAPABILITIES[provider]
    connection = {"id": state.next_id("conn"), "provider": provider, "account": account,
                  "state": "active", "can_read": list(can_read), "can_do": list(can_do)}
    _connections(state).append(connection)
    return connection


async def list_connections(request: Request) -> Response:
    """全部连接、各类正本与搜索方式。"""
    state = mock_of(request)
    state.me(request)
    return JSONResponse(state.data["connections"])


async def start_connection(request: Request) -> Response:
    """开始连接：Google、飞书给跳转地址；搜索两种当场连上；其余 404。"""
    state = mock_of(request)
    me = state.me(request)
    provider = request.path_params["provider"]
    if provider in REDIRECT_PROVIDERS:
        return JSONResponse({"redirect_url": f"/v2/connections/{provider}/callback"
                                             f"?state={state.next_id('st')}"})
    if provider not in SEARCH_PROVIDERS:
        raise MockError(404, "not_found", f"unknown provider {provider}")
    account = "model" if provider == "search-model" else "key"
    if provider == "search-key":
        body = await json_object(request)
        if not isinstance(body.get("api_key"), str) or not body["api_key"]:
            raise MockError(422, "key_required", "api_key is required")
        account = str(body.get("service") or "search")
    connection = _add_connection(state, provider, f"{account} · {me['email']}")
    state.data["connections"]["search"] = {"mode": provider.removeprefix("search-"),
                                           "enabled": True}
    return JSONResponse({"connection": connection})


async def connection_callback(request: Request) -> Response:
    """第三方授权回来：连上，302 到「我 · 连接」。"""
    state = mock_of(request)
    me = state.me(request)
    provider = request.path_params["provider"]
    if provider not in REDIRECT_PROVIDERS:
        raise MockError(404, "not_found", f"unknown provider {provider}")
    _add_connection(state, provider, me["email"])
    return RedirectResponse("/me/connections", status_code=302)


async def delete_connection(request: Request) -> Response:
    """断开：没有 404；带撤回（重新接上）。"""
    state = mock_of(request)
    state.me(request)
    items = _connections(state)
    connection_id = request.path_params["connection_id"]
    match = next((c for c in items if c["id"] == connection_id), None)
    if match is None:
        raise MockError(404, "not_found", f"connection {connection_id} not found")
    index = items.index(match)
    items.remove(match)
    undo = state.new_undo(f"disconnect {match['provider']}", lambda: items.insert(index, match))
    return JSONResponse(command_result(True, {"connection_id": connection_id}, undo=undo))


async def put_primary(request: Request) -> Response:
    """选某一类的正本：``connection_id`` 为 null 表示用玄圃自己的；不认识的 422。"""
    state = mock_of(request)
    state.me(request)
    body = await json_object(request)
    kind, connection_id = body.get("kind"), body.get("connection_id")
    if kind not in PRIMARY_KINDS:
        raise MockError(422, "invalid_primary", "kind must be calendar, todos or contacts")
    if connection_id is not None and connection_id not in {c["id"] for c in _connections(state)}:
        raise MockError(422, "invalid_primary", "unknown connection")
    primary = state.data["connections"]["primary"]
    old = primary[kind]
    primary[kind] = connection_id
    undo = state.new_undo(f"primary {kind}", lambda: primary.__setitem__(kind, old))
    return JSONResponse(command_result(True, {"kind": kind, "connection_id": connection_id},
                                       undo=undo))


def _assertion(state: MockState, assertion_id: str) -> dict[str, Any]:
    """按编号找一条记忆；没有 404。"""
    for item in state.data["memory"]["assertions"]:
        if item["id"] == assertion_id:
            found: dict[str, Any] = item
            return found
    raise MockError(404, "not_found", f"assertion {assertion_id} not found")


async def list_memory(request: Request) -> Response:
    """记了什么：``subject`` 精确筛，``q`` 在主语、谓词、值里找子串。"""
    state = mock_of(request)
    state.me(request)
    rows = state.data["memory"]["assertions"]
    subject = request.query_params.get("subject")
    if subject:
        rows = [row for row in rows if row["subject"] == subject]
    query = request.query_params.get("q", "").strip().lower()
    if query:
        rows = [row for row in rows if query in
                f"{row['subject']} {row['predicate']} {row['value']}".lower()]
    return JSONResponse({"assertions": rows})


async def patch_memory(request: Request) -> Response:
    """改值，或标成核实过 / 收回；两样只能给一样，带撤回。"""
    state = mock_of(request)
    state.me(request)
    item = _assertion(state, request.path_params["assertion_id"])
    body = await json_object(request)
    if set(body) == {"value"} and isinstance(body["value"], str) and body["value"].strip():
        key = "value"
    elif set(body) == {"state"} and body["state"] in MEMORY_STATES:
        key = "state"
    else:
        raise MockError(422, "invalid_memory", "send {value} or {state: verified|retracted}")
    old = item[key]
    item[key] = body[key]
    undo = state.new_undo(f"memory {item['id']}", lambda: item.__setitem__(key, old))
    return JSONResponse(command_result(True, dict(item), undo=undo))


async def delete_memory(request: Request) -> Response:
    """忘掉一条：有意不可撤回。"""
    state = mock_of(request)
    state.me(request)
    item = _assertion(state, request.path_params["assertion_id"])
    state.data["memory"]["assertions"].remove(item)
    return JSONResponse(command_result(True, {"id": item["id"]}))


def routes() -> list[Route]:
    """这一组的路由。"""
    return [
        Route("/v2/connections", list_connections, methods=["GET"]),
        Route("/v2/connections/primary", put_primary, methods=["PUT"]),
        Route("/v2/connections/{provider}/start", start_connection, methods=["POST"]),
        Route("/v2/connections/{provider}/callback", connection_callback, methods=["GET"]),
        Route("/v2/connections/{connection_id}", delete_connection, methods=["DELETE"]),
        Route("/v2/memory", list_memory, methods=["GET"]),
        Route("/v2/memory/{assertion_id}", patch_memory, methods=["PATCH"]),
        Route("/v2/memory/{assertion_id}", delete_memory, methods=["DELETE"]),
    ]
