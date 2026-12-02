"""出发窗口计算：到达时间倒推，叠加通行耗时、方式缓冲、天气缓冲、安全余量与额外缓冲。

参数（按位置传入）：目标到达 ISO 时刻、通行秒数、出行方式、天气、IANA 时区、当前 ISO 时刻、
额外缓冲分钟、提前提醒分钟。输出一行 JSON。
"""

from __future__ import annotations

import json
import sys
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

SAFETY_MINUTES = 10
# 出行方式缓冲：驾车含停车，专车含司机落位
MODE_BUFFER = {"driving": 10, "chauffeur": 15, "transit": 10, "walking": 5}
# 天气缓冲：按现象关键字匹配，先匹配的优先
WEATHER_BUFFER = (("暴", 20), ("大雨", 20), ("雪", 20), ("中雨", 15), ("雾", 10), ("雨", 10))


def weather_buffer(weather: str) -> int:
    """按天气现象返回缓冲分钟数；晴、多云等不加缓冲。"""
    for keyword, minutes in WEATHER_BUFFER:
        if keyword in weather:
            return minutes
    return 0


def compute(argv: list[str]) -> dict[str, object]:
    """按命令行参数计算建议出发与提醒时间。"""
    target_raw, seconds_raw, mode, weather, tz_name, now_raw = argv[:6]
    extra = int(argv[6]) if len(argv) > 6 else 0
    remind_before = int(argv[7]) if len(argv) > 7 else 15
    if mode not in MODE_BUFFER:
        raise ValueError(f"不支持的出行方式：{mode}")
    zone = ZoneInfo(tz_name)
    target = datetime.fromisoformat(target_raw).astimezone(zone)
    now = datetime.fromisoformat(now_raw).astimezone(zone)
    travel = (int(seconds_raw) + 59) // 60  # 通行耗时向上取整到分钟
    mode_buffer = MODE_BUFFER[mode]
    w_buffer = weather_buffer(weather)
    total = travel + mode_buffer + w_buffer + SAFETY_MINUTES + extra
    departure = target - timedelta(minutes=total)
    reminder = departure - timedelta(minutes=remind_before)
    if now > departure:
        status = "late"
    elif now >= reminder:
        status = "tight"
    else:
        status = "ok"
    return {
        "status": status,
        "recommended_departure_hm": departure.strftime("%H:%M"),
        "recommended_reminder_hm": reminder.strftime("%H:%M"),
        "recommended_departure_iso": departure.isoformat(),
        "recommended_reminder_iso": reminder.isoformat(),
        "breakdown": {
            "travel_minutes": travel,
            "mode_buffer_minutes": mode_buffer,
            "weather_buffer_minutes": w_buffer,
            "safety_buffer_minutes": SAFETY_MINUTES,
            "extra_buffer_minutes": extra,
            "total_minutes": total,
        },
    }


if __name__ == "__main__":
    print(json.dumps(compute(sys.argv[1:]), ensure_ascii=False))
