"""假服务：「我」里的设置——魂、管家名字、用量与上限、模型密钥、通知设置，以及文件与成果。

模型密钥只留提示（``sk-…末四位``），原文不进任何状态与响应。
"""

from __future__ import annotations

import copy
import re
from decimal import Decimal, InvalidOperation
from typing import TYPE_CHECKING, Any
from urllib.parse import quote, urlsplit

from starlette.responses import JSONResponse, Response
from starlette.routing import Route

from server.api.v2.workshop import served_type
from tests.web.v1._mock_state import MockError, json_object, mock_of

if TYPE_CHECKING:
    from starlette.requests import Request

    from tests.web.v1._mock_state import MockState

MONTH = re.compile(r"^\d{4}-(0[1-9]|1[0-2])$")
CLOCK = re.compile(r"^([01]\d|2[0-3]):[0-5]\d$")
DAILY_LIMIT_MAX = 20
LIMIT_MAX = 200
OUTWARD_MODES = ("owner_confirmed_as_owner;grant_as_butler", "always_as_owner", "always_as_butler")
DEFAULT_MODELS = {"fast": "gpt-4.1-mini", "balanced": "gpt-4.1", "deep": "o3"}


def _undo_of(request: Request, summary: str, key: str, old: Any) -> dict[str, str]:
    """登记一个把 ``data[key]`` 恢复成 ``old`` 的撤回句柄。"""
    state = mock_of(request)
    return state.new_undo(summary, lambda: state.data.__setitem__(key, old))


async def get_soul(request: Request) -> Response:
    """当前的魂。"""
    state = mock_of(request)
    state.me(request)
    return JSONResponse(state.data["soul"])


async def put_soul(request: Request) -> Response:
    """改魂：文字不能空；版本加一，带撤回。"""
    state = mock_of(request)
    state.me(request)
    text = (await json_object(request)).get("text")
    if not isinstance(text, str) or not text.strip():
        raise MockError(422, "invalid_soul", "text is required")
    old = state.data["soul"]
    state.data["soul"] = {"text": text, "version": old["version"] + 1, "is_default": False}
    undo = _undo_of(request, "soul", "soul", old)
    return JSONResponse({**state.data["soul"], "undo": undo})


async def get_profile(request: Request) -> Response:
    """管家的名字与对外名义。"""
    state = mock_of(request)
    state.me(request)
    return JSONResponse(state.data["profile"])


async def put_profile(request: Request) -> Response:
    """改名字与对外名义。

    照主干（``server/api/v2/conversation.py``）：``{name?, outward_mode?}`` 至少一项、多余字段 400，
    交回改后的资料加 ``undo``（每项一个撤回句柄）；对话里的「改名字提议」卡走这条。
    「我 · 名字」页（L12）仍发旧的 ``{name, public_name}``，这里照旧收下——那是待理顺的契约漂移。
    """
    state = mock_of(request)
    state.me(request)
    body = await json_object(request)
    if "public_name" in body:
        return _put_legacy_profile(state, body)
    if not body or set(body) - {"name", "outward_mode"}:
        raise MockError(400, "invalid_request", "name and/or outward_mode only")
    name, mode = body.get("name"), body.get("outward_mode")
    if name is not None and (not isinstance(name, str) or not 1 <= len(name.strip()) <= 20):
        raise MockError(400, "invalid_request", "name must be 1-20 characters")
    if mode is not None and mode not in OUTWARD_MODES:
        raise MockError(400, "invalid_request", "unknown outward_mode")
    undo = []
    for key, value in (("name", name), ("outward_mode", mode)):
        if value is None:
            continue
        old = state.data["profile"].get(key)
        state.data["profile"][key] = value
        undo.append(state.new_undo(f"profile {key}",
                                   lambda k=key, v=old: state.data["profile"].__setitem__(k, v)))
    return JSONResponse({**state.data["profile"], "undo": undo})


