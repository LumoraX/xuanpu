"""推送订阅的命令与查询（N6 设计稿第 4 节，契约稿第 13.2 节）：「更多」→ 设置里的手动兜底。

- ``notify.remove_push_subscription{subscription_id}``：``OWNER_DOMAIN`` / ``delete`` /
  ``{"setting"}`` / ``undoable=False``（订阅要浏览器重来，撤不回）。只许主人：管家的拒绝清单已有它，
  处理函数另外自查执行者是主人本人（双保险），否则 ``PermissionDeniedError``。表单从
  ``notify.push_subscriptions`` 的列表里挑一台删（红线 8）。
- 查询 ``notify.push_subscriptions``：``{subscriptions: [{id, endpoint_host, ua_hint, created_at,
  last_ok_at}]}``（不含 endpoint 全文与钥匙）。

订阅的建立不是命令（契约稿第 15.3 节第 4 问）：它是一台浏览器的设备登记，表单造不出浏览器的钥匙。
"""

from __future__ import annotations

from dataclasses import replace
from typing import TYPE_CHECKING, Any

from pydantic import BaseModel, Field

from server.kernel.commands import CommandContext, CommandResult, CommandSpec, QuerySpec
from server.kernel.errors import PermissionDeniedError
from server.kernel.forms import form_from_model
from server.kernel.gate.ports import EffectClass
from server.kernel.notify.push.subscriptions import public_view

if TYPE_CHECKING:
    from collections.abc import Callable

    from server.kernel.notify.push.service import WebPush
    from server.kernel.scope import Scope

REMOVE = "notify.remove_push_subscription"
"""删订阅的命令名。"""
LIST = "notify.push_subscriptions"
"""列订阅的查询名。"""


class RemoveSubscriptionInput(BaseModel):
    """``notify.remove_push_subscription`` 的入参。"""

    subscription_id: str = Field(min_length=1, max_length=64, json_schema_extra={
        "label": {"zh": "要删的设备", "en": "Device to remove"}})


class NoParams(BaseModel):
    """没有参数的查询。"""


def is_owner(scope: Scope) -> bool:
    """执行者是主人本人。"""
    return scope.actor.kind == "owner" and scope.actor.id == scope.owner_id


async def list_view(push: WebPush, scope: Scope) -> dict[str, Any]:
    """订阅列表的对外形状。"""
    return {"subscriptions": [public_view(d) for d in await push.subscriptions.list(scope)]}


def _remove(push: Callable[[], WebPush]) -> Callable[..., Any]:
    """造删订阅的处理函数。"""

    async def handler(scope: Scope, model: Any, ctx: CommandContext) -> CommandResult:
        """只许主人本人；没有这台（或是别人的）交回 ``not_found``。"""
        if not is_owner(scope):
            raise PermissionDeniedError("推送设备只能由主人本人删")
        inp: RemoveSubscriptionInput = model
        if not await push().subscriptions.remove(scope, inp.subscription_id, "owner"):
            return CommandResult(ok=False, data={"error": "not_found"}, reason="没有这台设备")
        return CommandResult(ok=True, data={"subscription_id": inp.subscription_id})

    return handler


def commands(push: Callable[[], WebPush]) -> list[CommandSpec]:
    """删订阅的命令；``push`` 在处理函数里才调用。"""
    return [CommandSpec(
        name=REMOVE, input_model=RemoveSubscriptionInput, handler=_remove(push),
        form=replace(form_from_model(RemoveSubscriptionInput, section="settings"),
                     list_query=LIST),
        effect=EffectClass.OWNER_DOMAIN,
        title={"zh": "删掉一台收推送的设备", "en": "Remove a push device"},
        change="delete", touches=frozenset({"setting"}), undoable=False)]


def queries(push: Callable[[], WebPush]) -> list[QuerySpec]:
    """列订阅的查询。"""

    async def list_query(scope: Scope, params: Any) -> Any:
        """这位主人登记的设备。"""
        return await list_view(push(), scope)

    return [QuerySpec(LIST, NoParams, list_query)]


__all__ = ["LIST", "REMOVE", "RemoveSubscriptionInput", "commands", "is_owner", "list_view",
           "queries"]
