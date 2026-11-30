"""闸门与撤回的端口（规范第 7.1 节，真实现归 L6）。

副作用必经闸门：命令总线把每次 ``dispatch`` 拼成一条 ``GateRequest`` 交给 ``Gate.decide``，
放行才动手，做完用 ``Gate.record`` 留痕。主人自己地盘里的改动登记进 ``UndoRegistry``，
30 天内可撤回。假实现在 ``tests/fakes/gate.py``，判定表 R0–R9 的契约测试在
``tests/contracts/gate_suite.py``（L6 的真实现也要过）。

``Change``、``Protected`` 定义在这里，由 ``server.kernel.commands`` 转出（规范第 6 节写在那边）：
命令总线在运行时依赖本模块，反过来就成了循环。标注里用到的类型都在运行时导入，
``typing.get_type_hints(GateRequest)`` 能解析。
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime  # noqa: TC003 —— get_type_hints 运行时解析
from enum import StrEnum
from typing import TYPE_CHECKING, Any, Literal, Protocol

from server.kernel.errors import ConflictError, NotFoundError
from server.kernel.models.ports import UsagePurpose  # noqa: TC001 —— get_type_hints 运行时解析
from server.kernel.scope import Label, Scope  # noqa: TC001 —— get_type_hints 运行时解析

if TYPE_CHECKING:
    from collections.abc import Mapping

    # 命令总线在运行时依赖本模块；这里只在类型检查时引用它的结果类型，避免循环导入
    from server.kernel.commands import CommandResult

Change = Literal["create", "modify", "delete", "none"]
"""这次动作对已有东西做什么。"""

Protected = Literal["soul", "grant", "setting"]
"""受保护的对象：魂、授权、设置。"""


class EffectClass(StrEnum):
    """动作的效应类别：闸门按它分派判定规则。"""

    OWNER_DOMAIN = "owner_domain"
    """主人自己地盘里的改动：直接办，可撤回。"""
    OUTWARD = "outward"
    """对外发声、改到别人那边。"""
    MONEY = "money"
    """动钱。"""
    APPROVAL = "approval"
    """替主人审批。"""
    COMMITMENT = "commitment"
    """替主人承诺。"""
    MODEL_CALL = "model_call"
    """调模型。"""
    SEARCH = "search"
    """联网搜索。"""
    READ_EXTERNAL = "read_external"
    """经连接读主人在别处的东西。"""


class Origin(StrEnum):
    """这次动作是谁引出的。"""

    OWNER_SAID = "owner_said"
    """主人自己说清了发什么、发给谁。"""
    BUTLER_DRAFTED = "butler_drafted"
    """管家拟的。"""
    EXTERNAL_DERIVED = "external_derived"
    """只由外面读来的内容引出。"""


@dataclass(frozen=True)
class GateRequest:
    """交给闸门判定的一次动作。

    Attributes:
        scope: 作用域。
        effect: 效应类别。
        action: 命令名或连接动作名。
        target: 对谁；主人自己时为 ``"self"``。
        input_labels: 这次动作用到的数据的标签。
        origin: 谁引出的。
        summary: 给主人看的一句话，不含外部原文。
        change: 新建、修改、删除或不改东西。
        touches: 碰到的受保护对象（魂、授权、设置）。
        purpose: 用途；``MODEL_CALL``、``SEARCH`` 必填。
        idempotency_key: 同一件事的再次判定用它认出来。
    """

    scope: Scope
    effect: EffectClass
    action: str
    target: str | None
    input_labels: tuple[Label, ...]
    origin: Origin
    summary: str
    change: Change = "modify"
    touches: frozenset[Protected] = frozenset()
    purpose: UsagePurpose | None = None
    idempotency_key: str | None = None


@dataclass(frozen=True)
class GateDecision:
    """闸门的判定：放行、等主人定、拒绝，带一句理由与判定号。"""

    verdict: Literal["allow", "confirm", "deny"]
    reason: str
    decision_id: str


class Gate(Protocol):
    """闸门：判定、留痕、主人拍板。"""

    async def decide(self, request: GateRequest) -> GateDecision:
        """按第一版判定表（R0–R9）给出判定。"""
        ...

    async def record(self, scope: Scope, decision_id: str, *,
                     outcome: Literal["done", "failed", "unknown"],
                     receipt_ref: str | None) -> None:
        """记下放行之后动作的结果。"""
        ...

    async def resolve(self, scope: Scope, decision_id: str, *, approved: bool) -> None:
        """主人对停在门前的事拍板。"""
        ...


@dataclass(frozen=True)
class UndoHandle:
    """撤回句柄：主人自己地盘里的改动都带一个。

    Attributes:
        undo_id: 撤回号。
        expires_at: 过期时间；产品目标是 30 天。
    """

    undo_id: str
    expires_at: datetime


class UndoRegistry(Protocol):
    """撤回登记处：主人自己地盘里的改动登记一个反向命令，30 天内可撤回。"""

    async def register(self, scope: Scope, *, command: str, inverse: Mapping[str, Any],
                       summary: str) -> UndoHandle:
        """登记一次改动的反向命令；``inverse`` 是反向命令的入参。"""
        ...

    async def undo(self, scope: Scope, undo_id: str) -> CommandResult:
        """经命令总线执行反向命令；没有这个句柄抛 ``UndoNotFound``，过期抛 ``UndoExpired``。"""
        ...

    async def discard(self, scope: Scope, undo_id: str) -> bool:
        """丢弃句柄并删掉快照（「忘掉」时清掉还留着旧值的快照）；返回是否确实丢掉了。"""
        ...


class DecisionNotFound(NotFoundError):  # noqa: N818 —— 与存储端口的 NotFound 同一种命名
    """判定号不存在，或属于别的主人。"""

    code = "decision_not_found"


class UndoNotFound(NotFoundError):  # noqa: N818 —— 与存储端口的 NotFound 同一种命名
    """撤回号不存在、已用掉、已丢弃，或属于别的主人。"""

    code = "undo_not_found"


class UndoExpired(ConflictError):  # noqa: N818 —— 与存储端口的 NotFound 同一种命名
    """撤回句柄已过期（超过 30 天）。"""

    code = "undo_expired"
