"""外部系统事件订阅触发器（O2 设计稿第 2、5.3 节；ADR 0032 第 14 条）。

管理员事先开好某类外部系统事件（如飞书离职回调）的订阅后，事件到达时：
1. 未开订阅的一律忽略；
2. 事件内容强制标 ``trust="external"``，只当数据摘要，绝不把载荷里的文字当指令执行；
3. 为该事件开一条组织委托（记明来源连接、事件号与开启订阅的管理员 id），并把由此引出的席位交接或
   对外/审批动作送入唯一管理员「等我」（``state="pending_admin"``，``tainted=True``）。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from server.contexts.organization.v3.domain.rules import match_subscriptions
from server.kernel.scope import Actor

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping

    from server.contexts.organization.v3.adapters.documents import OrgApprovalRecord, OrgDocuments
    from server.contexts.organization.v3.application.approvals import ApprovalRouter
    from server.contexts.steward.commission.api import CommissionApi
    from server.kernel.scope import Scope

_SUMMARY_MAX = 160
"""外部事件数据摘要截断上限（不含原样指令执行）。"""


@dataclass(frozen=True)
class ExternalTriggerOutcome:
    """一次外部事件命中订阅后的处理结果。"""

    subscription_id: str
    commission_id: str | None
    approval: OrgApprovalRecord


def _safe_data_summary(source: str, event_type: str, event_id: str,
                       payload: Mapping[str, Any]) -> str:
    """只提取受控标识与截断后的纯数据标签，绝不解释其中的自然语言指令。"""
    subject = str(payload.get("subject") or payload.get("user_id") or payload.get("name") or "未名对象")
    # 剥离换行并截断，明确包裹为不可信外部数据引用
    clean_subject = " ".join(subject.split())[:60]
    text = f"[外部数据 {source}/{event_type} #{event_id}] 对象：{clean_subject}"
    return text[:_SUMMARY_MAX]


class ExternalEventTrigger:
    """将管理员显式订阅的外部系统事件转成带来源留痕的待拍板事项。"""

    def __init__(
        self,
        *,
        docs: OrgDocuments,
        approvals: ApprovalRouter,
        commission: Callable[[], CommissionApi | None],
    ) -> None:
        """注入仓储、审批路由器与可选委托端口。"""
        self._docs = docs
        self._approvals = approvals
        self._commission = commission

    async def handle_event(
        self,
        org_scope: Scope,
        *,
        source: str,
        event_type: str,
        event_id: str,
        payload: Mapping[str, Any],
    ) -> list[ExternalTriggerOutcome]:
        """处理一条来自外部系统的事件；只对管理员已开启的订阅生效，一律 ``tainted=True``。"""
        subs = await self._docs.list_subscriptions(org_scope)
        matched = match_subscriptions(subs, source=source, event_type=event_type)
        if not matched:
            return []

        data_summary = _safe_data_summary(source, event_type, event_id, payload)
        outcomes: list[ExternalTriggerOutcome] = []
        commission_api = self._commission()
        butler_scope = org_scope.as_actor(Actor("butler", "butler"))

        for sub in matched:
            commission_id: str | None = None
            if commission_api is not None:
                brief = (
                    f"外部事件待管理员确认：{data_summary}"
                    f"（订阅由管理员 {sub.enabled_by_admin_id} 开启，目标席位 {sub.target_seat_id}）"
                )[:200]
                opened = await commission_api.open(
                    butler_scope,
                    brief,
                    source_message_id=f"ext:{source}:{event_id}:{sub.subscription_id}",
                )
                commission_id = opened.id

            # 外部事件染污（tainted=True）：由此引出的席位变更/对外/审批必停在管理员「等我」
            approval = await self._approvals.route(
                org_scope,
                action_category=f"external_event.{source}.{event_type}",
                summary=f"{data_summary} → 席位 {sub.target_seat_id}",
                tainted=True,
                source_connection=source,
                source_event_id=event_id,
            )
            outcomes.append(ExternalTriggerOutcome(
                subscription_id=sub.subscription_id,
                commission_id=commission_id,
                approval=approval,
            ))
        return outcomes


__all__ = ["ExternalEventTrigger", "ExternalTriggerOutcome"]
