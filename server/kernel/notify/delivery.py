"""投递：处理 ``notify.deliver`` 定时到点（L11 设计稿第 5.5 节）。

到点时（``workflow.TimerFired``，topic ``notify.deliver``）：

1. 取投递记录；静默结束的合并投递（``quiet-YYYYMMDDHHMM:<渠道>``）第一次到点时现建，收进渠道状态为
   ``quiet``、等到这时的通知；
2. 终态（``done``、``failed``、``unknown``、``skipped``）直接返回——重投的事件不重做；
3. 停在 ``sending``：上一次发到一半进程没了（或处理被取消），结果不明。标 ``unknown``、留痕，
   **不重发**（「结果不明时停下等人，不偷偷重做」）；
4. 主人在线、或相关通知都已读：标 ``skipped``，不发；
5. 过闸（``OUTWARD``、``target="self"``、``BUTLER_DRAFTED``，幂等键是投递号）；不放行标 ``failed``；
6. 标 ``sending``、发送、``Gate.record`` 留痕、发 ``notify.DeliveryFinished``。可重试的错误按
   1 分钟、5 分钟、30 分钟、2 小时重排，最多 5 次；别的异常记 ERROR、按结果不明收口。

启动时 ``reconcile`` 给停在 ``scheduled`` / ``retry_wait`` 的投递记录、以及渠道状态是 ``quiet`` 的
通知补排定时器（同 key 改期是幂等的），补上「提交了通知、还没排上定时器」时进程没了的空隙。

第二版推送（N6 设计稿第 5.3 节）：``web_push`` 一次尝试发给几台。第一次标 ``sending`` 时记
``started_at``；发送交给 ``WebPush.attempt``，逐台结果写进投递记录的 ``targets``（与收口同一事务），
重试只发给仍是 ``pending`` 的几台；``Retry-After`` 比退避长时取它。留痕的回执只有台数
（``web_push:k/n``），不含 endpoint。
"""

from __future__ import annotations

import logging
from datetime import timedelta
from typing import TYPE_CHECKING, Any, Literal, cast

from server.kernel.events.clock import format_utc, parse_utc
from server.kernel.gate.ports import EffectClass, GateRequest, Origin
from server.kernel.notify.channels import ACTIONS, SUMMARIES
from server.kernel.notify.email import DeliveryError
from server.kernel.notify.events import NOTIFY_LABEL
from server.kernel.notify.notifier import (
    CHANNELS,
    DELIVER_TOPIC,
    DELIVERY,
    NOTIFICATION,
    PUSH_CHANNEL,
    batch_id,
    new_delivery,
    timer_key,
)
from server.kernel.notify.push.fanout import Attempt
from server.kernel.notify.wallclock import local_now
from server.kernel.scope import OwnerInactive
from server.kernel.storage.ports import VersionConflict
from server.kernel.workflow.events import TimerFired

if TYPE_CHECKING:
    from collections.abc import Callable
    from datetime import datetime

    from server.kernel.events.envelope import EventEnvelope
    from server.kernel.events.ports import PresenceTracker
    from server.kernel.gate.ports import Gate
    from server.kernel.notify.channels import Channels
    from server.kernel.notify.notifier import Channel
    from server.kernel.owner.ports import OwnerProfiles
    from server.kernel.scope import Scope, ScopeIssuer
    from server.kernel.storage.ports import Document, Storage
    from server.kernel.workflow.ports import Scheduler

logger = logging.getLogger(__name__)

DELIVERY_HANDLER = "notify.delivery"
"""处理器名，也是系统执行者的 id。"""
BACKOFF_SECONDS = (60, 300, 1800, 7200)
"""第 1–4 次可重试的失败之后各等多久。"""
MAX_ATTEMPTS = 5
"""最多发几次。"""
TERMINAL = frozenset({"done", "failed", "unknown", "skipped"})
"""投递记录的终态。"""
_PAGE = 100

type Outcome = Literal["done", "failed", "unknown"]


