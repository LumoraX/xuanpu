"""给 ``/v2`` 测试用的探针命令：一条普通命令、一条带文件字段的命令、一条查询。

和 ``tests.fakes.composition`` 一起用：``compose_all(config, modules=["tests.fakes.composition",
"tests.fakes.composition_probe"])``。处理函数把收到的东西原样交回，测试据此断言。
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, cast

from pydantic import BaseModel, ConfigDict, Field

from server.kernel.commands import CommandContext, CommandResult, CommandSpec, QuerySpec
from server.kernel.forms import form_from_model
from server.kernel.gate.ports import EffectClass
from server.kernel.storage.ports import BlobRef, Storage

if TYPE_CHECKING:
    from server.composition import Composer
    from server.kernel.scope import Scope

TITLE = {"zh": "探针", "en": "Probe"}


def _label(zh: str, en: str) -> Any:
    """表单字段的中英文案。"""
    return {"label": {"zh": zh, "en": en}}


class NoteInput(BaseModel):
    """普通命令的入参。"""

    model_config = ConfigDict(extra="forbid")

    text: str = Field(json_schema_extra=_label("内容", "Text"))
    count: int = Field(default=1, json_schema_extra=_label("份数", "Count"))


class AttachInput(BaseModel):
    """带文件字段的命令的入参。"""

    model_config = ConfigDict(extra="forbid")

    title: str = Field(json_schema_extra=_label("标题", "Title"))
    file: BlobRef = Field(json_schema_extra=_label("文件", "File"))


class NotesParams(BaseModel):
    """查询参数。"""

    prefix: str = Field(default="", json_schema_extra=_label("前缀", "Prefix"))


def compose(composer: Composer) -> None:
    """登记两条探针命令与一条查询。

    探针只把收到的东西原样交回、不改主人的任何东西，所以如实声明 ``change="none"``
    （主人地盘里的新建、修改、删除成功后必须交回撤回句柄）。
    """

    async def create_note(scope: Scope, model: BaseModel, ctx: CommandContext) -> CommandResult:
        """原样交回入参与主人。"""
        note = cast("NoteInput", model)
        return CommandResult(ok=True, data={"owner": scope.owner_id, "text": note.text,
                                            "count": note.count})

    async def attach(scope: Scope, model: BaseModel, ctx: CommandContext) -> CommandResult:
        """读回存下的文件，交回引用与内容。"""
        item = cast("AttachInput", model)
        storage = cast("Storage", composer.port(Storage))
        content = await storage.blobs.get(scope, item.file)
        return CommandResult(ok=True, data={
            "title": item.title, "is_blob_ref": isinstance(item.file, BlobRef),
            "key": item.file.key, "size": item.file.size,
            "content_type": item.file.content_type, "content": content.decode("utf-8")})

    async def notes(scope: Scope, model: BaseModel) -> Any:
        """交回参数与主人。"""
        return {"owner": scope.owner_id, "prefix": cast("NotesParams", model).prefix}

    composer.register_command(CommandSpec(
        name="probe.create_note", input_model=NoteInput, handler=create_note,
        form=form_from_model(NoteInput, section="matters"), effect=EffectClass.OWNER_DOMAIN,
        title=TITLE, change="none"))
    composer.register_command(CommandSpec(
        name="probe.attach_file", input_model=AttachInput, handler=attach,
        form=form_from_model(AttachInput, section="files"), effect=EffectClass.OWNER_DOMAIN,
        title=TITLE, change="none"))
    composer.register_query(QuerySpec(name="probe.notes", params_model=NotesParams,
                                      handler=notes))
