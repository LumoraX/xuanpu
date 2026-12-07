"""查证聚合 ``Inquiry`` 与状态迁移（设计稿第 5.1 节）。

状态机：``open → running → resolved | failed``；``open → shelved``（线索、预算、没有搜索）；线索被主人
再次提起且判成现在要查时 ``shelved(not_urgent) → open``（不另开，第 5.3 节）；任何未结束态 →
``cancelled``（只许主人，由命令处理函数查）。「盯着」在两次检查之间是 ``open``，检查时 ``running``，
到 ``until`` 转 ``resolved``。

查到的每条 ``Finding`` 的出处恒为待核实：类型上就没有别的取值（``provenance`` 是只读属性）。
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, Literal

from ulid import ULID

if TYPE_CHECKING:
    from datetime import datetime

Kind = Literal["once", "watch"]
Urgency = Literal["now", "lead"]
Trigger = Literal["owner_asked", "gap", "owner_form"]
Depth = Literal["quick", "research"]
State = Literal["open", "running", "resolved", "shelved", "failed", "cancelled"]
ShelvedReason = Literal["not_urgent", "budget", "no_outside", "search_unavailable", "cancelled",
                        "nothing_changed"]
WatchRule = Literal["changed", "below", "above"]
Purpose = Literal["owner_task", "verification"]
SubjectKind = Literal["organization", "person", "matter", ""]

LIVE: frozenset[str] = frozenset({"open", "running"})
"""还没结束的状态（``shelved`` 的线索也能取消，见 ``cancel``）。"""
FINAL: frozenset[str] = frozenset({"resolved", "failed", "cancelled"})
"""结束态：不再迁移。"""
MAX_TEXT = 200
"""一条发现的文字上限。"""
MAX_KEY = 40
"""归一取值的上限。"""
MAX_TITLE = 80
"""来源标题的上限。"""


class InvalidTransition(ValueError):  # noqa: N818 —— 领域层的错误，应用层化成冲突
    """当前状态不能这样迁移。"""


def new_inquiry_id() -> str:
    """新查证号：``inq_`` 加 ULID（按时间排序）。"""
    return f"inq_{ULID()}"


@dataclass(frozen=True)
class Source:
    """一条发现的出处：标题、网址、域名、读到的时间。"""

    title: str
    url: str
    domain: str
    fetched_at: datetime

    def __post_init__(self) -> None:
        """标题截到上限（标题来自外面，长短不由我们定）。"""
        object.__setattr__(self, "title", self.title[:MAX_TITLE])


@dataclass(frozen=True)
class Finding:
    """查到的一条：一句话、归一取值、记进记忆的断言号、出处；出处恒为待核实。"""

    text: str
    value_key: str | None
    assertion_id: str | None
    source: Source

    def __post_init__(self) -> None:
        """文字与取值截到上限。"""
        object.__setattr__(self, "text", self.text[:MAX_TEXT])
        if self.value_key is not None:
            object.__setattr__(self, "value_key", self.value_key[:MAX_KEY])

    @property
    def provenance(self) -> Literal["pending"]:
        """查到的一律待核实；本线不升级（只有主人能经 ``memory.confirm`` 升）。"""
        return "pending"


@dataclass(frozen=True)
class WatchState:
    """「盯着」的进度。

    Attributes:
        rule: 什么算变化：取值变了、低于阈值、高于阈值。
        threshold: ``below``/``above`` 的阈值。
        until: 盯到什么时候。
        baseline_key: 第一次检查记下的取值。
        last_key: 上一次检查的取值。
        checks: 查了几次（同一定时投两次时据此只处理一次）。
        changes: 有变化的次数。
        next_check_at: 下一次检查的时刻。
        unavailable_streak: 连续几次搜索用不了。
    """

    rule: WatchRule
    threshold: float | None
    until: datetime
    next_check_at: datetime | None
    baseline_key: str | None = None
    last_key: str | None = None
    checks: int = 0
    changes: int = 0
    unavailable_streak: int = 0


@dataclass(frozen=True)
class Inquiry:
    """一件查证。``terms`` 是清洗过的搜索词；``scrubbed`` 只记删了几处、为什么，不记删掉的词。

    ``source_text``、``source_people`` 是开的那一句主人原话与领会出的人名（盯着每次出网前按它们清洗；
    主人在「更多」里开的，原话是他填的问题与搜索词；没有主人原话可依时为空，清洗只会删得更多）。
    """

    id: str
    kind: Kind
    urgency: Urgency
    trigger: Trigger
    question: str
    subject: str
    aspect: str
    terms: tuple[str, ...]
    state: State
    opened_at: datetime
    max_searches: int
    purpose: Purpose = "verification"
    depth: Depth = "quick"
    commission_id: str | None = None
    job_id: str | None = None
    shelved_reason: ShelvedReason | None = None
    searches_used: int = 0
    reads_used: int = 0
    findings: tuple[Finding, ...] = ()
    agreeing_sources: int = 0
    scrubbed: tuple[tuple[str, int], ...] = ()
    watch: WatchState | None = None
    source_message_id: str | None = None
    source_text: str = ""
    source_people: tuple[str, ...] = ()
    resolved_at: datetime | None = None
    subject_kind: SubjectKind = ""
    background: bool = False


def _require(inq: Inquiry, allowed: frozenset[str] | set[str], action: str) -> None:
    """当前状态不在 ``allowed`` 里就抛 ``InvalidTransition``。"""
    if inq.state not in allowed:
        raise InvalidTransition(f"查证 {inq.id} 在 {inq.state}，不能{action}")


def start(inq: Inquiry) -> Inquiry:
    """开始查：``open → running``。"""
    _require(inq, {"open"}, "开始查")
    return replace(inq, state="running")


def pause(inq: Inquiry) -> Inquiry:
    """「盯着」这一次查完、回到两次检查之间：``running → open``。"""
    _require(inq, {"running"}, "回到等下一次")
    return replace(inq, state="open")


def resolve(inq: Inquiry, *, findings: tuple[Finding, ...], agreeing: int, searches: int,
            reads: int, now: datetime) -> Inquiry:
    """查完了：``running → resolved``，记下发现与用了几次。"""
    _require(inq, {"running"}, "查完")
    return replace(inq, state="resolved", findings=findings, agreeing_sources=agreeing,
                   searches_used=searches, reads_used=reads, resolved_at=now)


def finish_watch(inq: Inquiry, now: datetime) -> Inquiry:
    """盯到期了：``open|running → resolved``，不出声。"""
    _require(inq, LIVE, "到期收尾")
    return replace(inq, state="resolved", resolved_at=now)


def fail(inq: Inquiry, now: datetime) -> Inquiry:
    """没查成（调研匠人失败）：``open|running → failed``。"""
    _require(inq, LIVE, "记成失败")
    return replace(inq, state="failed", resolved_at=now)


def shelve(inq: Inquiry, reason: ShelvedReason) -> Inquiry:
    """记成线索、不出声：``open|running → shelved``。"""
    _require(inq, LIVE, "搁下")
    return replace(inq, state="shelved", shelved_reason=reason)


def revive(inq: Inquiry, *, terms: tuple[str, ...], trigger: Trigger, purpose: Purpose,
           commission_id: str | None) -> Inquiry:
    """线索被再次提起、判成现在要查：``shelved(not_urgent) → open``，不另开一件。"""
    if inq.state != "shelved" or inq.shelved_reason != "not_urgent":
        raise InvalidTransition(f"查证 {inq.id} 不是没查的线索")
    return replace(inq, state="open", urgency="now", shelved_reason=None, terms=terms,
                   trigger=trigger, purpose=purpose, commission_id=commission_id)


def cancel(inq: Inquiry, now: datetime) -> Inquiry:
    """主人取消：任何未结束态（含线索）→ ``cancelled``。"""
    _require(inq, {"open", "running", "shelved"}, "取消")
    return replace(inq, state="cancelled", resolved_at=now)


__all__ = ["FINAL", "LIVE", "MAX_KEY", "MAX_TEXT", "MAX_TITLE", "Depth", "Finding", "Inquiry",
           "InvalidTransition", "Kind", "Purpose", "ShelvedReason", "Source", "State",
           "SubjectKind", "Trigger", "Urgency", "WatchRule", "WatchState", "cancel", "fail",
           "finish_watch", "new_inquiry_id", "pause", "resolve", "revive", "shelve", "start"]