class DeliveryHandler:
    """``workflow.TimerFired`` 的处理器：只认 ``notify.deliver``。"""

    def __init__(self, *, storage: Storage, issuer: ScopeIssuer, gate: Gate,
                 presence: PresenceTracker, profiles: OwnerProfiles, scheduler: Scheduler,
                 channels: Channels, now: Callable[[], datetime]) -> None:
        """注入端口、渠道与时钟。"""
        self._storage = storage
        self._issuer = issuer
        self._gate = gate
        self._presence = presence
        self._profiles = profiles
        self._scheduler = scheduler
        self._channels = channels
        self._now = now
        # 推送生效时静默批次与对账也要认 web_push
        self._names: tuple[Channel, ...] = CHANNELS if channels.push is None else (
            *CHANNELS, PUSH_CHANNEL)

    async def __call__(self, envelope: EventEnvelope) -> None:
        """到点：取（或现建）投递记录，按状态机往下走一步。"""
        if envelope.type != "workflow.TimerFired":
            return
        fired = TimerFired.model_validate(envelope.payload)
        if fired.topic != DELIVER_TOPIC:
            return
        scope = await self._issuer.system(envelope.owner_id, actor_id=DELIVERY_HANDLER)
        delivery_id = str(fired.payload["delivery_id"])
        doc = await self._storage.documents.get(scope, DELIVERY, delivery_id)
        if doc is None and fired.payload.get("batch"):
            doc = await self._open_batch(scope, delivery_id)
        if doc is None:
            logger.debug("投递记录不存在，跳过：%s", delivery_id)
            return
        await self._step(scope, doc)

    async def _open_batch(self, scope: Scope, delivery_id: str) -> Document | None:
        """建静默结束的合并投递：收进渠道状态为 ``quiet``、已到时候的通知；一条都没有就不建。"""
        channel = delivery_id.rsplit(":", 1)[1]
        now = self._now()
        due = await self._all(scope, NOTIFICATION, {
            channel: "quiet", "quiet_until": {"$lte": format_utc(now)}}, order_by="at")
        if not due:
            return None
        body = new_delivery(delivery_id, cast("Channel", channel), [d.id for d in due], now)
        try:
            async with self._storage.unit_of_work(scope) as uow:
                await uow.documents.put(scope, DELIVERY, delivery_id, body, label=NOTIFY_LABEL,
                                        expected_version=None)
        except VersionConflict:
            logger.debug("合并投递已由前一次处理建好：%s", delivery_id)
        return await self._storage.documents.get(scope, DELIVERY, delivery_id)

    async def _step(self, scope: Scope, doc: Document) -> None:
        """按投递记录的状态往下走。"""
        state = doc.body["state"]
        if state in TERMINAL:
            return
        if state == "retry_wait" and self._now() < parse_utc(doc.body["at"]):
            return  # 旧的到点事件被重投：退避还没到，交给新排的定时器
        if state == "sending":
            # 上一次发到一半：发没发出去不清楚，不重发
            await self._record(scope, doc.body.get("decision_id"), "unknown", None)
            await self._close(scope, doc, "unknown", "interrupted")
            return
        items = await self._unread(scope, doc.body["notification_ids"])
        online = bool(items) and await self._presence.online(scope)
        if online and await self._recheck_later(scope, doc):
            return
        if not items or online:
            await self._close(scope, doc, "skipped", None)
            return
        channel = doc.body["channel"]
        not_ready = await self._channels.ready(scope, channel, doc.body)
        if not_ready is not None:
            await self._close(scope, doc, "failed", not_ready)
            return
        decision = await self._gate.decide(GateRequest(
            scope=scope, effect=EffectClass.OUTWARD, action=ACTIONS[channel], target="self",
            input_labels=(NOTIFY_LABEL,), origin=Origin.BUTLER_DRAFTED,
            summary=SUMMARIES[channel], change="create",
            # 每次尝试是一次单独的发送：键带上第几次，重试不会认成上一次已收口的判定
            idempotency_key=f"{doc.id}#{int(doc.body['attempts']) + 1}"))
        if decision.verdict != "allow":
            await self._close(scope, doc, "failed", "gate_denied")
            return
        sending = await self._update(scope, doc,
                                     **await self._sending(scope, doc, decision.decision_id))
        if channel == PUSH_CHANNEL:
            await self._send_push(scope, sending, items, decision.decision_id)
            return
        await self._send(scope, sending, items, decision.decision_id)

    async def _recheck_later(self, scope: Scope, doc: Document) -> bool:
        """页面刚关的复查（只有推送生效时排的、带 ``recheck`` 的投递）：到点仍算在线，但最近一次
        连上或断开就在 ``recheck_seconds`` 之内——可能只是断开后的宽限还没过——再排一次，只排这一次。

        页面一直开着时最近一次连上早于这个窗口，照常 ``skipped``。
        """
        push = self._channels.push
        if push is None or not doc.body.get("recheck") or doc.body["state"] != "scheduled":
            return False
        seen = await self._presence.last_seen(scope)
        window = timedelta(seconds=push.recheck_seconds)
        if seen is None or self._now() - seen >= window:
            return False
        at = seen + window
        await self._update(scope, doc, recheck=False, at=format_utc(at))
        await self._scheduler.schedule(scope, key=timer_key(doc.id), at=at, topic=DELIVER_TOPIC,
                                       payload={"delivery_id": doc.id})
        return True

    async def _sending(self, scope: Scope, doc: Document, decision_id: str) -> dict[str, Any]:
        """标 ``sending`` 时改的几项。

        推送第一次尝试另记开始时刻（量 A9 的排队段），并在发出之前把当时的订阅号写成 ``pending``：
        浏览器的回执可能先于收口到，要有这台才认。
        """
        changes: dict[str, Any] = {"state": "sending", "attempts": int(doc.body["attempts"]) + 1,
                                   "decision_id": decision_id}
        push = self._channels.push
        if push is not None and doc.body["channel"] == PUSH_CHANNEL \
                and doc.body.get("started_at") is None:
            changes["started_at"] = format_utc(self._now())
            changes["targets"] = await push.initial_targets(scope)
        return changes

    async def _send_push(self, scope: Scope, doc: Document, items: list[dict[str, Any]],
                         decision_id: str) -> None:
        """推送：一次尝试发给仍待发的几台，按结论收口或重排。"""
        push = self._channels.push
        if push is None:
            raise RuntimeError("没有推送渠道却到了推送分支")  # ready 已核过，到不了这里
        attempts = int(doc.body["attempts"])
        try:
            result = await push.attempt(scope, doc.body, items,
                                        can_retry=attempts < MAX_ATTEMPTS)
        except Exception as exc:
            # 不认识的异常：可能已经推出去了，按结果不明收口，不重发。只记异常的类型：
            # 第三方库的异常文字里可能带着 endpoint 全文，不能进日志
            logger.error("推送投递 %s 出了意外（%s），按结果不明处理", doc.id, type(exc).__name__)
            result = Attempt("unknown", "unexpected", None, dict(doc.body.get("targets") or {}))
        await self._finish_push(scope, doc, result, decision_id, attempts)

    async def _finish_push(self, scope: Scope, doc: Document, result: Attempt,
                           decision_id: str, attempts: int) -> None:
        """按一次推送尝试的结论留痕并收口（``targets`` 与投递记录同一事务写）。

        发的同时浏览器回执可能已经改过这条投递记录（只写 ``received_at``）：收口前重读、把回执并进
        这次的 ``targets``，版本冲突就再读一次。
        """
        outcome = "failed" if result.outcome == "retry" else result.outcome
        await self._record(scope, decision_id, outcome,
                           result.receipt if outcome == "done" else None)
        for _ in range(MAX_ATTEMPTS):
            fresh = await self._storage.documents.get(scope, DELIVERY, doc.id)
            if fresh is None:
                return  # 主人注销、投递记录被删：没有可收口的了
            targets = {"targets": merge_receipts(result.targets, fresh.body.get("targets"))}
            try:
                if result.outcome == "retry":
                    await self._retry(scope, fresh, str(result.error_code), attempts,
                                      retry_after=result.retry_after, **targets)
                else:
                    await self._close(scope, fresh, result.outcome, result.error_code, **targets)
            except VersionConflict:
                continue
            return
        raise VersionConflict(f"推送投递 {doc.id} 收口时争用过多")

    async def _send(self, scope: Scope, doc: Document, items: list[dict[str, Any]],
                    decision_id: str) -> None:
        """发出去并收口：成功、可重试的失败、不可重试的失败、结果不明。"""
        try:
            receipt = await self._channels.send(scope, doc.body["channel"], doc.id, items)
        except DeliveryError as exc:
            if exc.outcome_unknown:
                # 正文交出去之后才出错：可能已经送达，不重发
                await self._record(scope, decision_id, "unknown", None)
                await self._close(scope, doc, "unknown", exc.code)
                return
            await self._record(scope, decision_id, "failed", None)
            attempts = int(doc.body["attempts"])
            if exc.retryable and attempts < MAX_ATTEMPTS:
                await self._retry(scope, doc, exc.code, attempts)
            else:
                await self._close(scope, doc, "failed", exc.code)
            return
        except Exception:
            # 不认识的异常：可能已经发出去了，按结果不明收口，不重发
            logger.exception("投递 %s 出了意外，按结果不明处理", doc.id)
            await self._record(scope, decision_id, "unknown", None)
            await self._close(scope, doc, "unknown", "unexpected")
            return
        await self._record(scope, decision_id, "done", receipt)
        await self._close(scope, doc, "done", None)

    async def _retry(self, scope: Scope, doc: Document, code: str, attempts: int, *,
                     retry_after: int | None = None, **extra: Any) -> None:
        """标 ``retry_wait`` 并按退避重排定时器；推送服务给了更长的 ``Retry-After`` 就听它的。"""
        wait = max(BACKOFF_SECONDS[attempts - 1], retry_after or 0)
        at = self._now() + timedelta(seconds=wait)
        await self._update(scope, doc, state="retry_wait", error_code=code, at=format_utc(at),
                           **extra)
        await self._scheduler.schedule(scope, key=timer_key(doc.id), at=at, topic=DELIVER_TOPIC,
                                       payload={"delivery_id": doc.id})

    async def _record(self, scope: Scope, decision_id: str | None, outcome: Outcome,
                      receipt: str | None) -> None:
        """过闸之后的结果留痕；没过闸的（没有判定号）不记。"""
        if decision_id is not None:
            await self._gate.record(scope, decision_id, outcome=outcome, receipt_ref=receipt)

    async def _unread(self, scope: Scope, ids: list[str]) -> list[dict[str, Any]]:
        """这批里还没读的通知正文。"""
        out: list[dict[str, Any]] = []
        for nid in ids:
            found = await self._storage.documents.get(scope, NOTIFICATION, nid)
            if found is not None and not found.body["read"]:
                out.append(found.body)
        return out

    async def _update(self, scope: Scope, doc: Document, **changes: Any) -> Document:
        """改投递记录（带期望版本）。"""
        async with self._storage.unit_of_work(scope) as uow:
            return await uow.documents.put(scope, DELIVERY, doc.id, {**doc.body, **changes},
                                           label=doc.label, expected_version=doc.version)

    async def _close(self, scope: Scope, doc: Document, state: str,
                     error_code: str | None, **extra: Any) -> None:
        """收口：投递记录（连同 ``extra``，如推送的 ``targets``）与各条通知的渠道状态一起改，
        结束（不含跳过）发 ``DeliveryFinished``。"""
        channel = doc.body["channel"]
        ids: list[str] = doc.body["notification_ids"]
        async with self._storage.unit_of_work(scope) as uow:
            await uow.documents.put(scope, DELIVERY, doc.id,
                                    {**doc.body, **extra, "state": state,
                                     "error_code": error_code},
                                    label=doc.label, expected_version=doc.version)
            for nid in ids:
                found = await uow.documents.get(scope, NOTIFICATION, nid)
                if found is not None:
                    await uow.documents.put(scope, NOTIFICATION, nid,
                                            {**found.body, channel: state}, label=found.label,
                                            expected_version=found.version)
            if state != "skipped":
                single = len(ids) == 1 and not doc.id.startswith("quiet-")
                uow.events.append("notify.DeliveryFinished", {
                    "notification_id": ids[0] if single else doc.id, "channel": channel,
                    "outcome": state, "error_code": error_code}, label=NOTIFY_LABEL)

    async def _all(self, scope: Scope, collection: str, where: dict[str, Any], *,
                   order_by: str) -> list[Document]:
        """翻页取完。"""
        docs: list[Document] = []
        after: str | None = None
        while True:
            page = await self._storage.documents.query(scope, collection, where=where,
                                                       order_by=order_by, limit=_PAGE,
                                                       after=after)
            docs.extend(page.items)
            if page.next_after is None:
                return docs
            after = page.next_after

    async def reconcile(self) -> int:
        """启动对账：给没排上定时器的投递补排；返回补排的条数。不是 active 的主人跳过。"""
        count = 0
        async for owner in self._storage.owners():
            try:
                scope = await self._issuer.system(owner, actor_id=DELIVERY_HANDLER)
            except OwnerInactive:
                continue
            try:
                count += await self._reconcile_owner(scope)
            except Exception:
                # 一位主人的数据有问题不能拖垮启动：记 ERROR，别的主人照常补排
                logger.exception("主人 %s 的投递对账失败，跳过", owner)
        return count

    async def _reconcile_owner(self, scope: Scope) -> int:
        """一位主人：停在 ``sending`` 的标结果不明，未收口的投递记录按原时间补排，等静默结束的
        通知按批补排。"""
        count = 0
        for doc in await self._all(scope, DELIVERY, {"state": "sending"}, order_by="at"):
            # 启动时还没有投递在跑：停在 sending 的是上次发到一半停机留下的，发没发出去不清楚，不重发
            await self._record(scope, doc.body.get("decision_id"), "unknown", None)
            await self._close(scope, doc, "unknown", "interrupted")
        for doc in await self._all(scope, DELIVERY, {
                "state": {"$in": ["scheduled", "retry_wait"]}}, order_by="at"):
            await self._scheduler.schedule(scope, key=timer_key(doc.id),
                                           at=parse_utc(doc.body["at"]), topic=DELIVER_TOPIC,
                                           payload={"delivery_id": doc.id})
            count += 1
        timezone = (await self._profiles.profile(scope)).timezone
        batches: dict[str, datetime] = {}
        for channel in self._names:
            for doc in await self._all(scope, NOTIFICATION, {channel: "quiet"}, order_by="at"):
                until = parse_utc(doc.body["quiet_until"])
                batches[batch_id(local_now(until, timezone), channel)] = until
        for delivery_id, until in batches.items():
            await self._scheduler.schedule(scope, key=timer_key(delivery_id), at=until,
                                           topic=DELIVER_TOPIC,
                                           payload={"delivery_id": delivery_id, "batch": True})
            count += 1
        return count


def merge_receipts(targets: dict[str, dict[str, Any]],
                   stored: dict[str, dict[str, Any]] | None) -> dict[str, dict[str, Any]]:
    """把存着的 ``received_at``（发的同时到的回执）并进这次尝试算出的 ``targets``。"""
    merged = {sid: dict(t) for sid, t in targets.items()}
    for sid, target in (stored or {}).items():
        if sid in merged and target.get("received_at") and not merged[sid].get("received_at"):
            merged[sid]["received_at"] = target["received_at"]
    return merged


__all__ = ["BACKOFF_SECONDS", "DELIVERY_HANDLER", "MAX_ATTEMPTS", "DeliveryHandler",
           "merge_receipts"]
