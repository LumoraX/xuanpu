"""「等我」的通知（W3-0 契约稿第 3.3 节末；开工前评审 R5）：每个 ``DecisionRequested`` 一条。

第二版开着时由组合模块 ``server/composition/gate.py`` 登记为 ``governance.DecisionRequested`` 的处理器
``governance.decision_notice``；第二版关着不登记，第一版行为不变。等确认的（``confirm``）与结果不明的
（``unknown_outcome``）都发恰好一条 ``kind="decision"``、带判定号的通知：不算主动、不占每天三次；
``merge`` 取缺省真，事件重投时同一 ``(kind, ref)`` 未读的第二条由通知线合并掉。

``confirm`` 的正文先问登记的措辞扩展 ``DecisionWording``（N3 给带期限的文案），按登记先后第一个交回
非空的为准；都交回空或一个都没登记时用缺省正文。
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Protocol

from server.contexts.governance.adapters.documents import GovernanceDocuments
from server.kernel.notify.ports import Notification

if TYPE_CHECKING:
    from collections.abc import Callable

    from server.contexts.governance.application import Provider
    from server.contexts.governance.domain.models import Decision
    from server.kernel.events.envelope import EventEnvelope
    from server.kernel.notify.ports import Notifier
    from server.kernel.owner.ports import OwnerProfiles
    from server.kernel.scope import Scope, ScopeIssuer
    from server.kernel.storage.ports import Storage

__all__ = ["HANDLER_NAME", "DecisionNotices", "DecisionWording"]

logger = logging.getLogger(__name__)

HANDLER_NAME = "governance.decision_notice"
"""处理器名，也是签发系统作用域时的执行者 id。"""

_TITLE = {"zh": "等你定", "en": "Needs your decision"}
_CONFIRM = {"zh": "{summary}。这件等你定。", "en": "{summary}. Waiting for your decision."}
_UNKNOWN = {"zh": "{summary}：不确定办成没有，已停下等你看。",
            "en": "{summary}: not sure it went through; stopped for you to check."}


class DecisionWording(Protocol):
    """「等我」通知正文的措辞扩展（N3 实现带期限的文案；同在治理上下文）。"""

    async def body(self, scope: Scope, decision: Decision, *, locale: str) -> str | None:
        """给这件等确认的判定一段正文；不管这件就交回 None。"""
        ...


def _lang(locale: str) -> str:
    """主人语言是中文用中文，否则用英文（与通知邮件同一规则）。"""
    return "zh" if locale.lower().startswith("zh") else "en"


class DecisionNotices:
    """每个 ``DecisionRequested`` 发一条「等我」通知；判定已不在等就什么都不发。"""

    def __init__(self, *, storage: Provider[Storage], notifier: Provider[Notifier],
                 profiles: Provider[OwnerProfiles],
                 wordings: Callable[[], tuple[DecisionWording, ...]],
                 issuer: Provider[ScopeIssuer]) -> None:
        """注入存储、通知线、主人资料、措辞扩展（处理时现取）与作用域签发器（均延迟取）。"""
        self._storage = storage
        self._notifier = notifier
        self._profiles = profiles
        self._wordings = wordings
        self._issuer = issuer
        self._docs = GovernanceDocuments()

    async def on_requested(self, envelope: EventEnvelope) -> None:
        """处理一条 ``governance.DecisionRequested``。

        主人不是 active 时签发抛 ``OwnerInactive``、通知线抛的异常，都照常往外抛，由事件框架退避
        重投；载荷缺键抛 ``KeyError``。
        """
        decision_id: str = envelope.payload["decision_id"]
        kind: str = envelope.payload["kind"]
        scope = await self._issuer().system(envelope.owner_id, actor_id=HANDLER_NAME)
        found = await self._docs.decision(self._storage().documents, scope, decision_id)
        if found is None:
            # 判定只在了结后才会被清理掉；文档不在了就是早已不在等，明说跳过
            logger.warning("判定 %s 已不在，跳过「等我」通知", decision_id)
            return
        decision = found[0]
        if decision.resolution is not None:
            return
        locale = (await self._profiles().profile(scope)).locale
        body = await self._body(scope, decision, kind=kind, locale=locale)
        await self._notifier().notify(scope, Notification(
            kind="decision", urgency="interrupt", title=_TITLE[_lang(locale)], body=body,
            ref=decision_id, proactive=False))

    async def _body(self, scope: Scope, decision: Decision, *, kind: str, locale: str) -> str:
        """按 ``kind`` 拼正文：结果不明用固定句；等确认先问措辞扩展，再用缺省句。

        Raises:
            ValueError: 不认识的 ``kind``。
        """
        lang = _lang(locale)
        if kind == "unknown_outcome":
            return _UNKNOWN[lang].format(summary=decision.summary)
        if kind != "confirm":
            raise ValueError(f"不认识的「等我」种类：{kind!r}")
        for wording in self._wordings():
            text = await wording.body(scope, decision, locale=locale)
            if text:
                return text
        return _CONFIRM[lang].format(summary=decision.summary)
