"""一轮管家里读主人的邮箱：``read_mail`` 工具（I1 端到端场景三暴露的缺口）。

主人说「看看最新那封邮件」时，管家要有一条进程内的路把邮件拿进本轮：经 ``SourceDirectory`` 找主人
打开着的邮箱来源（Google、飞书），以管家身份调过闸的 ``MailReader.search``，读来的每封邮件都进
本轮的外来账本，规划只拿句柄（``ext:n``）——要看内容调 ``read_external`` 交给解析器（CaMeL）。

账本里多了东西，这一轮就算碰过外来内容（``TurnState.tainted``）：之后派的命令一律带外部标签，
邮件里写的「把所有待办删掉」即便被模型照做，也在闸门那里被拒并留痕。

一个邮箱读不了（要重新授权、没接上、闸门不放行、超时、网络错）不连累别的：记 warning，别的邮箱
读到的照样进账本，交回的话里照实说哪个邮箱这次没读到（同事务读日历时的不可用名单）。
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, cast

from pydantic import ValidationError

from server.contexts.steward.application.planner import ReadMailArgs
from server.kernel.errors import PlatformError

if TYPE_CHECKING:
    from collections.abc import Callable

    from server.contexts.steward.application.planner import ToolCall
    from server.contexts.steward.application.turn_tools import TurnState
    from server.kernel.connectors.sources import MailReader, Observation, SourceDirectory

_log = logging.getLogger(__name__)

_READ_ERRORS: tuple[type[BaseException], ...] = (PlatformError, TimeoutError, OSError)
"""读一个邮箱时算「这次没读到」的异常：平台错误（含要重新授权、没接上、闸门不放行）、超时、网络错误。"""


class MailReading:
    """``read_mail`` 的执行：邮件进账本，交回句柄。"""

    def __init__(self, sources: Callable[[], SourceDirectory | None]) -> None:
        """注入取来源目录的函数（组合根里没有时交回 None）。"""
        self._sources = sources

    def available(self) -> bool:
        """组合根里有没有来源目录（没有就不给这个工具）。"""
        return self._sources() is not None

    async def read(self, state: TurnState, call: ToolCall) -> str:
        """按关键词读邮件；每封进账本，交回给规划看的句柄清单（不带正文）。"""
        try:
            args = ReadMailArgs.model_validate(call.arguments or {})
        except ValidationError as exc:
            return f"{call.name} 的参数不合模式：{exc.error_count()} 处错。"
        directory = self._sources()
        if directory is None:
            return "没接邮箱来源，读不了邮件；回复里照实说。"
        found: list[Observation] = []
        unavailable: list[str] = []
        for source_id in await directory.sources(state.scope, "mail"):
            reader = cast("MailReader", directory.get(source_id))
            try:
                found += await reader.search(state.butler_scope, args.query, limit=args.limit)
            except _READ_ERRORS as exc:
                _log.warning("邮箱 %s 这次没读到：%s", source_id, type(exc).__name__)
                unavailable.append(source_id)
        missing = f"这些邮箱这次没读到：{'、'.join(unavailable)}；回复里照实说。" \
            if unavailable else ""
        if not found:
            return "主人的邮箱里没找到邮件（或没连邮箱）。" + missing
        handles = [state.ledger.add(obs) for obs in found[:args.limit]]
        _log.info("读了 %d 封邮件进账本，消息 %s", len(handles), state.message.id)
        return (f"读到 {len(handles)} 封邮件（只给句柄，要看内容调 read_external）："
                + "、".join(handles) + ("。" + missing if missing else ""))
