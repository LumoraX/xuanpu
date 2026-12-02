"""管家的 HTTP 接口：一场对话、魂、管家资料（W0b 契约第 9 节，L8 设计稿第 4 节）。

- ``POST /conversation/messages``：``multipart/form-data``，``request_id``（必填）、``text``、``files``
  （至多 8 个，单个至多 25 MiB）→ ``{owner_message, reply, state}``；在回执窗口内办完回真回复
  （``state="done"``），否则回「在办」回执（``state="working"``），办完的回复写进同一场对话；
- ``GET /conversation/messages?before=&limit=`` → ``{items, next_before}``（正序的一页）；
- ``GET /conversation/search?q=`` → ``{items}``；
- ``GET /soul`` → ``{text, version, is_default}``；``PUT /soul {text}`` → ``steward.update_soul``；
- ``GET /butler/profile`` → ``{name, outward_mode, outward_asked, onboarding}``；
  ``PUT /butler/profile {name?, outward_mode?}`` → 各自一条命令：两项都先按命令的入参模型校验
  （不合格 400，一条都不派）；先改的那条办成、后一条被拒时，经 ``UndoRegistry`` 撤回先改的那条再回
  409，不留下主人拿不到撤回句柄的半截改动。

只有一场对话：没有会话、没有「新对话」接口。改动一律经组合根里的 ``CommandBus.dispatch``（和「更多」
里的表单同一条路，过闸、留痕、带撤回），以请求的主人本人的作用域发出；读走查询或对话入口，
同样只读这位主人自己的数据。命令没办成（被闸门拒绝、停在门前）回 409 带理由。
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Annotated, Any, cast

from fastapi import APIRouter, Query, Request
from fastapi.encoders import jsonable_encoder
from pydantic import BaseModel, ConfigDict, Field, ValidationError
from starlette.datastructures import UploadFile
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.formparsers import MultiPartException

from server.api.v2._body import (
    MAX_MULTIPART_BYTES,
    MAX_UPLOAD_BYTES,
    MAX_UPLOAD_FILES,
    PayloadTooLarge,
    capped,
)
from server.api.v2.forms import ScopeDep  # noqa: TC001 —— FastAPI 运行时按标注解析依赖
from server.contexts.steward.api import ConversationApi, UploadedFile
from server.contexts.steward.domain.messages import message_json
from server.contexts.steward.forms import (  # noqa: TC001 —— 请求体模型字段要运行时解析
    OutwardMode,
    SetNameInput,
    SetOutwardInput,
)
from server.kernel.commands import CommandBus
from server.kernel.errors import ConflictError, InvalidRequestError
from server.kernel.gate.ports import UndoRegistry

if TYPE_CHECKING:
    from starlette.datastructures import FormData

    from server.composition import Composer
    from server.kernel.commands import CommandResult
    from server.kernel.config_sections.steward import StewardSection
    from server.kernel.scope import Scope

__all__ = ["router"]

DEFAULT_PAGE = 50
"""历史一页缺省几条。"""


class SoulBody(BaseModel):
    """改魂的请求体；多带字段、类型不对一律 400。"""

    model_config = ConfigDict(extra="forbid", strict=True)

    # 与 ``steward.update_soul`` 的入参同样的约束：在这里就按 400 拦下，不走到命令里变成 409
    text: str = Field(min_length=1, max_length=20000)


class ProfileBody(BaseModel):
    """改管家资料的请求体：名字与对外名义至少给一项；多带字段 400。"""

    model_config = ConfigDict(extra="forbid", strict=True)

    name: str | None = Field(None)
    outward_mode: OutwardMode | None = Field(None)


def _undo_json(result: CommandResult) -> dict[str, Any] | None:
    """撤回句柄的 JSON。"""
    return None if result.undo is None else cast("dict[str, Any]", jsonable_encoder(result.undo))


def _check(result: CommandResult) -> CommandResult:
    """命令没办成（被拒、停在门前）抛 409，带给主人看的理由。"""
    if not result.ok:
        raise ConflictError(result.reason or "这次改动没有办成")
    return result


def _one(form: FormData, name: str, *, required: bool) -> str:
    """表单里的一个文本字段：至多一个值，不能是文件；必填的缺了 400。"""
    values = form.getlist(name)
    if len(values) > 1 or any(not isinstance(v, str) for v in values):
        raise InvalidRequestError(f"字段 {name} 只能给一个文本值")
    if not values:
        if required:
            raise InvalidRequestError(f"缺少字段 {name}")
        return ""
    return cast("str", values[0])


async def _files(form: FormData) -> list[UploadedFile]:
    """表单里的文件：字段名照 W0b 是 ``files[]``，也认 ``files``；每个至多 ``MAX_UPLOAD_BYTES``，超了 413。"""
    out: list[UploadedFile] = []
    for value in [*form.getlist("files[]"), *form.getlist("files")]:
        if not isinstance(value, UploadFile):
            raise InvalidRequestError("字段 files[] 只收文件")
        data = await value.read(MAX_UPLOAD_BYTES + 1)
        if len(data) > MAX_UPLOAD_BYTES:
            raise PayloadTooLarge(f"文件 {value.filename} 超过 {MAX_UPLOAD_BYTES} 字节")
        out.append(UploadedFile(value.filename or "未命名", value.content_type
                                or "application/octet-stream", data))
    return out


async def _read_message(request: Request) -> tuple[str, str, list[UploadedFile]]:
    """读 multipart 请求体：``request_id``、``text`` 与文件；不是 multipart、坏了、文件太多 400。"""
    if not request.headers.get("content-type", "").startswith("multipart/form-data"):
        raise InvalidRequestError("请求体须是 multipart/form-data")
    limited = capped(request, MAX_MULTIPART_BYTES)
    try:
        # 上传的临时文件在离开上下文时关掉
        async with limited.form(max_files=MAX_UPLOAD_FILES) as form:
            unknown = set(form.keys()) - {"request_id", "text", "files[]", "files"}
            if unknown:
                raise InvalidRequestError(f"不认识的字段：{'、'.join(sorted(unknown))}")
            return (_one(form, "request_id", required=True), _one(form, "text", required=False),
                    await _files(form))
    except (StarletteHTTPException, MultiPartException) as exc:
        # 请求体坏了、文件太多：Starlette 按 400 报，这里换成标准错误信封
        detail = getattr(exc, "detail", None) or getattr(exc, "message", "")
        raise InvalidRequestError(f"multipart 请求体不合法：{detail}") from exc


def router(composer: Composer) -> APIRouter:
    """对话、魂与管家资料的七条接口。"""
    api = APIRouter()
    _conversation_routes(api, composer)
    _butler_routes(api, composer)
    return api


def _bus(composer: Composer) -> CommandBus:
    """组合根里的命令总线。"""
    return cast("CommandBus", composer.port(CommandBus))


def _conversation_routes(api: APIRouter, composer: Composer) -> None:
    """一场对话的三条接口：说、翻、搜。"""
    section = cast("StewardSection", composer.config_section("steward"))

    def conversation() -> ConversationApi:
        """组合根里的对话入口。"""
        return cast("ConversationApi", composer.port(ConversationApi))

    @api.post("/conversation/messages")
    async def say(request: Request, scope: ScopeDep) -> dict[str, Any]:
        """主人说一句（可带文件）：窗口内办完回回复，否则回「在办」回执。"""
        request_id, text, files = await _read_message(request)
        out = await conversation().receive(scope, request_id=request_id, text=text,
                                           files=files)
        return {"owner_message": message_json(out.owner_message),
                "reply": message_json(out.reply), "state": out.state}

    @api.get("/conversation/messages")
    async def history(scope: ScopeDep, before: Annotated[str | None, Query()] = None,
                      limit: Annotated[int, Query()] = DEFAULT_PAGE) -> dict[str, Any]:
        """往前翻对话（正序的一页）；``limit`` 超出 1 到页上限 400，不认识的 ``before`` 404。"""
        if not 1 <= limit <= section.history_page_max:
            raise InvalidRequestError(f"limit 须在 1 到 {section.history_page_max} 之间")
        page = await conversation().history(scope, before=before, limit=limit)
        return {"items": [message_json(m) for m in page.items],
                "next_before": page.next_before}

    @api.get("/conversation/search")
    async def search(scope: ScopeDep, q: Annotated[str, Query()] = "") -> dict[str, Any]:
        """全文检索以前的对话（``q`` 1 到 200 字）。"""
        found = await _bus(composer).query(scope, "steward.conversation_search", {"q": q})
        return {"items": found["items"]}


def _butler_routes(api: APIRouter, composer: Composer) -> None:
    """魂与管家资料的四条接口：读走查询，改走命令。"""

    @api.get("/soul")
    async def soul(scope: ScopeDep) -> dict[str, Any]:
        """当前的魂。"""
        return cast("dict[str, Any]", await _bus(composer).query(scope, "steward.soul", {}))

    @api.put("/soul")
    async def put_soul(body: SoulBody, scope: ScopeDep) -> dict[str, Any]:
        """主人改魂：经命令总线，和表单同一条路；没办成 409。"""
        result = _check(await _bus(composer).dispatch(scope, "steward.update_soul",
                                                      {"text": body.text}))
        return {"version": result.data["version"], "undo": _undo_json(result)}

    @api.get("/butler/profile")
    async def profile(scope: ScopeDep) -> dict[str, Any]:
        """管家资料：名字、对外名义、问过对外名义没有、头几天是否在进行。"""
        return cast("dict[str, Any]", await _bus(composer).query(scope, "steward.profile", {}))

    @api.put("/butler/profile")
    async def put_profile(body: ProfileBody, scope: ScopeDep) -> dict[str, Any]:
        """改名字与（或）对外名义：各一条命令；什么都没给 400，没办成 409。"""
        undo = cast("UndoRegistry", composer.port(UndoRegistry))
        return await _put_profile(_bus(composer), undo, scope, body)


def _profile_calls(body: ProfileBody) -> list[tuple[str, dict[str, Any]]]:
    """要派的命令；两项都先按命令的入参模型校验，不合格 400（一条都不派）。"""
    calls: list[tuple[str, dict[str, Any]]] = []
    try:
        if body.name is not None:
            SetNameInput.model_validate({"name": body.name})
            calls.append(("steward.set_butler_name", {"name": body.name}))
        if body.outward_mode is not None:
            SetOutwardInput.model_validate({"mode": body.outward_mode})
            calls.append(("steward.set_outward_name", {"mode": body.outward_mode}))
    except ValidationError as exc:
        raise InvalidRequestError(f"资料不合格：{exc.error_count()} 处错") from exc
    if not calls:
        raise InvalidRequestError("name 与 outward_mode 至少给一项")
    return calls


async def _put_profile(commands: CommandBus, undo: UndoRegistry, scope: Scope,
                       body: ProfileBody) -> dict[str, Any]:
    """按给了的字段依次派命令，交回改后的资料与各自的撤回句柄。

    后一条没办成时，把前面办成的按撤回句柄倒序撤回再回 409；撤回本身没办成也回 409，
    并在理由里带上那个撤回号（主人可在「更多」里自己撤回）。
    """
    done: list[CommandResult] = []
    for name, payload in _profile_calls(body):
        result = await commands.dispatch(scope, name, payload)
        if not result.ok:
            await _roll_back(undo, scope, done)
            raise ConflictError(result.reason or "这次改动没有办成")
        done.append(result)
    current = await commands.query(scope, "steward.profile", {})
    return {**current, "undo": [_undo_json(r) for r in done]}


async def _roll_back(undo: UndoRegistry, scope: Scope, done: list[CommandResult]) -> None:
    """倒序撤回已办成的改动；撤不回的抛 409，理由里带撤回号。"""
    for result in reversed(done):
        if result.undo is None:
            continue
        back = await undo.undo(scope, result.undo.undo_id)
        if not back.ok:
            raise ConflictError(f"这次改动只办成了一半，先改的那项没能撤回（撤回号 "
                                f"{result.undo.undo_id}）：{back.reason or '没说理由'}")
