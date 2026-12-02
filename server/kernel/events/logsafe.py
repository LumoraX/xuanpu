"""不泄露内容的出错日志：只记异常类名，调用帧只记在 DEBUG。

异常消息可能带着事件或定时的内容（例如 payload 校验失败时 pydantic 会带上 ``input_value``），
所以分发器、定时器与事件映射记错时都不用 ``exc_info`` / ``logger.exception`` / ``str(exc)``，
统一经这里：正文加上异常类名，按调用方给的级别记；调用帧（只有文件、行号与源码行，没有消息）
另记一条 DEBUG。
"""

from __future__ import annotations

import logging
import traceback

__all__ = ["log_error"]


def log_error(logger: logging.Logger, level: int, message: str, *args: object,
              exc: BaseException) -> None:
    """记一条出错日志：``message % args`` 后面加上异常类名，不带异常消息。"""
    logger.log(level, message + "（%s）", *args, type(exc).__name__)
    if logger.isEnabledFor(logging.DEBUG):
        logger.debug("上一条的调用帧（不含异常消息）：\n%s",
                     "".join(traceback.format_tb(exc.__traceback__)))
