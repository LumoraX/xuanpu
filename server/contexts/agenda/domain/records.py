"""事务的记录：存进通用文档存储的各种条目，以及标识、入参规则与标签的小工具。

每种记录是冻结 dataclass，``to_body()`` 给出可以 JSON 化的文档正文（不含 id，时间一律存
UTC ISO 字符串，这样存储里 ``$lt/$gte`` 按字典序比就是按时间比），``from_body(id, body)``
读回来；两者往返相等。正文缺字段或多出不认识的字段都报错，不悄悄补默认值。
"""

from __future__ import annotations

from dataclasses import dataclass, fields
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any, ClassVar, Literal, Self

from ulid import ULID

from server.contexts.agenda.domain.errors import AgendaRuleError
from server.contexts.agenda.workspace.models import timezone_name
from server.kernel.scope import Label

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence
    from dataclasses import Field

TITLE_MAX = 500
"""标题最多 500 字（沿用 ``workspace/models.py``）。"""

DESCRIPTION_MAX = 20_000
"""描述最多 20,000 字。"""

EXTERNAL_PREFIX = "ext:"
"""外部条目引用的前缀：``ext:<source_id>:<external_id>``。"""

SyncState = Literal["local", "pending_push"]
"""本地文档的同步状态：只存本地（没连正本），或正本写不进去、等重试。"""


def _dump(value: Any) -> Any:
    """把一个字段值转成可 JSON 化的形式：时间转 UTC ISO 字符串，元组转列表。"""
    if isinstance(value, datetime):
        return value.astimezone(UTC).isoformat()
    if isinstance(value, tuple):
        return list(value)
    return value


def _load_time(name: str, value: Any) -> datetime | None:
    """把正文里的时间字符串读回带时区的时间；None 原样返回（表示没有这个时间）。"""
    if value is None:
        return None
    if not isinstance(value, str):
        raise ValueError(f"记录字段 {name} 应是时间字符串，实际是 {type(value).__name__}")
    parsed = datetime.fromisoformat(value)
    if parsed.tzinfo is None:
        raise ValueError(f"记录字段 {name} 的时间没带时区：{value}")
    return parsed


def _load_tuple(name: str, value: Any) -> tuple[str, ...]:
    """把正文里的字符串列表读回元组。"""
    if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
        raise ValueError(f"记录字段 {name} 应是字符串列表")
    return tuple(value)


class _Body:
    """记录的正文转换：子类是冻结 dataclass，声明哪些字段是时间、哪些是元组。"""

    __dataclass_fields__: ClassVar[dict[str, Field[Any]]]
    _TIMES: ClassVar[frozenset[str]] = frozenset()
    _TUPLES: ClassVar[frozenset[str]] = frozenset()

    if TYPE_CHECKING:

        def __init__(self, *args: Any, **kwargs: Any) -> None:
            """类型检查用：实际的构造函数由 dataclass 生成。"""

    def to_body(self) -> dict[str, Any]:
        """文档正文：除 id 外的全部字段，时间存 UTC ISO 字符串，元组存列表。"""
        return {f.name: _dump(getattr(self, f.name)) for f in fields(self) if f.name != "id"}

    @classmethod
    def from_body(cls, id: str, body: Mapping[str, Any]) -> Self:
        """从文档 id 与正文读回记录。

        Raises:
            ValueError: 正文缺字段、多出不认识的字段，或时间、列表字段的格式不对。
        """
        names = {f.name for f in fields(cls)} - {"id"}
        missing = sorted(names - body.keys())
        if missing:
            raise ValueError(f"{cls.__name__} 正文缺字段：{', '.join(missing)}")
        unknown = sorted(set(body.keys()) - names)
        if unknown:
            raise ValueError(f"{cls.__name__} 正文有不认识的字段：{', '.join(unknown)}")
        values: dict[str, Any] = {}
        for name in names:
            raw = body[name]
            if name in cls._TIMES:
                values[name] = _load_time(name, raw)
            elif name in cls._TUPLES:
                values[name] = _load_tuple(name, raw)
            else:
                values[name] = raw
        return cls(id=id, **values)


