"""以哪一家为准（设计稿 5.2）：新建写进正本；写不进去先存本地、告诉主人、按退避重试。

- 没连正本：只存本地文档（``sync="local"``）。
- 有正本：限时写进去；写进去了本地只留一份链接（``agenda.link``，id 是外部引用），内容以正本为准。
- 写不进去（来源报写失败、要重新授权、超时、已断开）：整份存成本地文档 ``sync="pending_push"``，
  同一事务发 ``agenda.SyncFailed``；先排好重试定时器（``agenda.sync:<id>``，按 1 分、5 分、30 分、
  2 时、6 时退避，之后每天一次）再提交；提交后告诉主人「先记在玄圃这边了」（交代过的事的回报，
  不占每天三次）。``OutwardNotAllowed`` 不算写不进去，照常往外抛。
- 重试（``push``）：写进去后同一事务删本地文档、存链接（记下原本地 id，旧 id 仍认得）、发
  ``agenda.SyncRecovered``；确认写进去之前本地那份不删。

到点的重试经命令总线派发 ``agenda.retry_sync``（写第三方也要过闸），见 ``on_sync_timer``。
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, Literal

from server.contexts.agenda.application.sources import WriteFailure, gateway_for
from server.contexts.agenda.application.store import AgendaStore, Delete, Emit, Put, commit
from server.contexts.agenda.domain.errors import AgendaRuleError
from server.contexts.agenda.domain.records import (
    EventRecord,
    LinkRecord,
    TodoRecord,
    external_ref,
)
from server.contexts.agenda.domain.timing import retry_delay
from server.contexts.agenda.events import SyncFailed, SyncRecovered
from server.kernel.connectors.sources import EventDraft, TodoDraft
from server.kernel.errors import NotFoundError
from server.kernel.gate.ports import Origin
from server.kernel.notify.ports import Notification

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping
    from typing import Any

    from server.contexts.agenda.application.ports import AgendaPorts
    from server.contexts.agenda.application.sources import SourceGateway
    from server.kernel.scope import Label, OwnerId, Scope

logger = logging.getLogger(__name__)

SyncKind = Literal["todo", "event"]
"""有正本的两种条目。"""

SYNC_TOPIC = "agenda.sync"
"""同步重试定时器的 topic。"""

TIMER_ACTOR = "agenda.timers"
"""到点处理用的系统执行者 id。"""

_NOUN = {"todo": "待办", "event": "日程"}

type Record = TodoRecord | EventRecord
type EmitsFor = Callable[[str, str | None], list[Emit | Put]]
"""给出与新建同一事务的事件（与附带的文档写入，如占位日程的邀请草稿）：参数是条目的引用与写进的
正本（本地为 None）。"""


def _split(items: list[Emit | Put]) -> tuple[list[Put], list[Emit]]:
    """把附带的写入与事件分开。"""
    return ([i for i in items if isinstance(i, Put)], [i for i in items if isinstance(i, Emit)])


def sync_key(item_id: str) -> str:
    """同步重试定时器的 key。"""
    return f"{SYNC_TOPIC}:{item_id}"


def kind_of_record(record: Record) -> SyncKind:
    """记录是哪一种。"""
    return "todo" if isinstance(record, TodoRecord) else "event"


@dataclass(frozen=True)
class Placed:
    """新建落在了哪里。

    Attributes:
        ref: 条目的引用：本地 id，或写进正本后的外部引用。
        source_id: 写进的正本；只存本地（没连或写不进去）为 None。
        failure: 写不进去的原因；写进去或没连为 None。
    """

    ref: str
    source_id: str | None
    failure: WriteFailure | None


async def _create_external(gateway: SourceGateway, scope: Scope, source_id: str,
                           record: Record, label: Label) -> str:
    """在正本那边建一条（只有主人自己），返回外部 id。"""
    if isinstance(record, TodoRecord):
        todo = await gateway.todos(source_id).create_todo(
            scope, TodoDraft(record.title, due=record.due_at, label=label))
        return todo.external_id
    event = await gateway.calendar(source_id).create_event(
        scope, EventDraft(record.title, record.start, record.end, all_day=record.all_day,
                          attendees=(), label=label))
    return event.external_id


def _link(record: Record, ref: str, source_id: str, external_id: str,
          local_id: str | None) -> LinkRecord:
    """写进正本之后本地留的链接：事项归属、占位草稿，以及原来的本地 id（重试成功时）。"""
    hold_for = record.hold_for if isinstance(record, EventRecord) else None
    return LinkRecord(id=ref, kind=kind_of_record(record), source_id=source_id,
                      external_id=external_id, matter_id=record.matter_id, hold_for=hold_for,
                      local_id=local_id)


async def create_or_park(ports: AgendaPorts, scope: Scope, *, record: Record, label: Label,
                         emits: EmitsFor) -> Placed:
    """按正本规则新建一条待办或日程（见模块文档）；``record`` 的 id 是本地 id。"""
    kind = kind_of_record(record)
    gateway = gateway_for(ports)
    primary = await gateway.primary(scope, "todo" if kind == "todo" else "calendar")
    if primary is None:
        puts, events = _split(emits(record.id, None))
        await commit(ports.storage, scope,
                     puts=[Put(kind, record.id, replace(record, sync="local").to_body(),
                               label, None), *puts],
                     emits=events)
        return Placed(record.id, None, None)
    written = await gateway.write(
        primary, lambda: _create_external(gateway, scope, primary, record, label))
    if isinstance(written, WriteFailure):
        await park(ports, scope, record=record, label=label, failure=written,
                   emits=emits(record.id, None))
        return Placed(record.id, None, written)
    ref = external_ref(primary, written)
    link = _link(record, ref, primary, written, None)
    puts, events = _split(emits(ref, primary))
    await commit(ports.storage, scope,
                 puts=[Put("link", ref, link.to_body(), label, None), *puts], emits=events)
    return Placed(ref, primary, None)


async def park(ports: AgendaPorts, scope: Scope, *, record: Record, label: Label,
               failure: WriteFailure, emits: list[Emit | Put]) -> None:
    """写不进去：存本地 ``pending_push``、排重试、发 ``SyncFailed``，提交后告诉主人。"""
    kind = kind_of_record(record)
    parked = replace(record, sync="pending_push", target_source=failure.source_id, attempts=1,
                     last_error_code=failure.code)
    # 先排定时器再提交：定时器排不上就整条失败；文档没落时到点的处理找不到它会跳过
    await ports.scheduler.schedule(scope, key=sync_key(record.id),
                                   at=ports.clock() + retry_delay(1), topic=SYNC_TOPIC,
                                   payload={"kind": kind, "id": record.id})
    failed = SyncFailed(item_id=record.id, kind=kind, source_id=failure.source_id, attempts=1,
                        error_code=failure.code)
    puts, events = _split(emits)
    await commit(ports.storage, scope,
                 puts=[Put(kind, record.id, parked.to_body(), label, None), *puts],
                 emits=[*events, Emit("agenda.SyncFailed", failed, label)])
    noun = _NOUN[kind]
    await ports.notifier.notify(scope, Notification(
        kind="result", urgency="digest", title="先记在玄圃这边了",
        body=f"这条{noun}暂时写不进 {failure.source_id}，先记在玄圃这边，稍后自动再试。",
        ref=record.id, proactive=False))


def _record_of(kind: SyncKind, item_id: str, body: Mapping[str, Any]) -> Record:
    """本地文档读回记录。"""
    if kind == "todo":
        return TodoRecord.from_body(item_id, body)
    return EventRecord.from_body(item_id, body)


async def push(ports: AgendaPorts, scope: Scope, kind: SyncKind,
               item_id: str) -> str | WriteFailure:
    """把一条 ``pending_push`` 的本地条目再写一次正本；写进去返回外部引用。

    Raises:
        NotFoundError: 本地没有这一条（已经写进去并转成链接的也算）。
        AgendaRuleError: 这条不是在等写进正本的（只存本地的没有正本可写）。
    """
    store = AgendaStore(ports.storage)
    doc = await store.get(scope, kind, item_id)
    if doc is None:
        raise NotFoundError(f"{_NOUN[kind]} {item_id} 不存在，或已经写进正本了")
    record = _record_of(kind, item_id, doc.body)
    if record.sync != "pending_push" or record.target_source is None:
        raise AgendaRuleError("这条没有在等写进正本")
    target = record.target_source
    gateway = gateway_for(ports)
    written = await gateway.write(
        target, lambda: _create_external(gateway, scope, target, record, doc.label))
    if isinstance(written, WriteFailure):
        await _retry_later(ports, scope, record, doc.version, doc.label, written)
        return written
    ref = external_ref(target, written)
    recovered = SyncRecovered(item_id=item_id, kind=kind, source_id=target, external_ref=ref)
    await commit(ports.storage, scope, deletes=[Delete(kind, item_id, doc.version)],
                 puts=[Put("link", ref, _link(record, ref, target, written, item_id).to_body(),
                           doc.label, None)],
                 emits=[Emit("agenda.SyncRecovered", recovered, doc.label)])
    await ports.scheduler.cancel(scope, key=sync_key(item_id))
    return ref


async def _retry_later(ports: AgendaPorts, scope: Scope, record: Record, version: int,
                       label: Label, failure: WriteFailure) -> None:
    """又没写进去：记一次失败，按退避排下一次（不再通知主人）。"""
    kind = kind_of_record(record)
    attempts = record.attempts + 1
    await ports.scheduler.schedule(scope, key=sync_key(record.id),
                                   at=ports.clock() + retry_delay(attempts), topic=SYNC_TOPIC,
                                   payload={"kind": kind, "id": record.id})
    updated = replace(record, attempts=attempts, last_error_code=failure.code)
    failed = SyncFailed(item_id=record.id, kind=kind, source_id=failure.source_id,
                        attempts=attempts, error_code=failure.code)
    await commit(ports.storage, scope, puts=[Put(kind, record.id, updated.to_body(), label,
                                                 version)],
                 emits=[Emit("agenda.SyncFailed", failed, label)])


async def on_sync_timer(ports: AgendaPorts, owner_id: OwnerId,
                        payload: Mapping[str, Any]) -> None:
    """同步重试到点：经命令总线派发 ``agenda.retry_sync``（写第三方也过闸、留痕）。

    条目已不在、或不再等写进正本（主人手动重试过、删掉了）就什么都不做。
    """
    scope = await ports.issuer.system(owner_id, actor_id=TIMER_ACTOR)
    kind: SyncKind = "todo" if payload["kind"] == "todo" else "event"
    item_id = str(payload["id"])
    doc = await AgendaStore(ports.storage).get(scope, kind, item_id)
    if doc is None or doc.body.get("sync") != "pending_push":
        logger.info("同步重试到点，但 %s 已不在等写进正本，跳过", item_id)
        return
    origin = Origin.EXTERNAL_DERIVED if doc.label.trust == "external" else Origin.BUTLER_DRAFTED
    try:
        result = await ports.bus.dispatch(scope, "agenda.retry_sync", {"item_id": item_id},
                                          labels=[doc.label], origin=origin)
    except Exception:
        # 重试本身出了意外（不是「写不进去」）：记下来，照样排下一次，不让重试就此断掉
        logger.exception("同步重试出错（%s），稍后再试", item_id)
        await _rearm(ports, scope, kind, item_id, int(doc.body["attempts"]) + 1)
        return
    if not result.ok and result.decision_id is not None:
        # 闸门没放行（处理函数没跑，也就没人排下一次）：按当前失败次数再排一次
        logger.warning("同步重试被闸门拦下（%s）：%s", item_id, result.reason)
        await _rearm(ports, scope, kind, item_id, int(doc.body["attempts"]))


async def _rearm(ports: AgendaPorts, scope: Scope, kind: SyncKind, item_id: str,
                 attempts: int) -> None:
    """按失败次数排下一次重试。"""
    await ports.scheduler.schedule(scope, key=sync_key(item_id),
                                   at=ports.clock() + retry_delay(max(1, attempts)),
                                   topic=SYNC_TOPIC, payload={"kind": kind, "id": item_id})


__all__ = [
    "SYNC_TOPIC",
    "TIMER_ACTOR",
    "Placed",
    "SyncKind",
    "create_or_park",
    "kind_of_record",
    "on_sync_timer",
    "park",
    "push",
    "sync_key",
]
