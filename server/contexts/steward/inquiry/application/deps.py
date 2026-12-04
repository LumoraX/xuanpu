"""查证各处理器共用的依赖与小工具（定时键、主人本地日、系统作用域）。"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime, time, timedelta
from typing import TYPE_CHECKING
from zoneinfo import ZoneInfo

from server.kernel.scope import Actor

if TYPE_CHECKING:
    from collections.abc import Callable

    from server.contexts.steward.inquiry.application.search import PolicySource, ScrubbedSearch
    from server.kernel.config_sections.v2_inquiry import InquirySection
    from server.kernel.owner.ports import OwnerProfiles
    from server.kernel.scope import Scope, ScopeIssuer
    from server.kernel.storage.ports import Storage
    from server.kernel.workflow.ports import Scheduler

HANDLER = "steward.inquiry"
"""本线事件处理器与系统作用域的执行者 id。"""
WATCH_TOPIC = "steward.inquiry.watch"
"""「盯着」的定时主题。"""
BUTLER = Actor("butler", "butler")


def timer_key(inquiry_id: str) -> str:
    """「盯着」的定时键。"""
    return f"inquiry:{inquiry_id}"


def due_payload(inquiry_id: str, at: datetime) -> dict[str, str]:
    """「盯着」定时的载荷：查证号与这一次约定的时刻（UTC ISO；对得上才处理，重投只查一次）。"""
    return {"inquiry_id": inquiry_id, "at": at.astimezone(UTC).isoformat()}


@dataclass(frozen=True)
class InquiryDeps:
    """共用依赖：存储、调度、主人资料、作用域签发、清洗依据与搜索、配置段、时钟。"""

    storage: Callable[[], Storage]
    scheduler: Callable[[], Scheduler]
    profiles: Callable[[], OwnerProfiles]
    issuer: Callable[[], ScopeIssuer]
    policies: PolicySource
    search: ScrubbedSearch
    section: InquirySection
    clock: Callable[[], datetime]

    async def system(self, owner_id: str) -> Scope:
        """本线处理器用的系统作用域。"""
        return await self.issuer().system(owner_id, actor_id=HANDLER)  # type: ignore[arg-type]

    async def today_start(self, scope: Scope) -> datetime:
        """主人本地今天零点（带时区）。"""
        tz = ZoneInfo((await self.profiles().profile(scope)).timezone)
        local = self.clock().astimezone(tz)
        return datetime.combine(local.date(), time(0), tzinfo=tz)

    def interval(self) -> timedelta:
        """「盯着」两次检查的间隔。"""
        return timedelta(hours=self.section.watch_min_interval_hours)


__all__ = ["BUTLER", "HANDLER", "WATCH_TOPIC", "InquiryDeps", "due_payload", "timer_key"]
