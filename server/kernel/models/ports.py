"""模型网关与用量的端口（规范第 7.2 节，真实现归 L10）。

现在只有闸门请求要用的 ``UsagePurpose``；网关、预算与计量的协议由 W0b 第 9 步补全。
"""

from __future__ import annotations

from enum import StrEnum


class UsagePurpose(StrEnum):
    """用途决定快到上限时停不停（产品目标第 5 节）。"""

    OWNER_TASK = "owner_task"
    """主人交代的事，及其回报、对主人承诺的跟进、等主人定的事：永远不停（要带 commission_id）。"""
    PROACTIVE = "proactive"
    """晨报、定时检查：快到上限先停。"""
    VERIFICATION = "verification"
    """查证：快到上限先停。"""
    ARTISAN = "artisan"
    """匠人干活。"""
    ONBOARDING = "onboarding"
    """初次见面的引导。"""
