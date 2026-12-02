"""舞台：把事件日志里管家与匠人的真实动作映射成给主人看的一句话。"""

from __future__ import annotations

from server.contexts.experience.stage.mapping import STAGE_RULES, stage_event, stage_locale
from server.contexts.experience.stage.service import StageService

__all__ = ["STAGE_RULES", "StageService", "stage_event", "stage_locale"]
