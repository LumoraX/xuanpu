"""「等我」通知的带期限正文（设计稿第 5.4 节；开工前评审 R5）：实现 W3-0 的 ``DecisionWording``。

每件一条的通知由 W3-0 的 ``DecisionNotices`` 发，本类只给 ``confirm`` 那条的正文：说清到几点、到时打算
怎么办，或为什么只能一直等。判定不是 ``confirm``、或没什么要多说的（管家没说打算、离期限太近）时交回
None，由 W3-0 用缺省「{summary}。这件等你定。」。判定文档与设置都在本上下文里，直接读。
"""

from __future__ import annotations

from typing import TYPE_CHECKING
from zoneinfo import ZoneInfo

from server.contexts.governance.silence.domain.texts import ITEM, NOTICE, lang_of, when_text
from server.kernel.gate.ports import Origin

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable
    from datetime import datetime

    from server.contexts.governance.domain.models import Decision
    from server.contexts.governance.silence.domain.settings import SilenceSettings
    from server.kernel.owner.ports import OwnerProfiles
    from server.kernel.scope import Scope


class SilenceWording:
    """按判定与设置选模板。"""

    def __init__(self, *, settings: Callable[[Scope], Awaitable[SilenceSettings]],
                 profiles: Callable[[], OwnerProfiles], clock: Callable[[], datetime]) -> None:
        """注入设置的读法、主人资料（时区）与时钟。"""
        self._settings = settings
        self._profiles = profiles
        self._clock = clock

    async def body(self, scope: Scope, decision: Decision, *, locale: str) -> str | None:
        """给这件等确认的判定一段正文；不管的交回 None。"""
        if decision.verdict != "confirm":
            return None
        lang = lang_of(locale)
        summary = decision.summary
        if decision.tainted or decision.origin == Origin.EXTERNAL_DERIVED:
            return NOTICE["tainted"][lang].format(summary=summary)
        if decision.answers is not None:
            item = ITEM["invite" if "invite" in decision.action else "message"][lang]
            return NOTICE["answers"][lang].format(summary=summary, item=item)
        if decision.wait_until is not None and decision.on_silence in ("do", "skip"):
            tz = ZoneInfo((await self._profiles().profile(scope)).timezone)
            when = when_text(decision.wait_until, tz=tz, now=self._clock(), lang=lang)
            return NOTICE[decision.on_silence][lang].format(summary=summary, when=when)
        if not (await self._settings(scope)).enabled:
            return NOTICE["off"][lang].format(summary=summary)
        return None


__all__ = ["SilenceWording"]
