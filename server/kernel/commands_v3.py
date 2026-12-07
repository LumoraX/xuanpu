"""命令总线第三版派发与门后执行的纯规则（W4-0 契约稿第 4.2 节）。

- ``is_owner_actor``：判断作用域执行者是不是主人本人；第三版还认经 ``ScopeIssuer.org_admin`` 签发的
  组织管理员作用域（``actor.kind == "owner"`` 且 ``actor.id`` 非空）；
- ``default_owner_label``：主人本人未显式传标签时的缺省标签——第三版取作用域当前隔间，免得个人主人
  在组织隔间里办事被误判成从私人隔间跨隔间；第三版关着时保持 ``OWNER_LABEL`` 逐字不变；
- ``needs_deferral``：是否先写 ``provisional`` 暂存再过闸——第二版只对 OC 命令写，第三版扩展到
  ``EffectClass.APPROVAL``（R15）与跨隔间请求（R14）；
- ``resume_allowed``：门后执行领到的暂存能否恢复——第三版下主人本人发起的跨隔间请求也会合法停在
  R14，因此允许 ``actor.kind == "owner"``（只要有 ``decision_id``）；第二版保持禁止。
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from server.kernel.gate.ports import EffectClass
from server.kernel.gate.seal import is_cross_compartment
from server.kernel.scope import OWNER_LABEL, Label

if TYPE_CHECKING:
    from server.kernel.commands_deferred import DeferredCommand
    from server.kernel.gate.ports import GateRequest
    from server.kernel.scope import Scope

__all__ = [
    "default_owner_label",
    "is_owner_actor",
    "needs_deferral",
    "resume_allowed",
]


def is_owner_actor(scope: Scope, *, allow_org_admin: bool) -> bool:
    """执行者是不是主人本人（第三版含组织管理员）；与闸门 ``owner_actor`` 同口径。"""
    actor = scope.actor
    if actor.kind != "owner":
        return False
    if allow_org_admin:
        return bool(actor.id)
    return actor.id == scope.owner_id


def default_owner_label(scope: Scope, *, v3: bool) -> Label:
    """主人本人未传标签时的缺省标签；第三版随当前隔间，第二版以下恒为 ``OWNER_LABEL``。"""
    if v3:
        return Label(scope.compartment, "owner")
    return OWNER_LABEL


def needs_deferral(request: GateRequest, *, is_oc: bool, v3: bool) -> bool:
    """过闸前是否要先写 ``provisional`` 暂存。

    第二版：仅 OC 命令（对外、承诺）。
    第三版：OC 命令、组织审批（R15），或任意带跨隔间输入标签的命令（R14）。
    """
    if not v3:
        return is_oc
    if is_oc or request.effect == EffectClass.APPROVAL:
        return True
    crossed, _ = is_cross_compartment(request)
    return crossed


def resume_allowed(claimed: DeferredCommand, *, v3: bool) -> bool:
    """领到的暂存是否允许门后执行：必须有判定号；第三版允许主人本人的跨隔间暂存。"""
    if claimed.decision_id is None:
        return False
    return v3 or claimed.actor.kind != "owner"
