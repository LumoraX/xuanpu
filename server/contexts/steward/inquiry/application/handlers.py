"""本线的事件处理器（一个名字 ``steward.inquiry``，按事件类型分派）。"""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from server.contexts.steward.inquiry.application.background import Background
    from server.contexts.steward.inquiry.application.research import Research
    from server.contexts.steward.inquiry.application.watch import Watcher
    from server.kernel.events.envelope import EventEnvelope

SUBSCRIBED = ("steward.InquiryOpened", "workflow.TimerFired", "workshop.JobAccepted",
              "workshop.JobFailed")
"""订阅的事件。"""


class InquiryHandlers:
    """后台查证、盯着到点、调研回来。"""

    def __init__(self, *, background: Background, watcher: Watcher, research: Research) -> None:
        """注入三个处理者。"""
        self._background = background
        self._watcher = watcher
        self._research = research

    async def __call__(self, envelope: EventEnvelope) -> None:
        """按事件类型分派；别的不理。"""
        if envelope.type == "steward.InquiryOpened":
            await self._background.on_opened(envelope)
        elif envelope.type == "workflow.TimerFired":
            await self._watcher.on_timer(envelope)
        elif envelope.type in ("workshop.JobAccepted", "workshop.JobFailed"):
            await self._research.on_job(envelope)


__all__ = ["SUBSCRIBED", "InquiryHandlers"]
