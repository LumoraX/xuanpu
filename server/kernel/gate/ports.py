"""闸门与撤回的端口（规范第 7.1 节；第 3 波加法见 W3-0 契约稿第 3.1 节，第 4 波加法见 W4-0 契约稿第 4.1 节）。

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
from server.kernel.scope import (  # noqa: TC001 —— get_type_hints 运行时解析
    Compartment,
    Label,
    Scope,
)

if TYPE_CHECKING:
    from collections.abc import Mapping

    # 命令总线在运行时依赖本模块；这里只在类型检查时引用它的结果类型，避免循环导入
    from server.kernel.commands import CommandResult
    from server.kernel.storage.ports import UnitOfWork

Change = Literal["create", "modify", "delete", "none"]
"""这次动作对已有东西做什么。"""

Protected = Literal["soul", "grant", "setting", "plugin", "federation", "org_policy"]
"""受保护的对象：魂、授权、设置；第三版加插件、互联（加入、退出组织）与组织制度（席位、目标、制度）。"""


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


Basis = Literal["owner_said", "grant", "silence_rule", "seat_accepted"]
"""判定的依据：主人亲口说的（或主人拍板批准的）、长期授权、久不回的规则（ADR 0035 第 2 条）；
第三版加组织审批席位经组织管家验收（``seat_accepted``）。"""

SilenceIntent = Literal["do", "skip"]
"""管家先说好的「到时还没回我打算怎么办」：做，或不做。"""


@dataclass(frozen=True)
class Counterparty:
    """这次动作的对方。

    Attributes:
        contact_id: ``OutboundDirectory`` 认得的 id（契约稿第 7 节）；记忆实体是 ``"ent_…"``。
        said_as: 主人怎么叫他（「老张」）；核对「主人说的」与授权的对象用。
    """

    contact_id: str
    said_as: str


@dataclass(frozen=True)
class GateFacts:
    """命令声明的、由代码从入参算出的事实；判定 R10–R12 只看它，不看入参原样。

    Attributes:
        counterparty: 这次动作的对方。
        content: 对方会看到的文字（主题、正文、附言）；不含地址。
        reply: 回复邀请时的答复。
        window: 这件事占的时间（会议的起止），授权条件用。
        deadline: 这件事的期限（会议开始、对方要求的时间）；久不回用。
        answers: 回应的外来条目。邀请：日程合并视图的外部引用 ``"ext:<source_id>:<external_id>"``
            （与 ``AgendaApi.list_events`` 交回的 ``CalendarEvent.id`` 同形）；邮件、消息：来源条目的
            ``external_id``。
        draft_ref: 拟稿 id；「等我」里给主人看的就是它。
        channel: 渠道：邮件、消息或邀请。
        carried_labels: 被发送的东西自带的标签（拟稿建稿、改稿时累积的）；命令总线把它并进
            ``input_labels``，只增不减。
    """

    counterparty: tuple[Counterparty, ...] = ()
    content: tuple[str, ...] = ()
    reply: Literal["accepted", "declined", "tentative"] | None = None
    window: tuple[datetime, datetime] | None = None
    deadline: datetime | None = None
    answers: str | None = None
    draft_ref: str | None = None
    channel: Literal["mail", "message", "invite"] | None = None
    carried_labels: tuple[Label, ...] = ()


@dataclass(frozen=True)
class OwnerSaidSeal:
    """命令总线核过「主人说的」之后盖的戳；闸门用同一把 ``SealKey`` 验，别处造不出。

    Attributes:
        mac: ``HMAC-SHA256(钥匙, seal_digest(请求))``，32 字节；不落库、不进事件与留痕。
    """

    mac: bytes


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
        facts: 命令声明的事实（第 3 波）；判定 R10–R12 只看它。
        evidence_ref: 主人那条消息的 id；管家声称 ``owner_said`` 时必带。
        on_silence: 管家先说好的「到时还没回我打算怎么办」。
        deferral_ref: 门后执行的暂存号，由命令总线填。
        claimed_origin: 被命令总线或闸门降级前声称的来源，留痕用。
        owner_seal: 命令总线核过「主人说的」后盖的戳；只有命令总线能填，闸门验不过就降级。
        target_compartment: 第三版：动作落到哪个隔间；``None`` 即作用域的隔间。
        cross_compartment_confirmed: 第三版：主人（或组织管理员）已当次确认这次跨隔间；只有执行者
            是主人本人时判定表才认它。
        seat_seal: 第三版：组织审批席位由匠人坐、经组织管家代码验收后盖的章；闸门验过才算数，
            与 ``owner_seal`` 一样不进摘要、不落库。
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
    facts: GateFacts | None = None
    evidence_ref: str | None = None
    on_silence: SilenceIntent | None = None
    deferral_ref: str | None = None
    claimed_origin: Origin | None = None
    owner_seal: OwnerSaidSeal | None = None
    target_compartment: Compartment | None = None
    cross_compartment_confirmed: bool = False
    seat_seal: OwnerSaidSeal | None = None


@dataclass(frozen=True)
class GateDecision:
    """闸门的判定：放行、等主人定、拒绝，带一句理由与判定号。

    第 3 波追加：``basis`` 是放行的依据（主人说的、长期授权、久不回的规则），``grant_id`` 是用到的
    授权号，``wait_until`` 是久不回时等到几点；第一版的判定这三项都为空。
    """

    verdict: Literal["allow", "confirm", "deny"]
    reason: str
    decision_id: str
    basis: Basis | None = None
    grant_id: str | None = None
    wait_until: datetime | None = None


@dataclass(frozen=True)
class GrantMatch:
    """长期授权的一次命中。

    Attributes:
        grant_id: 授权号。
        summary: 给主人看的一句话（「老周约的会，工作时间不冲突就接」）；进判定理由。
        version: ``match`` 时授权文档的版本；``mark_used`` 比较交换用。
    """

    grant_id: str
    summary: str
    version: int | None = None


class GrantLookup(Protocol):
    """长期授权的查找（真实现：N2，``server/contexts/governance/grants/``）。"""

    async def match(self, request: GateRequest, *, now: datetime) -> GrantMatch | None:
        """找一条此刻能覆盖这次请求的有效授权；没有交回 ``None``。"""
        ...

    async def mark_used(self, uow: UnitOfWork, scope: Scope, match: GrantMatch, *,
                        decision_id: str, action: str, counterparty_ids: tuple[str, ...],
                        now: datetime) -> bool:
        """在闸门写判定的同一个 ``uow`` 里记一次用到；交回 ``False`` 表示授权刚刚不再适用。"""
        ...


@dataclass(frozen=True)
class SilencePlan:
    """久不回的规划。

    Attributes:
        wait_until: 到这时主人还没回，由管家判断做不做。
        remind_at: 到点前再提醒一次的时刻；太近为 ``None``。
    """

    wait_until: datetime
    remind_at: datetime | None


class SilencePlanner(Protocol):
    """久不回能不能等、等到几点（真实现：N3，``server/contexts/governance/silence/``）。"""

    async def plan(self, request: GateRequest, *, now: datetime) -> SilencePlan | None:
        """这件事能等主人多久；不许久不回自己办时交回 ``None``。"""
        ...


class OwnerWords(Protocol):
    """「这是主人亲口说的」的代码核对（真实现：W3-0，在管家上下文，契约稿第 3.4 节）。"""

    async def vouch(self, scope: Scope, evidence_ref: str, facts: GateFacts, *,
                    now: datetime) -> bool:
        """核对 ``evidence_ref`` 指的那条主人消息是否说清了 ``facts``；判不准一律交回 ``False``。"""
        ...


class Gate(Protocol):
    """闸门：判定、留痕、主人拍板、久不回的结论与收回。"""

    async def decide(self, request: GateRequest) -> GateDecision:
        """按开着的判定表（第一版 R0–R9；第二版加 R10–R13）给出判定。"""
        ...

    async def record(self, scope: Scope, decision_id: str, *,
                     outcome: Literal["done", "failed", "unknown"],
                     receipt_ref: str | None) -> None:
        """记下放行之后动作的结果。"""
        ...

    async def resolve(self, scope: Scope, decision_id: str, *, approved: bool) -> None:
        """主人对停在门前的事拍板。"""
        ...

    async def settle(self, scope: Scope, decision_id: str, *, act: bool, reason: str) -> None:
        """久不回到点后管家的结论（W3-0 契约稿第 3.5 节）。

        执行者不是管家（含主人本人）抛 ``PermissionDeniedError``；判定不存在抛 ``DecisionNotFound``；
        同样的结论再调是空操作；已拍板、已了结、不是 ``confirm`` 或不在等确认（``waiting != "confirm"``，
        含结果不明转去等主人看的）抛 ``DecisionNotWaiting``；没有
        ``wait_until``、没到点、染了外来、外来引出、回应来函、不是对外或承诺抛 ``SilenceNotDue``；
        ``reason`` 空、超 200 字或形似凭据抛 ``ValueError``。
        """
        ...

    async def withdraw(self, scope: Scope, decision_id: str, *, reason: str) -> None:
        """管家收回一件还在等确认的事（拟稿丢了、邀请被取消、期限已过；契约稿第 3.5 节）。

        执行者不是管家（含主人本人；主人用 ``resolve(approved=False)``）抛 ``PermissionDeniedError``；
        只收等确认的判定（``confirm``、``waiting == "confirm"``、还没结论），其余（含结果不明那一轮，
        收了 R0 就失效）抛 ``DecisionNotWaiting``；``reason`` 规则同 ``settle``。
        """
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


class DecisionNotWaiting(ConflictError):  # noqa: N818 —— 与存储端口的 NotFound 同一种命名
    """判定已拍板、已了结，或不是 ``confirm``：没有在等的事可了结或收回。"""

    code = "decision_not_waiting"


class SilenceNotDue(ConflictError):  # noqa: N818 —— 与存储端口的 NotFound 同一种命名
    """久不回还不能自己办：没有 ``wait_until``、没到点，或这类事不许久不回自己办。"""

    code = "silence_not_due"