def _put_legacy_profile(state: MockState, body: dict[str, Any]) -> Response:
    """L12「我 · 名字」页的旧形状：两样都要非空字符串。"""
    for key in ("name", "public_name"):
        if not isinstance(body.get(key), str) or not body[key].strip():
            raise MockError(422, "invalid_profile", f"{key} is required")
    state.data["profile"] = {"name": body["name"], "public_name": body["public_name"]}
    return JSONResponse(state.data["profile"])


def _zero_month(base: dict[str, Any], month: str) -> dict[str, Any]:
    """没有用量的月份：形状同夹具，数都是零。"""
    empty = {"input_tokens": 0, "output_tokens": 0, "calls": 0, "cost_estimate": "0"}
    return {**base, "month": month, "state": "normal", "totals": dict(empty),
            "by_purpose": {key: dict(empty) for key in base["by_purpose"]},
            "search": {"calls": 0, "cost_estimate": "0"}, "by_day": [], "priced": True}


async def get_usage(request: Request) -> Response:
    """一个月的用量；月份格式不对 400。"""
    state = mock_of(request)
    state.me(request)
    usage = state.data["usage"]
    month = request.query_params.get("month") or usage["month"]
    if not MONTH.fullmatch(month):
        raise MockError(400, "invalid_request", "month must be YYYY-MM")
    return JSONResponse(usage if month == usage["month"] else _zero_month(usage, month))


def _decimal(value: Any, name: str) -> Decimal:
    """把数字（或数字字符串）转成 Decimal；不是数字 400（真服务由请求体模型拒收）。"""
    if isinstance(value, bool):
        raise MockError(400, "invalid_request", f"{name} must be a number")
    try:
        return Decimal(str(value))
    except InvalidOperation as exc:
        raise MockError(400, "invalid_request", f"{name} must be a number") from exc


def _cap(body: dict[str, Any], old: dict[str, Any] | None) -> dict[str, Any] | None:
    """校验上限请求体，交回新上限（``amount`` 为 null 即去掉）；不合法 422。"""
    if "amount" not in body:
        raise MockError(400, "invalid_request", "amount is required; send null to remove")
    if set(body) - {"amount", "unit", "near_ratio"}:
        raise MockError(400, "invalid_request", "unknown fields")
    if body["amount"] is None:
        return None
    amount = _decimal(body["amount"], "amount")
    unit = body.get("unit", "usd")
    if unit not in ("usd", "tokens"):
        raise MockError(400, "invalid_request", "unit must be usd or tokens")
    ratio = _decimal(body.get("near_ratio", old["near_ratio"] if old else "0.8"), "near_ratio")
    if amount <= 0 or not Decimal(0) < ratio < Decimal(1):
        raise MockError(422, "invalid_cap", "amount must be > 0 and 0 < near_ratio < 1")
    return {"amount": format(amount, "f"), "unit": unit, "near_ratio": format(ratio, "f")}


async def put_cap(request: Request) -> Response:
    """设、改或去掉月上限，带撤回。"""
    state = mock_of(request)
    state.me(request)
    usage = state.data["usage"]
    old = copy.deepcopy(usage)
    usage["cap"] = _cap(await json_object(request), old["cap"])
    undo = _undo_of(request, "usage cap", "usage", old)
    # 与真服务（``usage.set_cap`` 的 ``_cap_data``）一致：去掉上限时 cap 是三个字段都为 null 的对象
    cap = usage["cap"] or {"amount": None, "unit": None, "near_ratio": None}
    return JSONResponse({"cap": cap, "undo": undo})


def _provider_info(body: dict[str, Any], api_key: str) -> dict[str, Any]:
    """由请求体造 ``ProviderInfo``（只留密钥提示）。"""
    provider = body["provider"]
    base_url = body.get("base_url")
    models = {**DEFAULT_MODELS, **{k: v for k, v in (body.get("models") or {}).items() if v}}
    return {"configured": True, "provider": provider,
            "display_name": "OpenAI" if provider == "openai" else "OpenAI compatible",
            "models": models, "supports_web_search": provider == "openai",
            "key_hint": f"sk-…{api_key[-4:]}",
            "base_url_host": urlsplit(base_url).hostname if base_url else None}


