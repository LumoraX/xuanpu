"""假服务：命令总线（表单、命令、查询）、等我定、留痕、撤回。

命令只认 ``forms.*.json`` 里登记过的；不认识具体命令的含义，只按几条通用规则办：

- 命令名含 ``outward``：停在门前，回 ``ok=false`` 与 ``decision_id``，并推 ``DecisionRequested``；
- ``*.forget`` 与 ``governance.*``：不带撤回句柄；
- 动词以 ``create`` / ``add`` 开头且表单有列表查询：把入参作为一项加进那个查询的列表，撤回时拿掉；
- 其余：``ok=true`` 带撤回句柄。少数命令（撤回、拍板、恢复魂、通知设置、联网搜索）改对应的状态。
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from starlette.datastructures import UploadFile
from starlette.responses import JSONResponse, Response
from starlette.routing import Route

from tests.web.v1 import _mock_links as links
from tests.web.v1._mock_state import MockError, command_result, json_object, mock_of

if TYPE_CHECKING:
    from starlette.requests import Request

    from tests.web.v1._mock_state import MockState

RECORD_PAGE_MAX = 200


def find_form(state: MockState, name: str) -> dict[str, Any]:
    """按命令名找中文那份表单（结构两种语言一样）；没登记 404。"""
    for form in state.data["forms.zh"]["forms"]:
        if form["command"] == name:
            return dict(form)
    raise MockError(404, "command_not_found", f"command {name} is not registered")


async def _payload(request: Request, form: dict[str, Any]) -> dict[str, Any]:
    """读入参：表单有文件字段时收 multipart（文件存进内存），否则读 JSON。"""
    if not request.headers.get("content-type", "").startswith("multipart/form-data"):
        return await json_object(request)
    if not any(field["kind"] == "file" for field in form["fields"]):
        raise MockError(400, "invalid_request", "this command does not take files")
    state = mock_of(request)
    payload: dict[str, Any] = {}
    async with request.form() as data:
        for key, value in data.multi_items():
            if isinstance(value, UploadFile):
                content = await value.read()
                file_id = state.next_id("file")
                name = value.filename or file_id
                content_type = value.content_type or "application/octet-stream"
                state.files[file_id] = {"name": name, "versions": {"1": content},
                                        "content_type": content_type}
                payload[key] = {"id": file_id, "name": name, "size": len(content)}
            else:
                payload[key] = value
    return payload


def _check(form: dict[str, Any], payload: dict[str, Any]) -> None:
    """按表单校验：必填不能空，选项要在列表里，不认识的字段不收；不合格 422。"""
    fields = {field["name"]: field for field in form["fields"]}
    extra = set(payload) - set(fields)
    if extra:
        raise MockError(422, "invalid_input", f"unknown fields {sorted(extra)}")
    for name, field in fields.items():
        value = payload.get(name)
        if field["required"] and value in (None, "", []):
            raise MockError(422, "invalid_input", f"{name} is required")
        if value in (None, "") or not field["options"]:
            continue
        chosen = value if isinstance(value, list) else [value]
        if any(item not in field["options"] for item in chosen):
            raise MockError(422, "invalid_input", f"{name} has an unknown option")


def _list_of(state: MockState, query: str | None) -> list[dict[str, Any]] | None:
    """列表查询结果里唯一的那个数组；没有或不止一个时为 None。"""
    if query is None or query not in state.data["queries"]:
        return None
    arrays = [value for value in state.data["queries"][query].values() if isinstance(value, list)]
    return arrays[0] if len(arrays) == 1 else None


def _outward(state: MockState, request: Request, name: str, form: dict[str, Any]) -> dict[str, Any]:
    """对外的命令停在门前：登记一件等主人定的事。"""
    decision_id = state.next_id("dec")
    summary = form["title"]
    state.data["queries"]["governance.pending_decisions"]["decisions"].append({
        "decision_id": decision_id, "summary": summary, "created_at": state.clock.stamp(),
        "commission_id": None})
    state.emit("governance.DecisionRequested", {"decision_id": decision_id, "summary": summary,
                                                "commission_id": None},
               actor=("butler", "butler"), commission_id=None, locale=state.locale(request))
    state.record(name, f"等你定：{summary}", None)
    return command_result(False, {}, decision_id=decision_id, reason="waiting for your decision")


def resolve(state: MockState, request: Request, decision_id: str, approved: bool) -> dict[str, Any]:
    """对一件待定拍板：没有 404；定了就从「等我」里拿掉并推 ``DecisionMade``。"""
    pending = state.data["queries"]["governance.pending_decisions"]["decisions"]
    match = next((d for d in pending if d["decision_id"] == decision_id), None)
    if match is None:
        raise MockError(404, "decision_not_found", f"decision {decision_id} not found")
    pending.remove(match)
    resolution = "approved" if approved else "rejected"
    state.emit("governance.DecisionMade", {"decision_id": decision_id, "resolution": resolution},
               actor=("owner", state.me(request)["owner_id"]),
               commission_id=match["commission_id"], locale=state.locale(request))
    state.record("governance.resolve_decision", f"{resolution}: {match['summary']}", None)
    return command_result(True, {"decision_id": decision_id, "resolution": resolution})


def _special(state: MockState, request: Request, name: str,
             payload: dict[str, Any]) -> dict[str, Any] | None:
    """改具体状态的几条命令；别的交回 None 走通用规则。"""
    if name == "governance.undo":
        return state.run_undo(str(payload["undo_id"]))
    if name == "governance.resolve_decision":
        approved = payload["approved"] in (True, "true", "on", "1")
        return resolve(state, request, str(payload["decision_id"]), approved)
    if name == "steward.reset_soul":
        old = dict(state.data["soul"])
        state.data["soul"] = {**state.data["soul_default"], "version": old["version"] + 1}
        undo = state.new_undo("reset soul", lambda: state.data.__setitem__("soul", old))
        return command_result(True, dict(state.data["soul"]), undo=undo)
    if name == "notify.update_settings":
        settings = state.data["notifications"]["settings"]
        old = dict(settings)
        settings.update({k: v for k, v in payload.items() if v not in (None, "")})
        undo = state.new_undo("notification settings", lambda: settings.update(old))
        return command_result(True, dict(settings), undo=undo)
    if name == "connections.set_search":
        return _set_search(state, payload)
    return None


def _set_search(state: MockState, payload: dict[str, Any]) -> dict[str, Any]:
    """``connections.set_search``：切到哪一家（``search-key`` 要密钥）并开关，与 ``POST …/start`` 同一份状态。"""
    provider = payload.get("provider") or "search-model"
    fields = {"api_key": payload["api_key"]} if provider == "search-key" else {}
    if provider == "search-key" and not payload.get("api_key"):
        return command_result(False, {}, reason="search-key needs an API key")
    result = links.set_search(state, provider, fields)
    enabled = payload["enabled"] in (True, "true", "on", "1")
    state.data["connections"]["search"]["enabled"] = enabled
    result["data"]["enabled"] = enabled
    return result


def dispatch(state: MockState, request: Request, name: str, form: dict[str, Any],
             payload: dict[str, Any]) -> dict[str, Any]:
    """执行一条命令，交回 ``CommandResult``；每条成功的命令都记留痕。"""
    if "outward" in name:
        return _outward(state, request, name, form)
    special = _special(state, request, name, payload)
    if special is not None:
        return special
    verb = name.rsplit(".", 1)[1]
    data: dict[str, Any] = {k: v for k, v in payload.items()
                            if not any(f["name"] == k and f["kind"] == "secret"
                                       for f in form["fields"])}
    data["id"] = state.next_id("item")
    if name.endswith(".forget") or name.startswith("governance."):
        state.record(name, form["title"], None)
        return command_result(True, data)
    items = _list_of(state, form["list_query"]) if verb.startswith(("create", "add")) else None
    revert = None
    if items is not None:
        item = {**data, "created_at": state.clock.stamp()}
        items.insert(0, item)
        revert = lambda: items.remove(item)  # noqa: E731 -- 撤回时拿掉这一项
    undo = state.new_undo(form["title"], revert)
    state.record(name, form["title"], undo["undo_id"])
    return command_result(True, data, undo=undo)


async def list_forms(request: Request) -> Response:
    """表单：按 ``locale``（zh / en，也认 zh-CN 之类）回一份；其余 400。"""
    state = mock_of(request)
    state.me(request)
    primary = request.query_params.get("locale", "zh").replace("_", "-").split("-", 1)[0].lower()
    if primary not in ("zh", "en"):
        raise MockError(400, "invalid_request", "locale must be zh or en")
    return JSONResponse(state.data[f"forms.{primary}"])


async def run_command(request: Request) -> Response:
    """执行一条命令；``Idempotency-Key`` 只收不去重（与真服务一样）。"""
    state = mock_of(request)
    state.me(request)
    name = request.path_params["name"]
    form = find_form(state, name)
    payload = await _payload(request, form)
    _check(form, payload)
    return JSONResponse(dispatch(state, request, name, form, payload))


def query_data(state: MockState, name: str) -> Any:
    """一条查询的结果：治理与连接现算，其余取夹具；没登记 404。"""
    queries = state.data["queries"]
    if name == "governance.undoables":
        return {"undoables": state.undoables()}
    if name == "connections.list":
        return state.data["connections"]
    if name not in queries:
        raise MockError(404, "query_not_found", f"query {name} is not registered")
    return queries[name]


async def run_query(request: Request) -> Response:
    """执行一条查询（查询串在假服务里不起作用）。"""
    state = mock_of(request)
    state.me(request)
    return JSONResponse({"data": query_data(state, request.path_params["name"])})


async def decisions(request: Request) -> Response:
    """还在等主人定的事。"""
    state = mock_of(request)
    state.me(request)
    return JSONResponse(query_data(state, "governance.pending_decisions"))


async def decide(request: Request) -> Response:
    """拍板：体 ``{approved: bool}``，不是布尔 400。"""
    state = mock_of(request)
    state.me(request)
    body = await json_object(request)
    if not isinstance(body.get("approved"), bool) or set(body) != {"approved"}:
        raise MockError(400, "invalid_request", "body must be {approved: bool}")
    return JSONResponse(resolve(state, request, request.path_params["decision_id"],
                                body["approved"]))


async def records(request: Request) -> Response:
    """留痕新的在前翻页：``after`` 不认识 404，满一页才给 ``next_after``。"""
    state = mock_of(request)
    state.me(request)
    raw = request.query_params.get("limit", "50")
    if not raw.isdigit() or not 1 <= int(raw) <= RECORD_PAGE_MAX:
        raise MockError(400, "invalid_request", "limit must be 1..200")
    limit = int(raw)
    rows = state.data["queries"]["governance.records"]["records"]
    after = request.query_params.get("after")
    start = 0
    if after:
        index = next((i for i, r in enumerate(rows) if r["id"] == after), None)
        if index is None:
            raise MockError(404, "not_found", f"record {after} not found")
        start = index + 1
    page = rows[start:start + limit]
    next_after = page[-1]["id"] if len(page) == limit else None
    return JSONResponse({"records": page, "next_after": next_after})


async def undo(request: Request) -> Response:
    """撤回：没有 404，过期 409。"""
    state = mock_of(request)
    state.me(request)
    return JSONResponse(state.run_undo(request.path_params["undo_id"]))


def routes() -> list[Route]:
    """这一组的路由。"""
    return [
        Route("/v2/forms", list_forms, methods=["GET"]),
        Route("/v2/commands/{name}", run_command, methods=["POST"]),
        Route("/v2/queries/{name}", run_query, methods=["GET"]),
        Route("/v2/decisions", decisions, methods=["GET"]),
        Route("/v2/decisions/{decision_id}", decide, methods=["POST"]),
        Route("/v2/records", records, methods=["GET"]),
        Route("/v2/undo/{undo_id}", undo, methods=["POST"]),
    ]