@dataclass(frozen=True)
class TodoRecord(_Body):
    """一条本地待办（没连正本，或正本写不进去等重试）。"""

    _TIMES: ClassVar[frozenset[str]] = frozenset({"due_at"})
    _TUPLES: ClassVar[frozenset[str]] = frozenset({"sent"})

    id: str
    title: str
    description: str
    status: Literal["open", "done"]
    due_at: datetime | None
    matter_id: str | None
    source: str
    sync: SyncState
    target_source: str | None
    attempts: int
    last_error_code: str | None
    sent: tuple[str, ...] = ()
    """等写进正本期间交给过来源的内容指纹（见 ``sync.fingerprint``）：重试认领正本那一份时，据此
    分辨那边是没动过（还是交过去的某一版），还是被人在原处改过（以正本为准，不再补写）。"""


@dataclass(frozen=True)
class EventRecord(_Body):
    """一条本地日程；``hold_for`` 是它为哪份邀请草稿占的时间。"""

    _TIMES: ClassVar[frozenset[str]] = frozenset({"start", "end"})
    _TUPLES: ClassVar[frozenset[str]] = frozenset({"attendees", "sent"})

    id: str
    title: str
    description: str
    start: datetime
    end: datetime
    timezone: str | None
    all_day: bool
    matter_id: str | None
    hold_for: str | None
    attendees: tuple[str, ...]
    source: str
    sync: SyncState
    target_source: str | None
    attempts: int
    last_error_code: str | None
    sent: tuple[str, ...] = ()
    """等写进正本期间交给过来源的内容指纹（见 ``sync.fingerprint``）：重试认领正本那一份时，据此
    分辨那边是没动过（还是交过去的某一版），还是被人在原处改过（以正本为准，不再补写）。"""


@dataclass(frozen=True)
class ReminderRecord(_Body):
    """一条提醒；重复的按 ``timezone`` 的当地墙上时钟推进。"""

    _TIMES: ClassVar[frozenset[str]] = frozenset({"due_at"})
    _TUPLES: ClassVar[frozenset[str]] = frozenset({"sent"})

    id: str
    title: str
    due_at: datetime
    timezone: str
    repeat: Literal["once", "daily", "weekly"]
    status: Literal["scheduled", "fired", "cancelled"]
    matter_id: str | None
    ref: str | None


@dataclass(frozen=True)
class MatterRecord(_Body):
    """一件事项：把待办、日程、提醒、承诺归到一起。"""

    id: str
    title: str
    description: str
    status: Literal["active", "completed", "archived"]


@dataclass(frozen=True)
class CommitmentRecord(_Body):
    """记下的一条承诺：主人答应别人的，或别人答应主人的；只记，不替主人答应。"""

    _TIMES: ClassVar[frozenset[str]] = frozenset({"due_at"})
    _TUPLES: ClassVar[frozenset[str]] = frozenset({"sent"})

    id: str
    direction: Literal["owner_promised", "promised_to_owner"]
    counterpart: str
    counterpart_entity: str | None
    what: str
    due_at: datetime
    status: Literal["open", "kept", "dropped"]
    matter_id: str | None
    source_message_id: str | None


@dataclass(frozen=True)
class InvitationRecord(_Body):
    """一份邀请草稿：玄圃只拟，由主人自己发。"""

    _TIMES: ClassVar[frozenset[str]] = frozenset({"start", "end"})
    _TUPLES: ClassVar[frozenset[str]] = frozenset({"attendees", "sent"})

    id: str
    title: str
    attendees: tuple[str, ...]
    start: datetime
    end: datetime
    text: str
    hold_event_ref: str | None
    status: Literal["drafted", "sent_by_owner", "discarded"]


@dataclass(frozen=True)
class LinkRecord(_Body):
    """写进正本的条目在本地只留的链接；id 就是外部引用 ``ext:<source_id>:<external_id>``。

    ``local_id`` 是它写进正本之前的本地 id（重试成功后旧 id 仍能认出来）。来源的草稿没有备注
    与时区字段（见设计稿第 8 节 B5），主人写的描述与日程的时区记在链接上，合并视图里照样给出。
    """

    id: str
    kind: Literal["todo", "event"]
    source_id: str
    external_id: str
    matter_id: str | None
    hold_for: str | None
    local_id: str | None
    description: str
    timezone: str | None


