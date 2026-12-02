"""事件骨干共用的时间工具：生产时钟与定宽 UTC 时间串。

落库的时间（定时的 ``at``、分发游标的 ``next_attempt_at``、通知文档的 ``at``）一律存成
定宽 UTC 字符串 ``%Y-%m-%dT%H:%M:%S.%fZ``：字典序即时间序，查询按字符串排序就是按时间排序。
读回只认这一种写法（没有旧数据要兼容），写法不对直接抛 ``ValueError``。
"""

from __future__ import annotations

from datetime import UTC, datetime

__all__ = ["UTC_FORMAT", "format_utc", "parse_utc", "utc_now"]

UTC_FORMAT = "%Y-%m-%dT%H:%M:%S.%fZ"
"""定宽 UTC 时间格式：微秒补齐六位、以 ``Z`` 结尾。"""


def utc_now() -> datetime:
    """生产时钟：带时区的当前 UTC 时间（组合根与接口共用这一个）。"""
    return datetime.now(UTC)


def format_utc(at: datetime) -> str:
    """带时区的时间换成 UTC 后写成定宽字符串；不带时区抛 ``ValueError``。"""
    if at.tzinfo is None:
        raise ValueError("时间必须带时区")
    return at.astimezone(UTC).strftime(UTC_FORMAT)


def parse_utc(text: str) -> datetime:
    """定宽字符串还原成带时区（UTC）的时间；写法不对抛 ``ValueError``。"""
    return datetime.strptime(text, UTC_FORMAT).replace(tzinfo=UTC)
