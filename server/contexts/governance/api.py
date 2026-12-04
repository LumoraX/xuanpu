"""治理上下文的公开协议与值类型（规范第 7.7 节）：等主人定的事、留痕、撤回。

第 3 波加法（W3-0 契约稿第 5 节）：``PendingDecision``、``Record`` 末尾的新字段，长期授权的值类型、
``GrantsApi`` 与三个错误。真实现归 N2，假实现是 ``tests/fakes/governance.py::FakeGrantsApi``，
契约在 ``tests/contracts/grants_suite.py``。
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import TYPE_CHECKING, Literal, Protocol, get_args

from server.kernel.errors import ConflictError, InvalidRequestError, NotFoundError

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence
    from datetime import date, datetime

    from server.kernel.commands import CommandResult
    from server.kernel.scope import Actor, Label, Scope


@dataclass(frozen=True)
class PendingDecision:
    """一件停在门前等主人定的事。"""

    decision_id: str
    summary: str
    created_at: datetime
    commission_id: str | None
    # 第 3 波加法（契约稿第 10.3 节，追加在末尾、默认 None）：第二版生效时「等我」里给主人看的
    wait_until: datetime | None = None
    """到这时主人还没回，由管家按先说好的办；不许久不回自己办时为 None。"""
    on_silence: str | None = None
    """管家先说好的「到时还没回我打算怎么办」：``do`` 或 ``skip``。"""
    basis: str | None = None
    """判定的依据（主人说的、长期授权、久不回的规则）；还在等时一般为 None。"""
    draft_ref: str | None = None
    """拟稿 id（N1）；「等我」里给主人看的就是它。"""
    action: str | None = None
    """命令名，如 ``outbound.send_mail``。"""


@dataclass(frozen=True)
class Record:
    """一条留痕。"""

    id: str
    at: datetime
    actor: Actor
    action: str
    summary: str
    undo_id: str | None
    # 以下是加法（默认 None，追加在末尾以免破坏位置构造）：过闸留痕行才有值
    effect: str | None = None
    target: str | None = None
    origin: str | None = None
    outcome: str | None = None
    decision_id: str | None = None
    verdict: str | None = None
    """过闸那一刻的判定（``allow``、``confirm``、``deny``）；第 2 波 I1 加法：留痕里看得出哪次被拒。"""
    basis: str | None = None
    """放行的依据（``owner_said``、``grant``、``silence_rule``）；第 3 波加法，第一版的留痕为 None。"""


class GovernanceApi(Protocol):
    """治理的公开入口。"""

    async def pending_decisions(self, scope: Scope) -> list[PendingDecision]:
        """等主人定的事。"""
        ...

    async def records(self, scope: Scope, *, after: str | None = None,
                      limit: int = 50) -> list[Record]:
        """新的在前（按 ``at``、``id`` 倒序）列留痕；``after`` 是上一页最后一条的 id，不认识抛 NotFoundError。"""
        ...

    async def undo(self, scope: Scope, undo_id: str) -> CommandResult:
        """撤回一件做过的事，交回反向命令的结果（与 ``UndoRegistry.undo`` 一样）；
        不认识的 ``undo_id`` 抛 ``NotFoundError``。"""
        ...


# ---- 长期授权（第 3 波，契约稿第 5 节；真实现归 N2） ----

GrantEffect = Literal["outward", "commitment"]
"""授权能覆盖的效应：只有对外与承诺。构造上没有 money、approval——钱与审批永远停在门前。"""

GrantState = Literal["proposed", "active", "revoked", "expired"]
"""授权的状态：管家提出、主人确认后生效、主人收回、到期。"""

_HHMM = re.compile(r"^\d{2}:\d{2}$")
_BRIEF_MAX = 200


class GrantNotFound(NotFoundError):  # noqa: N818 —— 名字由契约稿定
    """授权号不存在，或属于别的主人。"""

    code = "grant_not_found"


class GrantInvalid(InvalidRequestError):  # noqa: N818 —— 名字由契约稿定
    """授权不合规则：非 OC 命令、没有对象、期限不对、``peer`` 规则、复述为空或超长、外来内容提出的……"""

    code = "grant_invalid"


class GrantStateConflict(ConflictError):  # noqa: N818 —— 名字由契约稿定
    """授权的状态不许这次改动：确认一条已收回的、收回一条已到期的……"""

    code = "grant_state_conflict"


@dataclass(frozen=True)
class CounterpartyRule:
    """授权的一条对象规则（「对谁」）。

    Attributes:
        kind: ``contact`` 认通讯录里的一个人；``relation`` 认与主人有某种关系的人；``peer`` 留给第 4 波
            （另一个玄圃），第 3 波构造即拒。
        ref: ``contact`` 时是 ``Counterparty.contact_id``；``relation`` 时是记忆谓词，如 ``rel.colleague``。
        label: 给主人看的说法：「老周」「团队成员」。
    """

    kind: Literal["contact", "relation", "peer"]
    ref: str
    label: str

    def __post_init__(self) -> None:
        """第 3 波不认 ``peer`` 规则。"""
        if self.kind == "peer":
            raise GrantInvalid("第 3 波不支持对另一个玄圃的授权（peer）")


@dataclass(frozen=True)
class GrantCondition:
    """授权的一条条件。

    Attributes:
        kind: ``no_conflict`` 时间不撞；``working_hours`` 在工作时间里；``max_per_week`` 每周最多几次。
        params: ``working_hours``：``{"start": "09:00", "end": "18:00", "weekdays": "1-5"}``；
            ``max_per_week``：``{"n": "3"}``；``no_conflict``：``{}``。
    """

    kind: Literal["no_conflict", "working_hours", "max_per_week"]
    params: Mapping[str, str]


@dataclass(frozen=True)
class GrantSchedule:
    """授权附带的定时（到点开一次委托）。

    Attributes:
        kind: 每周、每月或一次。
        at: 主人本地时间 ``HH:MM``。
        day: ``weekly`` 时 1–7（周一为 1）；``monthly`` 时 1–28；``once`` 恒为 0。
        brief: 到点开委托时的交代，1–200 字。
        on: ``once`` 必填（主人本地日期，且不晚于授权到期那天）；``weekly``、``monthly`` 必须为 None。
    """

    kind: Literal["weekly", "monthly", "once"]
    at: str
    day: int
    brief: str
    on: date | None = None

    def __post_init__(self) -> None:
        """构造时就能判的规则，不合抛 ``GrantInvalid``。"""
        if not _HHMM.match(self.at) or int(self.at[:2]) > 23 or int(self.at[3:]) > 59:
            raise GrantInvalid("定时的 at 必须是 HH:MM")
        if not self.brief.strip() or len(self.brief) > _BRIEF_MAX:
            raise GrantInvalid("定时的交代要 1–200 字")
        _check_schedule_day(self.kind, self.day, self.on)


def _check_schedule_day(kind: str, day: int, on: date | None) -> None:
    """``once`` 要 ``on`` 且 ``day == 0``；``weekly``、``monthly`` 不要 ``on``，``day`` 各有范围。"""
    if kind == "once":
        if on is None or day != 0:
            raise GrantInvalid("一次性的定时要给日期，day 为 0")
        return
    if on is not None:
        raise GrantInvalid("每周、每月的定时不给日期")
    top = 7 if kind == "weekly" else 28
    if not 1 <= day <= top:
        raise GrantInvalid(f"{kind} 的 day 要在 1–{top}")


@dataclass(frozen=True)
class GrantScope:
    """授权的范围：什么效应、哪些命令、对谁、什么条件、到什么时候。

    Attributes:
        effect: 只能是 ``outward`` 或 ``commitment``；别的（钱、审批）构造即拒。
        actions: 命令名，只能是 OC 命令，如 ``("outbound.respond_invite",)``。
        counterparty_rules: 对象规则，至少一条。
        conditions: 条件，全部成立才算覆盖。
        until: 必填的到期时间。
        schedule: 附带的定时；没有为 None。
    """

    effect: GrantEffect
    actions: tuple[str, ...]
    counterparty_rules: tuple[CounterpartyRule, ...]
    conditions: tuple[GrantCondition, ...]
    until: datetime
    schedule: GrantSchedule | None = None

    def __post_init__(self) -> None:
        """效应只许对外与承诺；对象规则至少一条。"""
        if self.effect not in get_args(GrantEffect):
            raise GrantInvalid("长期授权只能覆盖对外与承诺，钱与审批不能长期授权")
        if not self.counterparty_rules:
            raise GrantInvalid("授权至少要有一条对象规则")


@dataclass(frozen=True)
class GrantDraft:
    """管家复述、待主人确认的授权。

    Attributes:
        scope: 范围。
        summary: 复述，1–120 字：「老周约的会，工作日 9–18 点不冲突就直接接，到 3 月 2 日」。
        source_message_id: 主人哪句话引出的；手动建的为 None。
    """

    scope: GrantScope
    summary: str
    source_message_id: str | None


@dataclass(frozen=True)
class Grant:
    """一条长期授权。

    Attributes:
        id: ``"grt_"`` 加 ULID。
        state: 读出时已按当前时间折算（过了 ``until`` 的读成 ``expired``）。
        label: 授权文档的标签。
    """

    id: str
    scope: GrantScope
    summary: str
    state: GrantState
    source_message_id: str | None
    created_at: datetime
    confirmed_at: datetime | None
    revoked_at: datetime | None
    label: Label


@dataclass(frozen=True)
class GrantUse:
    """授权的一次用到（闸门 R11 放行时记下）。"""

    at: datetime
    decision_id: str
    action: str
    counterparty_ids: tuple[str, ...]


class GrantsApi(Protocol):
    """长期授权的公开入口（真实现：N2）；同一个实现也满足闸门的 ``GrantLookup``。"""

    async def active(self, scope: Scope) -> list[Grant]:
        """生效中的授权：``state=active`` 且未到期。"""
        ...

    async def get(self, scope: Scope, grant_id: str) -> Grant | None:
        """按 id 取；不存在或属于别的主人为 None。"""
        ...

    async def propose(self, scope: Scope, draft: GrantDraft, *,
                      labels: Sequence[Label] = ()) -> Grant:
        """提出一条授权（→ ``proposed``）；``labels`` 是本次输入的标签，含外来内容抛 ``GrantInvalid``。"""
        ...

    async def confirm(self, scope: Scope, grant_id: str) -> Grant:
        """主人确认（→ ``active``）；只许主人本人，否则 ``PermissionDeniedError``。"""
        ...

    async def revoke(self, scope: Scope, grant_id: str) -> Grant:
        """主人收回（→ ``revoked``），立即生效；只许主人本人。"""
        ...

    async def extend(self, scope: Scope, grant_id: str, until: datetime) -> Grant:
        """主人延期；只许主人本人，``until`` 同样不超过现在加 365 天。"""
        ...

    async def uses(self, scope: Scope, grant_id: str, *, limit: int = 50) -> list[GrantUse]:
        """这条授权被用到的记录，新的在前；不认识的授权抛 ``GrantNotFound``。"""
        ...

    async def covers(self, scope: Scope, *, action: str, counterparty_id: str,
                     now: datetime) -> bool:
        """有没有一条生效、未到期、``actions`` 含 ``action`` 的授权，其对象规则认这个对方。

        只看对象规则、不看条件，与 ``match`` 的对象规则同一份代码；只是「派不派」的过滤，
        为真也照样要经闸门的 ``match``（开工前评审 R4）。
        """
        ...
