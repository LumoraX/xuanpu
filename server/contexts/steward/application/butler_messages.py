"""管家自己起意写进对话的话（跟进、匠人回报、事件里发现的事），以及读别线事件载荷的小工具。

一轮对话的回复由对话服务写；这里写的是**不回应某句主人的话**的管家消息：``reply_to`` 为空，
连同 ``ReplySent`` 一起以管家执行者的作用域写进同一个事务（舞台投影只认管家与匠人的执行者）。

别线的事件载荷按显式的 pydantic 模型读：缺了必填字段就记 WARNING 并跳过这条事件，
不拿缺省值糊过去（AGENTS.md：禁止 silent fallback）。
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING

from pydantic import BaseModel, ValidationError
from ulid import ULID

from server.contexts.steward.adapters.documents import PendingEvent
from server.contexts.steward.application.acting import BUTLER
from server.contexts.steward.domain.messages import Message, message_json
from server.contexts.steward.events import ReplySent
from server.kernel.scope import OWNER_LABEL

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence
    from datetime import datetime

    from server.contexts.steward.adapters.documents import StewardDocuments
    from server.contexts.steward.domain.messages import Card
    from server.kernel.events.envelope import EventEnvelope
    from server.kernel.scope import Label, Scope

_log = logging.getLogger(__name__)


def new_message_id() -> str:
    """新消息 id：``msg_`` 加 ULID（与对话服务同一种写法）。"""
    return f"msg_{ULID()}"


async def post_butler_message(docs: StewardDocuments, scope: Scope, *, text: str,
                              clock: Callable[[], datetime], proactive: bool,
                              cards: Sequence[Card] = (),
                              commission_ids: Sequence[str] = (),
                              label: Label = OWNER_LABEL,
                              asks_owner: bool = False,
                              message_id: str | None = None) -> Message:
    """以管家的身份往对话里写一条话，并在同一事务里发 ``ReplySent``（``reply_to`` 为空）。

    Args:
        docs: 管家的文档读写。
        scope: 主人或系统的作用域；写入时一律换成管家执行者。
        text: 给主人看的话。
        clock: 取当前时间。
        proactive: 没人交代、管家自己要说的（晨报、事件里发现的事）为真；交代过的事的回报与
            对主人承诺的跟进为假。
        cards: 卡片。
        commission_ids: 相关的委托。
        label: 这条话用到的数据的标签（引了外来内容就如实标 external）。
        asks_owner: 这条话是否在向主人提问。
        message_id: 确定的消息 id（重投时据此认出已经说过）；缺省新起一个。
    """
    message = Message(id=message_id or new_message_id(), role="butler", text=text, at=clock(),
                      attachments=(), commission_ids=tuple(commission_ids), cards=tuple(cards),
                      label=label, n=0, asks_owner=asks_owner, proactive=proactive, reply_to=None)
    sent = ReplySent(message_id=message.id, reply_to=None,
                     card_kinds=[c["kind"] for c in message_json(message)["cards"]],
                     asks_owner=asks_owner, proactive=proactive)
    return await docs.append_message(
        scope.as_actor(BUTLER), message,
        events=[PendingEvent("steward.ReplySent", sent.model_dump())])


def read_payload[M: BaseModel](model: type[M], envelope: EventEnvelope) -> M | None:
    """按 ``model`` 读事件载荷；不合（缺必填字段、类型不对）记 WARNING 交回 None，由调用方跳过。

    日志只记事件类型、序号与出错的字段路径，不记载荷内容。
    """
    try:
        return model.model_validate(envelope.payload)
    except ValidationError as exc:
        where = "、".join(".".join(str(p) for p in e["loc"]) or "(根)"
                         for e in exc.errors(include_input=False))
        _log.warning("事件 %s（主人 %s，seq %s）的载荷不合预期（%s），跳过", envelope.type,
                     envelope.owner_id, envelope.seq, where)
        return None
