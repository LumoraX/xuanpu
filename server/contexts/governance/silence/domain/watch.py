"""盯守 ``SilenceWatch``（设计稿第 5.3 节）：一件等主人定的事从建到回报的状态。

```
open（没有 wait_until：一直等）
waiting ──hold──▶ held
waiting ──到点──▶ judging ──settle──▶ settled ──回报──▶ closed
open / waiting / held ── 主人拍板、收回、拟稿丢了 ──▶ closed
```

迁移是纯函数，不合法的迁移抛 ``ValueError``（调用方写错了）；落库与比较交换在适配层。
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import datetime  # noqa: TC003 —— dataclass 字段注解
from typing import Literal

from server.contexts.governance.silence.domain.due import DueVerdict  # noqa: TC001

WatchState = Literal["open", "waiting", "held", "judging", "settled", "closed"]
LIVE: frozenset[str] = frozenset({"open", "waiting", "held"})
"""还在等主人定的状态（主人拍板、收回、丢稿时关掉）。"""
SUMMARY_MAX = 200
HOLD_REASON_MAX = 80


@dataclass(frozen=True)
class SilenceWatch:
    """一件等主人定的事的盯守（文档 ``governance.silence_watch``，id 即判定号）。"""

    decision_id: str
    action: str
    summary: str
    effect: str
    on_silence: str | None
    wait_until: datetime | None
    remind_at: datetime | None
    deadline: datetime | None
    draft_ref: str | None
    commission_id: str | None
    state: WatchState
    created_at: datetime
    updated_at: datetime
    held_reason: str | None = None
    verdict: DueVerdict | None = None
    owner_edits: int = 0
    butler_edited: bool = False
    notified_at: datetime | None = None
    reminded_at: datetime | None = None
    reported_at: datetime | None = None
    close_reason: str | None = None

    def __post_init__(self) -> None:
        """摘要至多 200 字（来自判定，本就不含外部原文）。

        Raises:
            ValueError: 摘要超长。
        """
        if len(self.summary) > SUMMARY_MAX:
            raise ValueError("盯守的摘要至多 200 字")


def _need(watch: SilenceWatch, *states: str) -> None:
    """当前状态必须是 ``states`` 之一。

    Raises:
        ValueError: 不是。
    """
    if watch.state not in states:
        raise ValueError(f"盯守 {watch.decision_id} 在 {watch.state}，不能这样迁移")


def close(watch: SilenceWatch, reason: str, now: datetime) -> SilenceWatch:
    """关掉（已关的原样交回）。"""
    if watch.state == "closed":
        return watch
    return replace(watch, state="closed", close_reason=reason, updated_at=now)


def hold(watch: SilenceWatch, reason: str, now: datetime) -> SilenceWatch:
    """主人说先别自己办：``open``/``waiting`` → ``held``（已拦下的原样交回）。"""
    if watch.state == "held":
        return watch
    _need(watch, "open", "waiting")
    if not 1 <= len(reason) <= HOLD_REASON_MAX:
        raise ValueError("拦下的理由要 1–80 字")
    return replace(watch, state="held", held_reason=reason, updated_at=now)


def judge(watch: SilenceWatch, verdict: DueVerdict, now: datetime) -> SilenceWatch:
    """到点：``waiting`` → ``judging``，先存下结论（重投拿到的是同一结论）。"""
    _need(watch, "waiting")
    return replace(watch, state="judging", verdict=verdict, updated_at=now)


def back_to_waiting(watch: SilenceWatch, now: datetime) -> SilenceWatch:
    """时钟回拨、闸门说还没到点：``judging`` → ``waiting``，结论作废。"""
    _need(watch, "judging")
    return replace(watch, state="waiting", verdict=None, updated_at=now)


def settled(watch: SilenceWatch, now: datetime) -> SilenceWatch:
    """闸门记了结论：``judging`` → ``settled``。"""
    _need(watch, "judging")
    return replace(watch, state="settled", updated_at=now)


def reported(watch: SilenceWatch, now: datetime) -> SilenceWatch:
    """回报发出：记 ``reported_at`` 并关掉。"""
    _need(watch, "judging", "settled")
    return replace(watch, state="closed", reported_at=now, close_reason="reported",
                   updated_at=now)


__all__ = ["HOLD_REASON_MAX", "LIVE", "SUMMARY_MAX", "SilenceWatch", "WatchState",
           "back_to_waiting", "close", "hold", "judge", "reported", "settled"]
