"""以哪一家为准（设计稿 5.2）：新建写进正本；写不进去先存本地、告诉主人、按退避重试。

- 没连正本：只存本地文档（``sync="local"``）。
- 有正本：限时写进去（带 ``client_id`` = 本地 id、主人写的描述与时区）；写进去了本地只留一份链接
  （``agenda.link``，id 是外部引用），内容以正本为准；描述、时区、事项归属也记在链接上。
- 写不进去（来源报写失败、要重新授权、超时、已断开）：整份存成本地文档 ``sync="pending_push"``，
  同一事务发 ``agenda.SyncFailed``；先排好重试定时器（``agenda.sync:<id>``，按 1 分、5 分、30 分、
  2 时、6 时退避，之后每天一次）再提交；提交后告诉主人「先记在玄圃这边了」（交代过的事的回报，
  不占每天三次）。``OutwardNotAllowed`` 不算写不进去，照常往外抛。
- 重试（``push``）：写超时不等于没写进去——来源按 ``client_id`` 去重的，带同一个 ``client_id`` 再建
  （交回已有的那条）；不去重的先按内容核对正本里是否已有（与交过去的任一版一样、还没被认领）。
  写进去后同一事务删本地文档、存链接（记下原本地 id，旧 id 仍认得）、发 ``agenda.SyncRecovered``；
  确认写进去之前本地那份不删。
- 认领到的那一份与本地不一样时（``_catch_up``）：本地文档记着等写进正本期间交给过来源的每一版内容
  指纹（``sent``）。那一份还是交过去的某一版（正本那边没人动过）才按本地补写一次，补写带条目的标签；
  不是（主人在原处改过）就以正本为准，不再补写，只把描述、时区、事项归属这些来源存不下的记在链接上。
- 重试时闸门没放行（建或补写被拒，如外来内容引出的那条要补写，R1 不放行修改）：不吞、也不再自动
  重试——本地那份留着（``last_error_code="gate_denied"``）、取消定时器、发 ``agenda.SyncFailed``，
  命令交回不办（``refused="gate_denied"``），到点的重试据此告诉主人自动重试停了。

到点的重试经命令总线派发 ``agenda.retry_sync``（写第三方也要过闸），见 ``on_sync_timer``。
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, replace
from datetime import UTC, datetime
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
from server.kernel.connectors.sources import (
    EventDraft,
    EventPatch,
    ExternalEvent,
    ExternalTodo,
    TodoDraft,
    TodoPatch,
)
from server.kernel.errors import NotFoundError, PermissionDeniedError
from server.kernel.gate.ports import Origin
from server.kernel.notify.ports import Notification

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping
    from typing import Any

    from server.contexts.agenda.application.ports import AgendaPorts
    from server.contexts.agenda.application.sources import SourceGateway
    from server.kernel.scope import Label, OwnerId, Scope
    from server.kernel.storage.ports import Document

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


SENT_KEEP = 20
"""本地文档最多记多少版交给过来源的内容指纹（只留最近的）。"""


def fingerprint(item: Record | ExternalTodo | ExternalEvent) -> str:
    """内容指纹：待办是（标题，截止），日程是（标题，开始，结束）；时间一律折成 UTC。

    本地记录与来源交回的条目算法相同，重试时据此比对正本那边是否还是交过去的那一版。
    """
    def at(value: datetime | None) -> str:
        """时间折成 UTC ISO；没有为空串。"""
        return "" if value is None else value.astimezone(UTC).isoformat()

    if isinstance(item, (TodoRecord, ExternalTodo)):
        due = item.due_at if isinstance(item, TodoRecord) else item.due
        return "\x1f".join(("todo", item.title, at(due)))
    return "\x1f".join(("event", item.title, at(item.start), at(item.end)))


def _with_sent(record: Record) -> Record:
    """把这一次要交给来源的内容（记录当前的样子）记进 ``sent``；已记过的不重复记。"""
    mark = fingerprint(record)
    if mark in record.sent:
        return record
    return replace(record, sent=(*record.sent, mark)[-SENT_KEEP:])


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


async def owner_timezone(ports: AgendaPorts, scope: Scope) -> str:
    """主人资料里的时区（IANA 名）：交给来源的日程没写时区时用它。"""
    return (await ports.profiles.profile(scope)).timezone


async def _create_external(ports: AgendaPorts, gateway: SourceGateway, scope: Scope,
                           source_id: str, record: Record,
                           label: Label) -> ExternalTodo | ExternalEvent:
    """在正本那边建一条（只有主人自己），交回来源的那一条。

    带稳定的 ``client_id``（本地 id，重试时不变：来源去重时再建交回已有的那条）、主人写的描述
    （``notes``）；日程还带时区（没写取主人的）。
    """
    notes = record.description or None
    if isinstance(record, TodoRecord):
        return await gateway.todos(source_id).create_todo(
            scope, TodoDraft(record.title, due=record.due_at, label=label, client_id=record.id,
                             notes=notes))
    timezone = record.timezone or await owner_timezone(ports, scope)
    return await gateway.calendar(source_id).create_event(
        scope, EventDraft(record.title, record.start, record.end, all_day=record.all_day,
                          attendees=(), label=label, client_id=record.id, notes=notes,
                          timezone=timezone))


def _link(record: Record, ref: str, source_id: str, external_id: str,
          local_id: str | None) -> LinkRecord:
    """写进正本之后本地留的链接：事项归属、占位草稿，以及原来的本地 id（重试成功时）。"""
    hold_for, timezone = (record.hold_for, record.timezone) if isinstance(record, EventRecord) \
        else (None, None)
    return LinkRecord(id=ref, kind=kind_of_record(record), source_id=source_id,
                      external_id=external_id, matter_id=record.matter_id, hold_for=hold_for,
                      local_id=local_id, description=record.description, timezone=timezone)


LINK_FIELDS = ("matter_id", "description")
"""外部条目上记在本地链接里的字段（来源那边没有这两样）。"""


def link_put(*, ref: str, kind: SyncKind, source_id: str, external_id: str,
             link: Document | None, changes: Mapping[str, Any], label: Label) -> Put | None:
    """把 ``changes`` 里属于链接的字段（事项归属、描述）写到外部条目的本地链接上；没有链接就
    建一条（标签用这次的）。``changes`` 里没有这些字段返回 None。"""
    fields = {k: changes[k] for k in LINK_FIELDS if k in changes}
    if not fields:
        return None
    if link is not None:
        record = LinkRecord.from_body(link.id, link.body)
        link_label, version = link.label, link.version
    else:
        record = LinkRecord(id=ref, kind=kind, source_id=source_id, external_id=external_id,
                            matter_id=None, hold_for=None, local_id=None, description="",
                            timezone=None)
        link_label, version = label, None
    if fields.get("description", "") is None:
        fields["description"] = ""
    return Put("link", ref, replace(record, **fields).to_body(), link_label, version)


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
        primary, lambda: _create_external(ports, gateway, scope, primary, record, label))
    if isinstance(written, WriteFailure):
        await park(ports, scope, record=record, label=label, failure=written,
                   emits=emits(record.id, None))
        return Placed(record.id, None, written)
    ref = external_ref(primary, written.external_id)
    link = _link(record, ref, primary, written.external_id, None)
    puts, events = _split(emits(ref, primary))
    await commit(ports.storage, scope,
                 puts=[Put("link", ref, link.to_body(), label, None), *puts], emits=events)
    return Placed(ref, primary, None)


async def park(ports: AgendaPorts, scope: Scope, *, record: Record, label: Label,
               failure: WriteFailure, emits: list[Emit | Put]) -> None:
    """写不进去：存本地 ``pending_push``、排重试、发 ``SyncFailed``，提交后告诉主人。"""
    kind = kind_of_record(record)
    parked = replace(_with_sent(record), sync="pending_push", target_source=failure.source_id,
                     attempts=1, last_error_code=failure.code)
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
    try:
        await ports.notifier.notify(scope, Notification(
            kind="result", urgency="digest", title="先记在玄圃这边了",
            body=f"这条{noun}暂时写不进 {failure.source_id}，先记在玄圃这边，稍后自动再试。",
            ref=record.id, proactive=False))
    except Exception:
        # 条目已经记下、重试已经排上：告诉主人没送到不该让这次新建算失败（同步状态里看得到）
        logger.exception("「先记在玄圃这边了」没送到主人（%s）", record.id)


async def resettle[R: (TodoRecord, EventRecord)](ports: AgendaPorts, scope: Scope,
                                                 record: R) -> R:
    """恢复本地条目时不信快照里的同步字段：一律先当只在本地；快照说它在等写进正本，且现在连着
    正本，就按当前正本（不是快照里写的那一家）重新排一次重试。"""
    clean = replace(record, sync="local", target_source=None, attempts=0, last_error_code=None,
                    sent=())
    if record.sync != "pending_push":
        return clean
    kind = kind_of_record(record)
    primary = await gateway_for(ports).primary(scope, "todo" if kind == "todo" else "calendar")
    if primary is None:
        return clean
    await _rearm(ports, scope, kind, record.id, 1)
    return replace(clean, sync="pending_push", target_source=primary, attempts=1)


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
    record = _with_sent(record)
    gateway = gateway_for(ports)
    try:
        written = await gateway.write(
            target, lambda: _landed_or_create(ports, gateway, scope, target, record, doc.label))
    except PermissionDeniedError as exc:
        # 闸门没放行：再排也是同样的判定，不再自动重试，交回去让主人知道
        return await _stop(ports, scope, record, doc.version, doc.label, target, exc)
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


async def _landed_or_create(ports: AgendaPorts, gateway: SourceGateway, scope: Scope,
                            target: str, record: Record, label: Label) -> str:
    """重试：上一次写超时（或回执丢了）时来源那边可能其实已经建好了，不能再多建一份。

    - 来源按 ``client_id`` 去重（``dedupes_client_id``）：带同一个 ``client_id``（本地 id）再建，来源
      交回已有的那条——那边被改过也认得出；等写进正本期间主人在玄圃改过的，再补写一次（``_catch_up``）。
    - 不去重的（如 Google Tasks）：只能按内容认——待办按（标题，截止），日程按（标题，开始，结束），
      且这一条还没有被别的链接认领过；找不到才新建。
    """
    source = gateway.todos(target) if isinstance(record, TodoRecord) \
        else gateway.calendar(target)
    if source.dedupes_client_id:
        made = await _create_external(ports, gateway, scope, target, record, label)
        await _catch_up(ports, gateway, scope, record, made, label)
        return made.external_id
    landed = await _find_landed(ports, gateway, scope, target, record)
    if landed is not None:
        logger.info("重试前在 %s 找到上次已写进去的 %s，直接认领", target, record.id)
        await _catch_up(ports, gateway, scope, record, landed, label)
        return landed.external_id
    return (await _create_external(ports, gateway, scope, target, record, label)).external_id


async def _catch_up(ports: AgendaPorts, gateway: SourceGateway, scope: Scope, record: Record,
                    made: ExternalTodo | ExternalEvent, label: Label) -> None:
    """认领到的那一份与本地不一样时：正本那边没动过才按本地补写一次（带条目标签），被人在原处
    改过就以正本为准、不补写（见模块文档）。``record.sent`` 已含这一次交过去的内容。"""
    remote = fingerprint(made)
    if remote == fingerprint(record):
        return
    if remote not in record.sent:
        logger.info("%s 在正本那边被改过，以正本为准，不再补写本地的修改", record.id)
        return
    if isinstance(record, TodoRecord) and isinstance(made, ExternalTodo):
        await gateway.todos(made.source_id).update_todo(
            scope, made.external_id, TodoPatch(title=record.title, due=record.due_at,
                                               label=label))
        return
    if isinstance(record, EventRecord) and isinstance(made, ExternalEvent):
        timezone = record.timezone or await owner_timezone(ports, scope)
        await gateway.calendar(made.source_id).update_event(
            scope, made.external_id, EventPatch(title=record.title, start=record.start,
                                                end=record.end, timezone=timezone, label=label))


async def _find_landed(ports: AgendaPorts, gateway: SourceGateway, scope: Scope, target: str,
                       record: Record) -> ExternalTodo | ExternalEvent | None:
    """正本里与交过去的某一版内容一样、还没被认领的那一份；没有返回 None。"""
    sent = set(record.sent)
    candidates: list[ExternalTodo | ExternalEvent]
    if isinstance(record, TodoRecord):
        todos = await gateway.todos(target).list_todos(scope, include_done=True)
        candidates = [t for t in todos if fingerprint(t) in sent]
    else:
        events = await _events_around(gateway, scope, target, record)
        candidates = [e for e in events if fingerprint(e) in sent]
    store = AgendaStore(ports.storage)
    for item in candidates:
        if await store.get(scope, "link", external_ref(target, item.external_id)) is None:
            return item
    return None


async def _events_around(gateway: SourceGateway, scope: Scope, target: str,
                         record: EventRecord) -> list[ExternalEvent]:
    """交过去的各版日程覆盖的时间段里正本那边的日程（各版起止取并集，读一次）。"""
    spans = [(record.start, record.end)]
    for mark in record.sent:
        parts = mark.split("\x1f")
        if len(parts) == 4:
            spans.append((datetime.fromisoformat(parts[2]), datetime.fromisoformat(parts[3])))
    return await gateway.calendar(target).list_events(
        scope, start=min(s for s, _ in spans), end=max(e for _, e in spans))


async def _stop(ports: AgendaPorts, scope: Scope, record: Record, version: int, label: Label,
                target: str, exc: PermissionDeniedError) -> WriteFailure:
    """重试被闸门拦下：本地那份留着、记下原因、取消定时器、发 ``SyncFailed``，不再自动重试。"""
    kind = kind_of_record(record)
    logger.warning("同步重试 %s 被闸门拦下：%s", record.id, exc)
    attempts = record.attempts + 1
    stopped = replace(record, attempts=attempts, last_error_code="gate_denied")
    failed = SyncFailed(item_id=record.id, kind=kind, source_id=target, attempts=attempts,
                        error_code="gate_denied")
    await commit(ports.storage, scope, puts=[Put(kind, record.id, stopped.to_body(), label,
                                                 version)],
                 emits=[Emit("agenda.SyncFailed", failed, label)])
    await ports.scheduler.cancel(scope, key=sync_key(record.id))
    return WriteFailure("gate_denied", target)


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
        # 命令本身没过闸：不再自动重试（再排也是同样的判定），告诉主人去「更多」里手动再写一次
        logger.warning("同步重试被闸门拦下（%s）：%s", item_id, result.reason)
        await ports.notifier.notify(scope, Notification(
            kind="result", urgency="digest", title="自动重试停了",
            body=f"这条{_NOUN[kind]}自动写进正本被拦下了（{result.reason}），"
                 "可以在「更多」里手动再写一次。", ref=item_id, proactive=False))
    elif not result.ok and result.data.get("refused") == "gate_denied":
        # 写正本（建或补写）没过闸：``push`` 已停掉定时器，本地那份留着；告诉主人去原处核对
        await ports.notifier.notify(scope, Notification(
            kind="result", urgency="digest", title="自动重试停了",
            body=f"这条{_NOUN[kind]}写进正本时被闸门拦下了，先留在玄圃这边、不再自动重试；"
                 "正本那边可能已经有一份，请到原处核对。", ref=item_id, proactive=False))


async def _rearm(ports: AgendaPorts, scope: Scope, kind: SyncKind, item_id: str,
                 attempts: int) -> None:
    """按失败次数排下一次重试。"""
    await ports.scheduler.schedule(scope, key=sync_key(item_id),
                                   at=ports.clock() + retry_delay(max(1, attempts)),
                                   topic=SYNC_TOPIC, payload={"kind": kind, "id": item_id})


__all__ = [
    "LINK_FIELDS",
    "link_put",
    "SYNC_TOPIC",
    "TIMER_ACTOR",
    "Placed",
    "SyncKind",
    "create_or_park",
    "kind_of_record",
    "on_sync_timer",
    "owner_timezone",
    "park",
    "push",
    "resettle",
    "sync_key",
]
