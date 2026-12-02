"""当前登录会话：``require_scope`` 认出会话后放进来，命令处理函数从这里读。

不在登录请求里（如管家调用）时为 ``None``，需要会话的命令据此拒绝。
"""

from __future__ import annotations

from contextvars import ContextVar
from dataclasses import dataclass
from datetime import datetime  # noqa: TC003 —— dataclass 字段标注


@dataclass(frozen=True)
class CurrentSession:
    """当前请求所属的登录会话。

    Attributes:
        token_hash: 会话令牌的摘要（库里只存它）。
        created_at: 会话建立时间（UTC）。
    """

    token_hash: str
    created_at: datetime


current_session: ContextVar[CurrentSession | None] = ContextVar("xp_current_session", default=None)
"""当前上下文里的登录会话；缺省 ``None``。"""