# ---- 标识 ----


def new_id(prefix: str) -> str:
    """新的本地 id：前缀（如 ``td``）加下划线加 ULID。"""
    if not prefix.isalpha():
        raise ValueError(f"本地 id 前缀只能是字母：{prefix!r}")
    return f"{prefix}_{ULID()}"


def external_ref(source_id: str, external_id: str) -> str:
    """外部条目的引用 ``ext:<source_id>:<external_id>``；``source_id`` 不能含冒号。"""
    if not source_id or ":" in source_id:
        raise ValueError(f"来源 id 不能为空、不能含冒号：{source_id!r}")
    if not external_id:
        raise ValueError("外部条目 id 不能为空")
    return f"{EXTERNAL_PREFIX}{source_id}:{external_id}"


def parse_external_ref(ref: str) -> tuple[str, str] | None:
    """拆开外部引用，得到 ``(source_id, external_id)``；不是外部引用时返回 None。"""
    if not ref.startswith(EXTERNAL_PREFIX):
        return None
    source_id, sep, external_id = ref[len(EXTERNAL_PREFIX):].partition(":")
    if not sep or not source_id or not external_id:
        return None
    return source_id, external_id


# ---- 入参规则 ----


def check_title(title: str) -> str:
    """标题 1–500 字且不全是空白；合规时原样返回。"""
    if not title.strip():
        raise AgendaRuleError("标题不能为空")
    if len(title) > TITLE_MAX:
        raise AgendaRuleError(f"标题最多 {TITLE_MAX} 字")
    return title


def check_description(text: str) -> str:
    """描述最多 20,000 字（可以为空）；合规时原样返回。"""
    if len(text) > DESCRIPTION_MAX:
        raise AgendaRuleError(f"描述最多 {DESCRIPTION_MAX} 字")
    return text


def require_aware(*values: datetime | None) -> None:
    """每个给了的时间都必须带时区；None 表示这个时间没给，跳过。"""
    for value in values:
        if value is not None and value.utcoffset() is None:
            raise AgendaRuleError("时间必须带时区")


def check_span(start: datetime, end: datetime) -> None:
    """开始、结束都带时区，且结束晚于开始。"""
    require_aware(start, end)
    if end <= start:
        raise AgendaRuleError("结束时间必须晚于开始时间")


def check_timezone(name: str) -> str:
    """校验时区名（用 ``workspace/models.py`` 的 ``timezone_name``），合规时原样返回。"""
    try:
        return timezone_name(name)
    except ValueError as exc:
        raise AgendaRuleError(f"时区无效：{name}") from exc


# ---- 标签 ----

_TRUST_RANK = {"owner": 0, "verified": 1, "inferred": 2, "external": 3}
"""信任从强到弱：数越大越弱。"""

_SENSITIVITY_RANK = {"normal": 0, "private": 1, "secret": 2}
"""敏感度从低到高。"""


def weakest_label(labels: Sequence[Label]) -> Label:
    """几份内容合在一起时的标签：信任取最弱、敏感度取最高；隔间必须都相同。

    Raises:
        ValueError: ``labels`` 为空，或来自不同隔间（不同隔间的内容不能合成一条记录）。
    """
    if not labels:
        raise ValueError("没有标签可合并")
    if len({label.compartment for label in labels}) > 1:
        raise ValueError("标签来自不同隔间，不能合在一起")
    trust = max((label.trust for label in labels), key=_TRUST_RANK.__getitem__)
    sensitivity = max((label.sensitivity for label in labels),
                      key=_SENSITIVITY_RANK.__getitem__)
    return Label(labels[0].compartment, trust, sensitivity)


__all__ = [
    "DESCRIPTION_MAX",
    "EXTERNAL_PREFIX",
    "TITLE_MAX",
    "CommitmentRecord",
    "EventRecord",
    "InvitationRecord",
    "LinkRecord",
    "MatterRecord",
    "ReminderRecord",
    "SyncState",
    "TodoRecord",
    "check_description",
    "check_span",
    "check_timezone",
    "check_title",
    "external_ref",
    "new_id",
    "parse_external_ref",
    "require_aware",
    "weakest_label",
]