async def put_key(request: Request) -> Response:
    """设模型密钥：``sk-`` 开头且够长才算有效，否则 422 ``key_invalid``；响应不含密钥。"""
    state = mock_of(request)
    me = state.me(request)
    body = await json_object(request)
    if set(body) - {"provider", "api_key", "base_url", "models"} \
            or body.get("provider") not in ("openai", "openai_compatible"):
        raise MockError(400, "invalid_request", "invalid body")
    api_key = body.get("api_key")
    if api_key is None:
        api_key = state.data.get("provider_key")  # 不给密钥：沿用这次运行里存过的那把，没有就 key_required
    if not isinstance(api_key, str) or not api_key:
        raise MockError(422, "key_required", "api_key is required")
    base_url = body.get("base_url")
    if base_url is not None and not str(base_url).startswith(("https://", "http://")):
        raise MockError(422, "base_url_refused", "base_url must be an http(s) url")
    if not api_key.startswith("sk-") or len(api_key) < 12:
        raise MockError(422, "key_invalid", "the key was rejected by the provider")
    old_provider, old_flag = state.data["provider"], me["model_configured"]
    old_key = state.data.get("provider_key")
    state.data["provider"] = _provider_info(body, api_key)
    state.data["provider_key"] = api_key
    me["model_configured"] = True

    def revert() -> None:
        """撤回：恢复原来的配置与开关。"""
        state.data["provider"] = old_provider
        state.data["provider_key"] = old_key
        me["model_configured"] = old_flag

    undo = state.new_undo("model key", revert)
    return JSONResponse({**state.data["provider"], "undo": undo})


async def get_provider(request: Request) -> Response:
    """当前模型配置摘要。"""
    state = mock_of(request)
    state.me(request)
    return JSONResponse(state.data["provider"])


SETTING_KEYS = ("brief_time", "quiet_start", "quiet_end", "daily_limit", "email_enabled",
                "self_message_enabled")
"""主人能改的六项通知设置。"""


def _settings_view(state: MockState) -> dict[str, Any]:
    """设置的对外形状：六项设置，加发信与飞书可不可用、今天还剩几次。"""
    view: dict[str, Any] = state.data["notifications"]["settings"]
    return dict(view)


def _notify_page(state: MockState, request: Request) -> tuple[list[dict[str, Any]], str | None]:
    """一页通知与下一页游标：``unread=true`` 只要未读，``after`` 是上一页给的游标；不合法 400。"""
    rows = list(state.data["notifications"]["items"])
    unread = request.query_params.get("unread")
    if unread is not None:
        if unread not in ("true", "false"):
            raise MockError(400, "invalid_request", "unread must be true or false")
        rows = [row for row in rows if row["read"] is (unread == "false")]
    after = request.query_params.get("after")
    if after:
        index = next((i for i, row in enumerate(rows) if row["notification_id"] == after), None)
        if index is None:
            raise MockError(400, "invalid_request", f"unknown cursor {after}")
        rows = rows[index + 1:]
    raw = request.query_params.get("limit", "50")
    if not raw.isdigit() or not 1 <= int(raw) <= LIMIT_MAX:
        raise MockError(400, "invalid_request", "limit must be 1..200")
    limit = int(raw)
    page = rows[:limit]
    return page, page[-1]["notification_id"] if len(rows) > limit else None


async def list_notifications(request: Request) -> Response:
    """通知列表，新的在前；另带设置、今天还剩几次、能不能发邮件。"""
    state = mock_of(request)
    state.me(request)
    items, next_after = _notify_page(state, request)
    view = _settings_view(state)
    return JSONResponse({"items": items, "next_after": next_after, "settings": view,
                         "remaining_today": view["remaining_today"],
                         "email_available": view["email_available"]})


async def get_notify_settings(request: Request) -> Response:
    """通知设置与可用性。"""
    state = mock_of(request)
    state.me(request)
    return JSONResponse(_settings_view(state))


