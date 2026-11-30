"""文件名顺序在前的组合模块：要 ``Storage``，却由后面的模块经异步资源提供。

``compose`` 里只拿到 ``Lazy``；``on_ready`` 与命令处理函数里再取。``EVENTS`` 记下发生了什么，
测试先清空再断言。
"""

from __future__ import annotations

from typing import TYPE_CHECKING, cast

from pydantic import BaseModel, ConfigDict, Field

from server.kernel.commands import CommandContext, CommandResult, CommandSpec
from server.kernel.forms import form_from_model
from server.kernel.gate.ports import EffectClass
from server.kernel.storage.ports import Storage

if TYPE_CHECKING:
    from server.composition import Composer, Lazy
    from server.kernel.scope import Scope

EVENTS: list[str] = []
"""按发生顺序记下：资源打开与关掉、就绪回调、处理函数。"""


class PingInput(BaseModel):
    """没有参数的命令。"""

    model_config = ConfigDict(extra="forbid")

    note: str = Field(default="", json_schema_extra={"label": {"zh": "备注", "en": "Note"}})


def compose(composer: Composer) -> None:
    """拿 ``Lazy[Storage]``，在就绪回调与处理函数里用它。"""
    storage: Lazy[Storage] = composer.require(Storage)

    def ready(_: Composer) -> None:
        """就绪时资源已经打开，取得到。"""
        EVENTS.append(f"ready:{type(storage.get()).__name__}")

    async def ping(scope: Scope, model: BaseModel, ctx: CommandContext) -> CommandResult:
        """处理函数里取存储。"""
        del model, ctx
        EVENTS.append("ping")
        found = cast("Storage", storage.get())
        return CommandResult(ok=True, data={"storage": type(found).__name__,
                                            "owner": scope.owner_id})

    composer.on_ready(ready)
    composer.register_command(CommandSpec(
        name="lazy.ping", input_model=PingInput, handler=ping,
        form=form_from_model(PingInput, section="matters"), effect=EffectClass.OWNER_DOMAIN,
        title={"zh": "试", "en": "Ping"}, change="none"))
