"""外部来源的端口（规范第 7.4 节，真实现归 L5）。

主人在别处的日程、待办、联系人、邮件、文档、消息，经这些端口读写。规则：

- 从外面读来的一律 ``trust="external"``（``EXTERNAL_LABEL``），原文不落库，只留摘要与回到原处的 ``ref``；
- 第一版只改主人自己一个人的东西：日程的参与人只能是主人自己，待办只碰 ``assigned_to_owner_only``
  的；否则抛 ``OutwardNotAllowed``（对外动作要主人自己来）。

值类型一律冻结 dataclass；标注里用到的类型都在运行时导入，``typing.get_type_hints`` 能解析。
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime  # noqa: TC003 —— get_type_hints 运行时解析
from typing import TYPE_CHECKING, Literal, Protocol
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from server.kernel.errors import ConflictError, PermissionDeniedError, PlatformError
from server.kernel.scope import EXTERNAL_LABEL, Label

if TYPE_CHECKING:
    from collections.abc import Sequence

    from server.kernel.models.ports import UsagePurpose
    from server.kernel.scope import Scope

SourceKind = Literal["calendar", "todo", "contact", "mail", "doc", "message", "self_message"]
"""来源的种类。"""

PrimaryKind = Literal["calendar", "todo", "contact"]
"""要定「以哪一家为准」的种类。"""


def check_timezone(name: str | None) -> None:
    """``name`` 给了就必须是 IANA 时区名；不认识抛 ``ValueError``（不让它到对方那边去）。"""
    if name is None:
        return
    try:
        ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError, OSError) as exc:
        raise ValueError(f"不认识的时区：{name}") from exc


@dataclass(frozen=True)
class Observation:
    """从外面读来的一样东西：一律 ``trust="external"``。

    Attributes:
        source: 如 ``google.calendar``、``feishu.message``。
        external_id: 在来源那边的 id。
        kind: 什么东西（邮件、文档、消息、网页……）。
        summary: 摘要，进模型与记忆。
        ref: 回到原处的链接或句柄；原文不落库。
        fetched_at: 读的时间。
        label: 标签。
    """

    source: str
    external_id: str
    kind: str
    summary: str
    ref: str
    fetched_at: datetime
    label: Label


@dataclass(frozen=True)
class ExternalEvent:
    """外部日历里的一个日程。``busy=False`` 表示主人标为空闲，不算撞车。"""

    source_id: str
    external_id: str
    title: str
    start: datetime
    end: datetime
    all_day: bool
    attendees: tuple[str, ...]
    organizer_is_owner: bool
    busy: bool = True
    ref: str = ""
    label: Label = EXTERNAL_LABEL
    my_response: Literal["needs_action", "accepted", "declined", "tentative"] | None = None
    """主人对这个日程的回应（第二版，契约稿第 7 节）；来源不知道时为 ``None``。"""
    organizer: str | None = None
    """组织者在来源那边的地址（Google 的 ``organizer.email``、飞书的 ``open_id``）；主人自己组织的、
    来源不给的为 ``None``。与 ``Recipient.address`` 同级：只在连接插件与 N1 内部用来认人，
    不进事件、不进留痕、不进卡片与视图。"""


@dataclass(frozen=True)
class ExternalTodo:
    """外部待办里的一条。"""

    source_id: str
    external_id: str
    title: str
    due: datetime | None
    done: bool
    assigned_to_owner_only: bool
    ref: str = ""
    label: Label = EXTERNAL_LABEL


@dataclass(frozen=True)
class EventDraft:
    """新建日程的草稿：字段同 ``ExternalEvent``，去掉来源与外部 id。"""

    title: str
    start: datetime
    end: datetime
    all_day: bool = False
    attendees: tuple[str, ...] = ()
    organizer_is_owner: bool = True
    busy: bool = True
    ref: str = ""
    label: Label | None = None
    client_id: str | None = None
    """幂等键：同一主人同一 ``client_id`` 再建一次，交回已有的那条。"""
    notes: str | None = None
    """描述，写进对方日程的 description。"""
    timezone: str | None = None
    """IANA 时区名；不认识的抛 ``ValueError``。"""

    def __post_init__(self) -> None:
        """时区名不认识就在构造时报错。"""
        check_timezone(self.timezone)


@dataclass(frozen=True)
class EventPatch:
    """改日程：给了的字段才改（``None`` 表示不动）。"""

    title: str | None = None
    start: datetime | None = None
    end: datetime | None = None
    all_day: bool | None = None
    attendees: tuple[str, ...] | None = None
    organizer_is_owner: bool | None = None
    busy: bool | None = None
    ref: str | None = None
    label: Label | None = None
    notes: str | None = None
    timezone: str | None = None
    """IANA 时区名；只在同时给了 ``start`` 与 ``end`` 时随时间一起生效。"""

    def __post_init__(self) -> None:
        """时区名不认识就在构造时报错。"""
        check_timezone(self.timezone)


@dataclass(frozen=True)
class TodoDraft:
    """新建待办的草稿：字段同 ``ExternalTodo``，去掉来源与外部 id。"""

    title: str
    due: datetime | None = None
    done: bool = False
    assigned_to_owner_only: bool = True
    ref: str = ""
    label: Label | None = None
    client_id: str | None = None
    notes: str | None = None


@dataclass(frozen=True)
class TodoPatch:
    """改待办：给了的字段才改（``None`` 表示不动）。"""

    title: str | None = None
    due: datetime | None = None
    done: bool | None = None
    assigned_to_owner_only: bool | None = None
    ref: str | None = None
    label: Label | None = None
    notes: str | None = None


@dataclass(frozen=True)
class Contact:
    """外部通讯录里的一个人。"""

    source_id: str
    external_id: str
    name: str
    emails: tuple[str, ...]
    phones: tuple[str, ...]
    org: str | None
    ref: str
    label: Label = EXTERNAL_LABEL


class CalendarSource(Protocol):
    """外部日历。"""

    source_id: str
    dedupes_client_id: bool
    """新建时是否按 ``client_id`` 去重；实现必须声明（过闸层据此决定给不给幂等键）。"""

    async def list_events(self, scope: Scope, *, start: datetime,
                          end: datetime) -> list[ExternalEvent]:
        """与 [start, end) 有交叠的日程，按开始时间升序。"""
        ...

    async def get_event(self, scope: Scope, external_id: str) -> ExternalEvent | None:
        """取一条；没有（或已取消）返回 None。"""
        ...

    async def create_event(self, scope: Scope, draft: EventDraft) -> ExternalEvent:
        """新建；第一版只允许参与人只有主人自己，否则抛 ``OutwardNotAllowed``。

        给了 ``draft.client_id`` 时同一主人同一键只建一条，再建交回已有的那条。
        """
        ...

    async def update_event(self, scope: Scope, external_id: str,
                           patch: EventPatch) -> ExternalEvent:
        """改；只改主人一个人的日程，否则抛 ``OutwardNotAllowed``。"""
        ...

    async def delete_event(self, scope: Scope, external_id: str) -> None:
        """删；只删主人一个人的日程，否则抛 ``OutwardNotAllowed``。"""
        ...


class TodoSource(Protocol):
    """外部待办。只碰 ``assigned_to_owner_only`` 的；否则抛 ``OutwardNotAllowed``。"""

    source_id: str
    dedupes_client_id: bool
    """新建时是否按 ``client_id`` 去重；实现必须声明（如 Google Tasks 为 False）。"""

    async def list_todos(self, scope: Scope, *, include_done: bool = False) -> list[ExternalTodo]:
        """列出待办。"""
        ...

    async def create_todo(self, scope: Scope, draft: TodoDraft) -> ExternalTodo:
        """新建。"""
        ...

    async def update_todo(self, scope: Scope, external_id: str, patch: TodoPatch) -> ExternalTodo:
        """改。"""
        ...

    async def complete_todo(self, scope: Scope, external_id: str) -> ExternalTodo:
        """标为完成。"""
        ...

    async def delete_todo(self, scope: Scope, external_id: str) -> None:
        """删。"""
        ...


class ContactSource(Protocol):
    """外部通讯录（只读）。"""

    source_id: str

    async def list_contacts(self, scope: Scope, *, query: str | None = None,
                            limit: int = 100) -> list[Contact]:
        """按名字、邮箱查。"""
        ...

    async def get_contact(self, scope: Scope, external_id: str) -> Contact | None:
        """按 id 取；没有返回 None。"""
        ...


class MailReader(Protocol):
    """读邮件（只读）。"""

    source_id: str

    async def search(self, scope: Scope, query: str, *, limit: int = 20) -> list[Observation]:
        """搜邮件。"""
        ...

    async def get_summary(self, scope: Scope, external_id: str) -> Observation:
        """一封邮件的摘要。"""
        ...


class DocReader(Protocol):
    """读文档（只读）：同 ``MailReader``。"""

    source_id: str

    async def search(self, scope: Scope, query: str, *, limit: int = 20) -> list[Observation]:
        """搜文档。"""
        ...

    async def get_summary(self, scope: Scope, external_id: str) -> Observation:
        """一篇文档的摘要。"""
        ...


class MessageReader(Protocol):
    """读消息（只读）。"""

    source_id: str

    async def list_recent(self, scope: Scope, *, since: datetime,
                          limit: int = 50) -> list[Observation]:
        """``since`` 之后的消息。"""
        ...

    async def get_summary(self, scope: Scope, external_id: str) -> Observation:
        """一条消息的摘要。"""
        ...


class SelfMessenger(Protocol):
    """给主人自己发消息（如飞书里发给自己）。"""

    source_id: str

    async def send_to_self(self, scope: Scope, text: str) -> str:
        """只发给主人自己；返回消息 id。"""
        ...


class WebSearch(Protocol):
    """联网搜索。"""

    async def search(self, scope: Scope, query: str, *, purpose: UsagePurpose,
                     labels: Sequence[Label] | None = None) -> list[Observation]:
        """搜一次；结果一律是外部内容。

        ``labels`` 是引出这次搜索的输入带的标签（第 1 波加法，L5 契约变更请求 1）：搜索词由外面
        读来的内容引出时，调用方如实传上，闸门的 R2 据此拒绝；不传表示来源不明，实现不得把它当成
        主人本人说的。
        """
        ...


class SourceDirectory(Protocol):
    """主人连了哪些来源，各类数据以哪一家为准。"""

    async def primary(self, scope: Scope, kind: PrimaryKind) -> str | None:
        """这一类以哪一家为准；None 表示没连，用玄圃自己的一份。"""
        ...

    async def sources(self, scope: Scope, kind: SourceKind) -> list[str]:
        """这一类全部打开着的来源。"""
        ...

    def get(self, source_id: str) -> object:
        """取具体来源；类型由调用方按 kind 断言。"""
        ...


class OutwardNotAllowed(PermissionDeniedError):  # noqa: N818 —— 名字由规范定
    """第一版不替主人改到别人那边（日程有别的参与人、待办不只派给主人）。"""

    code = "outward_not_allowed"


class SourceNotConnected(PlatformError):  # noqa: N818 —— 名字由规范定
    """这一类来源主人没连。"""

    code = "source_not_connected"
    status = 409

    def __init__(self, kind: SourceKind, message: str | None = None) -> None:
        """记下种类。"""
        super().__init__(message or f"没有连 {kind} 来源")
        self.kind: SourceKind = kind


class ReauthRequired(PlatformError):  # noqa: N818 —— 名字由规范定
    """连接的授权失效，要主人重新授权。"""

    code = "reauth_required"
    status = 401

    def __init__(self, connection_id: str, message: str | None = None) -> None:
        """记下是哪个连接。"""
        super().__init__(message or f"连接 {connection_id} 要重新授权")
        self.connection_id = connection_id


class SourceWriteFailed(ConflictError):  # noqa: N818 —— 名字由规范定
    """写到外部来源失败；``retryable`` 表示可以过会儿再试。"""

    code = "source_write_failed"

    def __init__(self, retryable: bool, message: str | None = None) -> None:
        """记下能不能重试。"""
        super().__init__(message or ("写入外部来源失败，可以稍后再试" if retryable
                                     else "写入外部来源失败"))
        self.retryable = retryable


SearchUnavailableReason = Literal["off", "model_lacks_search", "no_provider"]


class SearchUnavailable(PlatformError):  # noqa: N818 —— 名字由规范定
    """联网搜索用不了：关着、模型不支持、或没配服务商。"""

    code = "search_unavailable"
    status = 409

    def __init__(self, reason: SearchUnavailableReason, message: str | None = None) -> None:
        """记下原因。"""
        super().__init__(message or f"联网搜索用不了（{reason}）")
        self.reason: SearchUnavailableReason = reason