def _check_settings(body: dict[str, Any]) -> None:
    """校验要改的几项：多余字段、格式不对、越界 422 ``invalid_settings``，一项都没给 422 ``nothing_to_change``。"""
    if set(body) - set(SETTING_KEYS):
        raise MockError(422, "invalid_settings", "unknown fields")
    for key in ("brief_time", "quiet_start", "quiet_end"):
        if key in body and not (isinstance(body[key], str) and CLOCK.fullmatch(body[key])):
            raise MockError(422, "invalid_settings", f"{key} must be HH:MM")
    if "daily_limit" in body:
        limit = body["daily_limit"]
        if isinstance(limit, bool) or not isinstance(limit, int) \
                or not 0 <= limit <= DAILY_LIMIT_MAX:
            raise MockError(422, "invalid_settings", f"daily_limit must be 0..{DAILY_LIMIT_MAX}")
    for key in ("email_enabled", "self_message_enabled"):
        if key in body and not isinstance(body[key], bool):
            raise MockError(422, "invalid_settings", f"{key} must be a boolean")
    if not {k: v for k, v in body.items() if v is not None}:
        raise MockError(422, "nothing_to_change", "change at least one setting")


async def put_notify_settings(request: Request) -> Response:
    """改通知设置（给了哪项改哪项）；没连飞书却要发到飞书 409；返回设置加 ``undo``。"""
    state = mock_of(request)
    state.me(request)
    try:
        body = await json_object(request)
    except MockError as exc:
        raise MockError(422, "invalid_settings", "body must be a JSON object") from exc
    _check_settings(body)
    settings = state.data["notifications"]["settings"]
    if body.get("self_message_enabled") and not settings["self_message_enabled"] \
            and not settings["self_message_available"]:
        raise MockError(409, "self_message_unavailable", "connect Feishu first")
    old = dict(settings)
    settings.update({k: v for k, v in body.items() if v is not None})
    undo = state.new_undo("notification settings", lambda: settings.update(old))
    return JSONResponse({**_settings_view(state), "undo": undo})


async def get_file(request: Request) -> Response:
    """文件字节：``version`` 不给取最新；没有 404。"""
    state = mock_of(request)
    state.me(request)
    entry = state.files.get(request.path_params["file_id"])
    if entry is None:
        raise MockError(404, "not_found", "file not found")
    versions = entry["versions"]
    version = request.query_params.get("version") or max(versions, key=int)
    if version not in versions:
        raise MockError(404, "not_found", f"version {version} not found")
    disposition = f"attachment; filename*=UTF-8''{quote(entry['name'])}"
    # 照主干 L9：html、svg、xml、js 这类活内容改成纯文本附件发出，并带 nosniff（规则直接用真实现的）。
    return Response(versions[version], media_type=served_type(entry["content_type"]),
                    headers={"Content-Disposition": disposition,
                             "X-Content-Type-Options": "nosniff"})


async def get_artifact(request: Request) -> Response:
    """一件成果的描述；没有 404。"""
    state = mock_of(request)
    state.me(request)
    artifact_id = request.path_params["artifact_id"]
    for artifact in state.data["artifacts"]["artifacts"]:
        if artifact["id"] == artifact_id:
            return JSONResponse(artifact)
    raise MockError(404, "not_found", f"artifact {artifact_id} not found")


def routes() -> list[Route]:
    """这一组的路由。"""
    return [
        Route("/v2/soul", get_soul, methods=["GET"]),
        Route("/v2/soul", put_soul, methods=["PUT"]),
        Route("/v2/butler/profile", get_profile, methods=["GET"]),
        Route("/v2/butler/profile", put_profile, methods=["PUT"]),
        Route("/v2/usage", get_usage, methods=["GET"]),
        Route("/v2/usage/cap", put_cap, methods=["PUT"]),
        Route("/v2/models/key", put_key, methods=["PUT"]),
        Route("/v2/models/provider", get_provider, methods=["GET"]),
        Route("/v2/notifications", list_notifications, methods=["GET"]),
        Route("/v2/notifications/settings", get_notify_settings, methods=["GET"]),
        Route("/v2/notifications/settings", put_notify_settings, methods=["PUT"]),
        Route("/v2/files/{file_id}", get_file, methods=["GET"]),
        Route("/v2/artifacts/{artifact_id}", get_artifact, methods=["GET"]),
    ]
