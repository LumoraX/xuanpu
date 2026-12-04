"""命令总线第二版派发的纯规则：标签合并、来源降级、上传键（W3-0 契约稿第 3.4、4.1 节）。

- ``merge_labels``：把被发送的东西自带的标签（``GateFacts.carried_labels``）并进本次的标签，
  去重、保序、只增不减（裁定 N1-2）；
- ``demote``：第二版、OC 命令里，执行者不是主人本人却声称 ``OWNER_SAID`` 的，核不上就降成
  ``BUTLER_DRAFTED``，并交回原来声称的来源（写进 ``GateRequest.claimed_origin``）；
- ``upload_keys``：暂存作废时要删的这次请求的上传对象，从校验后入参的文件字段算（开工前收口 C23）。

本模块不 import 治理上下文，也不读事件；``demote`` 只调 ``OwnerWords`` 端口。
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from server.kernel.gate.ports import Origin

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence
    from datetime import datetime

    from server.kernel.commands import CommandSpec
    from server.kernel.gate.ports import GateFacts, GateRequest, OwnerWords
    from server.kernel.scope import Label, Scope

__all__ = ["UPLOAD_PREFIX", "demote", "merge_labels", "upload_keys", "vouched"]

UPLOAD_PREFIX = "uploads/"
"""「更多」上传的文件存在主人名下这个前缀下（``server/api/v2/_body.py``）。"""


def merge_labels(labels: Sequence[Label], carried: Sequence[Label]) -> tuple[Label, ...]:
    """本次的标签在前、自带的标签在后，去重保序；结果总包含两边的每一个标签（只增不减）。"""
    return tuple(dict.fromkeys((*labels, *carried)))


def _is_self_owner(scope: Scope) -> bool:
    """执行者是不是主人本人（与闸门 ``owner_actor`` 同一个判断）。"""
    actor = scope.actor
    return actor.kind == "owner" and actor.id == scope.owner_id


async def demote(scope: Scope, origin: Origin, *, is_oc: bool, evidence_ref: str | None,
                 facts: GateFacts | None, owner_words: OwnerWords | None,
                 now: datetime) -> tuple[Origin, Origin | None]:
    """第 3.4 节第 2 条的降级：交回（交给闸门的来源，被降级前声称的来源或 ``None``）。

    不是 OC、来源不是 ``OWNER_SAID``、执行者是主人本人：原样交回，不降级。否则下面任一成立就降成
    ``BUTLER_DRAFTED``：执行者不是管家；没带 ``evidence_ref``；拿不出 ``GateFacts``（命令没声明
    ``facts`` 钩子，开工前收口 C30）；没有 ``OwnerWords`` 端口；``vouch`` 交回假。``vouch`` 抛的
    异常照常往外抛（判定失败，不当成核过，也不当成核不上）。
    """
    if not is_oc or origin != Origin.OWNER_SAID or _is_self_owner(scope):
        return origin, None
    if (scope.actor.kind != "butler" or not evidence_ref or facts is None
            or owner_words is None):
        return Origin.BUTLER_DRAFTED, origin
    if await owner_words.vouch(scope, evidence_ref, facts, now=now):
        return origin, None
    return Origin.BUTLER_DRAFTED, origin


def vouched(request: GateRequest) -> bool:
    """这份请求该不该盖戳：OC 降级之后仍是管家声称的 ``OWNER_SAID``、且没记被降级。

    主人本人不盖戳（闸门对主人本人不验戳）。调用方只在第二版、OC 命令上问。
    """
    return (request.origin == Origin.OWNER_SAID and request.claimed_origin is None
            and request.scope.actor.kind == "butler")


def upload_keys(spec: CommandSpec, dumped: Mapping[str, Any]) -> tuple[str, ...]:
    """校验后入参（``model_dump(mode="json")``）里表单文件字段的 ``key``，只收 ``uploads/`` 下的。

    代价（写进架构文档）：入参引用了主人旧的上传、而命令被作废时，那份旧上传也会被删。
    """
    keys: list[str] = []
    for form_field in spec.form.fields:
        if form_field.kind != "file":
            continue
        value = dumped.get(form_field.name)
        key = value.get("key") if isinstance(value, dict) else None
        if isinstance(key, str) and key.startswith(UPLOAD_PREFIX):
            keys.append(key)
    return tuple(dict.fromkeys(keys))
