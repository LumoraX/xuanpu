"""门后执行的暂存（W3-0 契约稿第 4.2 节；开工前收口 C21、C22、C25）。

第二版下，对外、钱、审批、承诺这几类命令过闸前，命令总线先把校验过的入参写成一份暂存
（``provisional``）、把号放进 ``GateRequest.deferral_ref``；闸门说「等主人定」时挂上判定号转成
``waiting``；主人拍板或久不回到点后，门后执行的处理器 ``claim`` 领走（``running``）、执行、
``finish`` 记终态。放行与拒绝时总线直接 ``drop`` 掉它。

状态机（不合法的迁移抛 ``ConflictError``）::

    provisional ──attach──▶ waiting ──claim──▶ running ──finish──▶ done | failed | unknown
         │                     │
         ├──drop──▶（删掉）     └──void──▶ void
         ├──void──▶ void
         └──claim（拍板事件先到、attach 没来得及）──▶ running

- ``claim`` 用文档版本做比较交换，只有 ``provisional``、``waiting`` 能被领走；已领走、已终了、
  已作废、不存在都交回 ``None``——同一判定的重复事件只执行一次。给了 ``decision_id`` 而暂存上
  已有且不同抛 ``ConflictError``；暂存上还没有就补上。
- ``attach`` 只把 ``provisional`` 转成 ``waiting``；遇到已 ``running``、已终了、已作废的是空操作
  （原样交回），拍板或拒绝事件先于 ``attach`` 到达时不卡住总线；同一判定号重复 ``attach`` 也是
  空操作，换一个判定号抛 ``ConflictError``。
- ``void`` 认 ``provisional`` 与 ``waiting``，其余（含不存在）交回 ``False``；``drop`` 只删
  ``provisional``；``finish`` 只从 ``running``。
- 进 ``done``、``failed``、``unknown``、``void`` 时 ``payload`` 清成 ``None``，只留命令名与原因。

门后执行的处理器 ``DeferredRunner``（契约稿第 4.3 节）：拍板或久不回到点的事件经
``CommandBus.resume`` 恰好执行一次；拒绝、久不回不办、收回让暂存作废并删掉上传；每天清一次孤儿
``provisional``；启动时把 ``running`` 的一律记 ``unknown``（做到哪一步不清楚，不重跑）。它只读事件的
``payload`` 字典，不 import 治理的事件模型。

同一件事（同一主人、命令、隔间、执行者与幂等键）同时只能有一份没终了的暂存：``put_provisional`` 在
集合 ``kernel.deferred_key`` 里按这五样派生的号占一个位（条件写入，只有一个并发请求写得进），位上记着
当前那份暂存的号；那份还没终了（``provisional``、``waiting``、``running``）时抛 ``DeferralBusy``。暂存
自己的号仍是 ``dfr_`` + ULID，删掉或终了后不复用——判定上的 ``deferral_ref`` 永远只指向一份暂存。
超过 ``ORPHAN_AGE`` 的 ``provisional`` 不占位（见 ``DeferredRunner`` 的已知限制）；用完的占位由每日清扫
（``prune_keys``）回收。

存在主人自己的文档存储里（集合 ``kernel.deferred_command``），文档标签取 ``labels`` 里最不可信的
``trust``、最严的 ``sensitivity``（隔间取作用域的）；内存、SQLite、Postgres 存储都能用。时间存成
带时区、UTC、微秒精度的 ISO 字串，按字典序比较即按时间比较。
"""

from __future__ import annotations

import hashlib
import json
import logging
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any, Literal, Protocol, get_args

from ulid import ULID

from server.kernel.errors import ConflictError
from server.kernel.gate.ports import Origin
from server.kernel.scope import Actor, Compartment, Label, OwnerId, OwnerInactive
from server.kernel.storage.ports import BlobRef, NotFound, VersionConflict

if TYPE_CHECKING:
    from collections.abc import Callable, Collection, Mapping, Sequence

    from server.kernel.commands import CommandBus
    from server.kernel.events.envelope import EventEnvelope
    from server.kernel.gate.ports import Basis, Gate
    from server.kernel.scope import Scope, ScopeIssuer, Sensitivity, Trust
    from server.kernel.storage.ports import Document, Storage, UnitOfWork
    from server.kernel.workflow.ports import Scheduler

__all__ = [
    "COLLECTION",
    "DEFERRED_SWEEP_KEY",
    "DEFERRED_SWEEP_TOPIC",
    "ORPHAN_AGE",
    "DeferredCommand",
    "DeferredRunner",
    "KEY_COLLECTION",
    "DeferralBusy",
    "DeferredState",
    "DeferredStore",
    "DocumentDeferredStore",
]

logger = logging.getLogger(__name__)

DeferredState = Literal["provisional", "waiting", "running", "done", "failed", "unknown", "void"]
"""暂存的状态。"""

COLLECTION = "kernel.deferred_command"
"""暂存文档的集合名。"""

KEY_COLLECTION = "kernel.deferred_key"
"""同一件事占位的集合名：一件事一份文档，正文只有当前暂存的号。"""

ORPHAN_AGE = timedelta(hours=1)
"""``provisional`` 超过这么久还没挂上判定的是孤儿（写暂存后、过闸前进程退出）。"""

DEFERRED_SWEEP_TOPIC = "commands.deferred_sweep"
"""孤儿清理定时的 topic。"""

DEFERRED_SWEEP_KEY = "commands.deferred_sweep"
"""孤儿清理定时的 key（每位主人一个）。"""

SWEEP_EVERY = timedelta(days=1)
"""孤儿清理的间隔。"""

_ACTOR_ID = "commands.deferred"
"""门后执行的处理器签发系统作用域时用的执行者 id。"""

_FAR_FUTURE = datetime(9999, 1, 1, tzinfo=UTC)
"""「早于它」等于「全部」：重启时找全部 ``running`` 用。"""

_STATES: frozenset[str] = frozenset(get_args(DeferredState))
_CLAIMABLE = frozenset({"provisional", "waiting"})
_FINISHED = frozenset({"done", "failed", "unknown"})
_LIVE = frozenset({"provisional", "waiting", "running"})
"""还没终了的状态：同一件事有一份在这些状态时不再写新的。"""
_TRUST_RANK: dict[str, int] = {"owner": 0, "verified": 1, "inferred": 2, "external": 3}
"""trust 从可信到不可信的次序。"""
_SENSITIVITY_RANK: dict[str, int] = {"normal": 0, "private": 1, "secret": 2}
"""sensitivity 从宽到严的次序。"""
_RETRIES = 5
"""比较交换输给并发写时重读重判的次数上限。"""
_PAGE = 100


@dataclass(frozen=True)
class DeferredCommand:
    """一份暂存：停在门前、等拍板或久不回之后才执行的命令。

    Attributes:
        id: ``"dfr_" + ULID``。
        decision_id: 闸门判定号；``provisional`` 时为 ``None``。
        command: 命令名。
        payload: 校验过的入参（JSON）；进终态后清成 ``None``。
        labels: 这次用到的数据的标签（已并进 ``facts.carried_labels``）。
        origin: 交给闸门的来源。
        actor: 原执行者；门后执行时换回它。
        idempotency_key: 调用方给的幂等键。
        evidence_ref: 主人那条消息的 id。
        upload_keys: 这次请求存下的 ``uploads/`` 对象，作废时删。
        state: 状态。
        reason: 进终态的原因（短码），不含外部原文。
        created_at: 建立时间。
        updated_at: 最后一次迁移的时间。
        decision_reason: 判定理由（``attach`` 时记）；同一幂等键还在等时交回它。
        compartment: 发起时的隔间；门后执行回到这个隔间（红线 2）。集合是第二版新建的、没有旧文档，
            文档缺这个键读取时抛 ``KeyError``。
    """

    id: str
    decision_id: str | None
    command: str
    payload: dict[str, Any] | None
    labels: tuple[Label, ...]
    origin: Origin
    actor: Actor
    idempotency_key: str | None
    evidence_ref: str | None
    upload_keys: tuple[str, ...]
    state: DeferredState
    reason: str | None
    created_at: datetime
    updated_at: datetime
    decision_reason: str | None = None
    compartment: Compartment = Compartment.private()


class DeferralBusy(ConflictError):  # noqa: N818 —— 与 ``VersionConflict`` 同样按语义命名
    """同一件事已有一份没终了的暂存：``existing`` 是那一份（总线据它交回原判定或「正在处理」）。"""

    def __init__(self, existing: DeferredCommand) -> None:
        """记下占着的那份。"""
        super().__init__(f"同一件事已有暂存 {existing.id}（{existing.state}）")
        self.existing = existing


class DeferredStore(Protocol):
    """暂存端口；真实现 ``DocumentDeferredStore``。"""

    async def put_provisional(self, scope: Scope, *, command: str, payload: Mapping[str, Any],
                              labels: Sequence[Label], origin: Origin,
                              idempotency_key: str | None, evidence_ref: str | None,
                              upload_keys: Sequence[str] = ()) -> DeferredCommand:
        """写一份 ``provisional`` 暂存；执行者取 ``scope.actor``。

        Raises:
            DeferralBusy: 给了幂等键，同一命令、隔间、执行者与幂等键已有一份没终了的暂存。
        """
        ...

    async def attach(self, scope: Scope, deferral_id: str, decision_id: str, *,
                     reason: str | None = None) -> DeferredCommand:
        """挂上判定号与理由，``provisional`` → ``waiting``；已领走、已终了、已作废是空操作。"""
        ...

    async def drop(self, scope: Scope, deferral_id: str) -> None:
        """删掉一份 ``provisional``（放行或拒绝时）。"""
        ...

    async def get(self, scope: Scope, deferral_id: str) -> DeferredCommand | None:
        """按号读；不存在或属于别的主人交回 ``None``。"""
        ...

    async def waiting_for_key(self, scope: Scope, idempotency_key: str) -> DeferredCommand | None:
        """同一幂等键还在 ``waiting`` 的那份；没有交回 ``None``。"""
        ...

    async def claim(self, scope: Scope, deferral_id: str, *,
                    decision_id: str | None = None) -> DeferredCommand | None:
        """领走去执行（→ ``running``）；只成功一次，其余交回 ``None``。"""
        ...

    async def finish(self, scope: Scope, deferral_id: str, *,
                     state: Literal["done", "failed", "unknown"], reason: str | None) -> None:
        """``running`` → 终态。"""
        ...

    async def void(self, scope: Scope, deferral_id: str, *, reason: str) -> bool:
        """作废 ``provisional`` 或 ``waiting``；作废了交回 ``True``。"""
        ...

    async def stale(self, scope: Scope, *, states: Collection[DeferredState],
                    older_than: datetime) -> list[DeferredCommand]:
        """``created_at`` 早于 ``older_than`` 的、状态在 ``states`` 里的暂存，按建立时间升序。"""
        ...

    async def prune_keys(self, scope: Scope) -> int:
        """删掉指向已终了或已不存在的暂存的幂等键占位，交回删了几个。"""
        ...


def _stamp(dt: datetime) -> str:
    """时间存成可按字典序比较的字符串：要求带时区，换成 UTC 后取微秒精度的 ISO 格式。"""
    if dt.tzinfo is None or dt.utcoffset() is None:
        raise ValueError("时间必须带时区")
    return dt.astimezone(UTC).isoformat(timespec="microseconds")


def _label_json(label: Label) -> dict[str, Any]:
    """标签存成字典。"""
    return {"compartment": {"kind": label.compartment.kind,
                            "realm_id": label.compartment.realm_id},
            "trust": label.trust, "sensitivity": label.sensitivity}


def _label_of(body: Mapping[str, Any]) -> Label:
    """字典还原成标签。"""
    c = body["compartment"]
    return Label(Compartment(c["kind"], c["realm_id"]), body["trust"], body["sensitivity"])


def doc_label(scope: Scope, labels: Sequence[Label], *,
              compartment: Compartment | None = None) -> Label:
    """暂存文档的标签：隔间（缺省取作用域的），``labels`` 里最不可信的 trust、最严的 sensitivity。

    回写已有暂存时传暂存自己的 ``compartment``：系统作用域是私人隔间，不能把组织隔间的暂存改成私人。

    没有标签（主人本人、没用到任何数据）时就是主人自己的：``trust="owner"``、``normal``。
    """
    owner: Trust = "owner"
    normal: Sensitivity = "normal"
    trust = max((lb.trust for lb in labels), key=_TRUST_RANK.__getitem__, default=owner)
    sensitivity = max((lb.sensitivity for lb in labels), key=_SENSITIVITY_RANK.__getitem__,
                      default=normal)
    return Label(compartment or scope.compartment, trust, sensitivity)


def _body(d: DeferredCommand) -> dict[str, Any]:
    """暂存的文档正文（id 是文档 id，不进正文）。"""
    return {"decision_id": d.decision_id, "command": d.command, "payload": d.payload,
            "labels": [_label_json(lb) for lb in d.labels], "origin": d.origin.value,
            "actor": {"kind": d.actor.kind, "id": d.actor.id},
            "idempotency_key": d.idempotency_key, "evidence_ref": d.evidence_ref,
            "upload_keys": list(d.upload_keys), "state": d.state, "reason": d.reason,
            "created_at": _stamp(d.created_at), "updated_at": _stamp(d.updated_at),
            "decision_reason": d.decision_reason,
            "compartment": {"kind": d.compartment.kind, "realm_id": d.compartment.realm_id}}


def _command_of(doc: Document) -> DeferredCommand:
    """文档还原成暂存。"""
    b = doc.body
    return DeferredCommand(
        id=doc.id, decision_id=b["decision_id"], command=b["command"], payload=b["payload"],
        labels=tuple(_label_of(x) for x in b["labels"]), origin=Origin(b["origin"]),
        actor=Actor(b["actor"]["kind"], b["actor"]["id"]),
        idempotency_key=b["idempotency_key"], evidence_ref=b["evidence_ref"],
        upload_keys=tuple(b["upload_keys"]), state=b["state"], reason=b["reason"],
        created_at=datetime.fromisoformat(b["created_at"]),
        updated_at=datetime.fromisoformat(b["updated_at"]),
        decision_reason=b["decision_reason"], compartment=_compartment_of(b))


def _compartment_of(body: Mapping[str, Any]) -> Compartment:
    """暂存的隔间；集合是第二版新建的、没有旧文档，缺键直接抛 ``KeyError``（不兜底成私人，红线 2）。"""
    raw = body["compartment"]
    return Compartment(raw["kind"], raw["realm_id"])


def key_slot_id(scope: Scope, command: str, idempotency_key: str) -> str:
    """同一件事的占位号：由主人、命令、隔间、执行者与幂等键确定性派生。"""
    c, a = scope.compartment, scope.actor
    raw = json.dumps([scope.owner_id, command, c.kind, c.realm_id, a.kind, a.id,
                      idempotency_key], ensure_ascii=False)
    return "dfk_" + hashlib.sha256(raw.encode()).hexdigest()[:32]


class DocumentDeferredStore:
    """暂存的真实现：主人自己的文档存储里一份暂存一份文档。"""

    def __init__(self, storage: Callable[[], Storage], *,
                 clock: Callable[[], datetime]) -> None:
        """注入存储（取用时再解析）与时钟。"""
        self._storage = storage
        self._clock = clock

    async def put_provisional(self, scope: Scope, *, command: str, payload: Mapping[str, Any],
                              labels: Sequence[Label], origin: Origin,
                              idempotency_key: str | None, evidence_ref: str | None,
                              upload_keys: Sequence[str] = ()) -> DeferredCommand:
        """写一份 ``provisional`` 暂存；执行者取 ``scope.actor``。

        给了幂等键时同一事务里占位（见模块文档）；并发占位输了重读重判。

        Raises:
            DeferralBusy: 同一件事已有一份没终了的暂存。
        """
        now = self._clock()
        d = DeferredCommand(
            id=f"dfr_{ULID()}", decision_id=None, command=command, payload=dict(payload),
            labels=tuple(labels), origin=origin, actor=scope.actor,
            idempotency_key=idempotency_key, evidence_ref=evidence_ref,
            upload_keys=tuple(upload_keys), state="provisional", reason=None,
            created_at=now, updated_at=now, compartment=scope.compartment)
        label = doc_label(scope, d.labels)
        slot_id = None if idempotency_key is None else key_slot_id(scope, command, idempotency_key)
        for attempt in range(_RETRIES):
            try:
                async with self._storage().unit_of_work(scope) as uow:
                    slot_version = None
                    if slot_id is not None:
                        slot_version = await self._check_slot(uow, scope, slot_id, now)
                    await uow.documents.put(scope, COLLECTION, d.id, _body(d), label=label,
                                            expected_version=None)
                    if slot_id is not None:
                        await uow.documents.put(scope, KEY_COLLECTION, slot_id,
                                                {"deferral_id": d.id}, label=label,
                                                expected_version=slot_version)
                return d
            except VersionConflict:
                # 占位输给了并发的同一件事：重读，下一轮会看到它占着的那份
                if attempt == _RETRIES - 1:
                    raise
        raise AssertionError("unreachable")

    @staticmethod
    async def _check_slot(uow: UnitOfWork, scope: Scope, slot_id: str,
                          now: datetime) -> int | None:
        """读占位：位上那份还没终了抛 ``DeferralBusy``；交回占位的版本（没有为 ``None``）。

        超过 ``ORPHAN_AGE`` 的 ``provisional`` 是孤儿（写暂存后、过闸前进程退出），不再占位，
        免得同一件事要等到每日清扫之后才能重来；孤儿本身仍由清扫删。
        """
        slot = await uow.documents.get(scope, KEY_COLLECTION, slot_id)
        if slot is None:
            return None
        held = await uow.documents.get(scope, COLLECTION, slot.body["deferral_id"])
        if held is None:
            return slot.version
        current = _command_of(held)
        orphan = current.state == "provisional" and current.created_at < now - ORPHAN_AGE
        if current.state in _LIVE and not orphan:
            raise DeferralBusy(current)
        return slot.version

    async def attach(self, scope: Scope, deferral_id: str, decision_id: str, *,
                     reason: str | None = None) -> DeferredCommand:
        """挂上判定号与理由，``provisional`` → ``waiting``。

        已 ``running``、已终了、已作废的原样交回（拍板事件先到）；同一判定号已在 ``waiting`` 的
        原样交回。

        Raises:
            NotFound: 暂存不存在。
            ConflictError: 已在 ``waiting`` 却挂的是另一个判定号。
        """
        now = self._clock()

        def step(cur: DeferredCommand | None) -> DeferredCommand | None:
            """只有 provisional 迁移。"""
            if cur is None:
                raise NotFound(f"暂存 {deferral_id} 不存在")
            if cur.state == "waiting" and cur.decision_id != decision_id:
                raise ConflictError(f"暂存 {deferral_id} 已挂上别的判定")
            if cur.state != "provisional":
                return None
            return replace(cur, state="waiting", decision_id=decision_id,
                           decision_reason=reason, updated_at=now)

        before, after = await self._mutate(scope, deferral_id, step)
        result = after or before
        assert result is not None  # step 对不存在的已抛错
        return result

    async def drop(self, scope: Scope, deferral_id: str) -> None:
        """删掉一份 ``provisional``。

        Raises:
            NotFound: 暂存不存在。
            ConflictError: 不在 ``provisional``（已挂上判定或已被领走）。
        """
        for attempt in range(_RETRIES):
            try:
                async with self._storage().unit_of_work(scope) as uow:
                    doc = await uow.documents.get(scope, COLLECTION, deferral_id)
                    if doc is None:
                        raise NotFound(f"暂存 {deferral_id} 不存在")
                    if doc.body["state"] != "provisional":
                        raise ConflictError(
                            f"暂存 {deferral_id} 是 {doc.body['state']}，只能删 provisional")
                    await uow.documents.delete(scope, COLLECTION, deferral_id,
                                               expected_version=doc.version)
                return
            except VersionConflict:
                if attempt == _RETRIES - 1:
                    raise

    async def get(self, scope: Scope, deferral_id: str) -> DeferredCommand | None:
        """按号读；不存在或属于别的主人交回 ``None``。"""
        doc = await self._storage().documents.get(scope, COLLECTION, deferral_id)
        return None if doc is None else _command_of(doc)

    async def waiting_for_key(self, scope: Scope, idempotency_key: str) -> DeferredCommand | None:
        """同一幂等键还在 ``waiting`` 的那份（多份时取最早建的）；没有交回 ``None``。"""
        page = await self._storage().documents.query(
            scope, COLLECTION, where={"idempotency_key": idempotency_key, "state": "waiting"},
            order_by="created_at", limit=1)
        return _command_of(page.items[0]) if page.items else None

    async def claim(self, scope: Scope, deferral_id: str, *,
                    decision_id: str | None = None) -> DeferredCommand | None:
        """领走去执行：``provisional`` 或 ``waiting`` → ``running``，比较交换只成功一次。

        已被领走、已终了、已作废、不存在交回 ``None``。

        Raises:
            ConflictError: 给了 ``decision_id``，暂存上已有且不同。
        """
        now = self._clock()

        def step(cur: DeferredCommand | None) -> DeferredCommand | None:
            """只领 provisional 与 waiting；判定号补上或核对。"""
            if cur is None or cur.state not in _CLAIMABLE:
                return None
            if decision_id is not None and cur.decision_id not in (None, decision_id):
                raise ConflictError(f"暂存 {deferral_id} 挂的是另一个判定")
            return replace(cur, state="running", updated_at=now,
                           decision_id=cur.decision_id or decision_id)

        _, after = await self._mutate(scope, deferral_id, step)
        return after

    async def finish(self, scope: Scope, deferral_id: str, *,
                     state: Literal["done", "failed", "unknown"], reason: str | None) -> None:
        """``running`` → 终态，入参清空。

        Raises:
            ValueError: ``state`` 不是终态。
            NotFound: 暂存不存在。
            ConflictError: 不在 ``running``。
        """
        if state not in _FINISHED:
            raise ValueError(f"finish 的状态只能是 done、failed、unknown，不能是 {state!r}")
        now = self._clock()

        def step(cur: DeferredCommand | None) -> DeferredCommand | None:
            """只从 running 迁移。"""
            if cur is None:
                raise NotFound(f"暂存 {deferral_id} 不存在")
            if cur.state != "running":
                raise ConflictError(f"暂存 {deferral_id} 是 {cur.state}，只能从 running 记终态")
            return replace(cur, state=state, reason=reason, payload=None, updated_at=now)

        await self._mutate(scope, deferral_id, step)

    async def void(self, scope: Scope, deferral_id: str, *, reason: str) -> bool:
        """作废 ``provisional`` 或 ``waiting``，入参清空；其余（含不存在）交回 ``False``。"""
        now = self._clock()

        def step(cur: DeferredCommand | None) -> DeferredCommand | None:
            """只作废还没执行的。"""
            if cur is None or cur.state not in _CLAIMABLE:
                return None
            return replace(cur, state="void", reason=reason, payload=None, updated_at=now)

        _, after = await self._mutate(scope, deferral_id, step)
        return after is not None

    async def stale(self, scope: Scope, *, states: Collection[DeferredState],
                    older_than: datetime) -> list[DeferredCommand]:
        """``created_at`` 早于 ``older_than`` 的、状态在 ``states`` 里的暂存，按建立时间升序。

        Raises:
            ValueError: ``older_than`` 不带时区，或 ``states`` 里有不认识的状态。
        """
        cutoff = _stamp(older_than)
        unknown = set(states) - _STATES
        if unknown:
            raise ValueError(f"不认识的暂存状态：{sorted(unknown)}")
        if not states:
            return []
        where = {"state": {"$in": sorted(states)}, "created_at": {"$lt": cutoff}}
        found: list[DeferredCommand] = []
        after: str | None = None
        while True:
            page = await self._storage().documents.query(
                scope, COLLECTION, where=where, order_by="created_at", limit=_PAGE, after=after)
            found.extend(_command_of(doc) for doc in page.items)
            if page.next_after is None:
                return found
            after = page.next_after

    async def prune_keys(self, scope: Scope) -> int:
        """删掉指向已终了或已不存在的暂存的占位，交回删了几个（每日清扫调）。

        每个占位一个事务：重读它指向的暂存，还没终了就留着；删时带占位的版本，并发占位刚改过它
        （``VersionConflict``）或刚删过（``NotFound``）就跳过，留给下一次清扫。
        """
        pruned = 0
        after: str | None = None
        while True:
            page = await self._storage().documents.query(scope, KEY_COLLECTION, limit=_PAGE,
                                                         after=after)
            for slot in page.items:
                try:
                    async with self._storage().unit_of_work(scope) as uow:
                        held = await uow.documents.get(scope, COLLECTION,
                                                       slot.body["deferral_id"])
                        if held is not None and held.body["state"] in _LIVE:
                            continue
                        await uow.documents.delete(scope, KEY_COLLECTION, slot.id,
                                                   expected_version=slot.version)
                    pruned += 1
                except (VersionConflict, NotFound):
                    logger.info("占位 %s 读到后被并发改过，留给下一次清扫", slot.id)
            if page.next_after is None:
                return pruned
            after = page.next_after

    async def _mutate(
        self, scope: Scope, deferral_id: str,
        step: Callable[[DeferredCommand | None], DeferredCommand | None],
    ) -> tuple[DeferredCommand | None, DeferredCommand | None]:
        """读、按 ``step`` 判、带期望版本写回；输给并发写就重读重判。

        ``step`` 收到当前暂存（不存在为 ``None``），交回要写的新暂存，或 ``None`` 表示不写；
        它抛的异常原样往外抛。交回（迁移前，写下的新暂存或 ``None``）。
        """
        for attempt in range(_RETRIES):
            try:
                async with self._storage().unit_of_work(scope) as uow:
                    doc = await uow.documents.get(scope, COLLECTION, deferral_id)
                    before = None if doc is None else _command_of(doc)
                    after = step(before)
                    if doc is not None and after is not None:
                        await uow.documents.put(
                            scope, COLLECTION, deferral_id, _body(after),
                            label=doc_label(scope, after.labels, compartment=after.compartment),
                            expected_version=doc.version)
                return before, after
            except VersionConflict:
                # 比较交换输了：别人刚改过，重读后按新状态再判一次
                if attempt == _RETRIES - 1:
                    raise
        raise AssertionError("unreachable")


def _run_target(envelope: EventEnvelope) -> tuple[str, str, Basis] | None:
    """执行分支认的事件：交回（暂存号，判定号，依据）；不归执行分支的交回 ``None``。

    ``DecisionMade(approved)`` → ``owner_said``；``SilenceSettled(act=true)`` → ``silence_rule``。
    第一版的 ``DecisionMade`` 没有 ``deferral_ref`` 这个键，同样不归这里。
    """
    payload = envelope.payload
    ref = payload.get("deferral_ref")
    if not ref:
        return None
    if envelope.type == "governance.DecisionMade" and payload["resolution"] == "approved":
        return ref, payload["decision_id"], "owner_said"
    if envelope.type == "governance.SilenceSettled" and payload["act"] is True:
        return ref, payload["decision_id"], "silence_rule"
    return None


def _void_target(envelope: EventEnvelope) -> tuple[str, str] | None:
    """作废分支认的事件：交回（暂存号，作废原因短码）；不归作废分支的交回 ``None``。"""
    payload = envelope.payload
    ref = payload.get("deferral_ref")
    if not ref:
        return None
    if envelope.type == "governance.DecisionMade" and payload["resolution"] == "rejected":
        return ref, "rejected"
    if envelope.type == "governance.SilenceSettled" and payload["act"] is False:
        return ref, "silence_skip"
    if envelope.type == "governance.DecisionWithdrawn":
        return ref, "withdrawn"
    return None


class DeferredRunner:
    """门后执行的处理器（契约稿第 4.3 节）：执行、作废、清孤儿、重启恢复。

    组合模块把 ``run_branch`` 绑到 ``commands.deferred_run``、``void_branch`` 绑到
    ``commands.deferred_void``（两者订阅同样的治理事件、各取所需），``on_timer`` 绑到
    ``commands.deferred_sweep``，``recover_all`` 作就绪回调。事件至少投递一次；``claim`` 保证只执行
    一次，``void`` 只作废还没执行的，重复事件都是空操作。

    两条已知限制：

    - **单进程假设**：``recover_all`` 把每位主人所有 ``running`` 的暂存一律记 ``unknown``——它假定
      启动时没有别的进程正在执行门后命令。同一个库上同时跑两个服务进程时，后起的那个会把前一个
      正在执行的记成结果不明（处理函数照样跑完，判定上已记的结果不动，只是暂存与「等我」多一件）。
    - **挂判定失败**：总线过闸得到 ``confirm`` 后 ``attach`` 若抛错（库在这一刻出错），判定在等、暂存
      却还是 ``provisional``；总线记 ERROR（含判定号与暂存号）并照常往外抛。这份暂存一小时后会被当
      孤儿清掉（清扫看不到判定：内核不读治理的库），之后主人批准时领不到，处理器记 ERROR 说明
      「批准了却没有暂存」，命令不会执行，要主人重新交代。
    - **过闸太久的同键**：``provisional`` 超过 ``ORPHAN_AGE`` 不再占位（否则进程退出留下的孤儿要挡同一件事
      到每日清扫）。过闸本身超过这么久才 ``attach`` 时，这期间同键再来的请求会另写一份、也进「等我」，
      同一幂等键就有两件在等；``waiting_for_key`` 交回最早的那件。
    - **新主人的清扫定时**：孤儿清扫的定时只在 ``recover_all``（启动时）给已有数据的主人补排；进程
      运行期间新来的主人要等下一次重启才有清扫定时，这之前他的孤儿 ``provisional`` 不会被删。
    """

    def __init__(self, *, store: DeferredStore, bus: Callable[[], CommandBus],
                 gate: Callable[[], Gate], storage: Callable[[], Storage],
                 issuer: Callable[[], ScopeIssuer], scheduler: Callable[[], Scheduler],
                 clock: Callable[[], datetime]) -> None:
        """注入暂存、命令总线、闸门、存储、签发器、定时器（后五样取用时再解析）与时钟。"""
        self._store = store
        self._bus = bus
        self._gate = gate
        self._storage = storage
        self._issuer = issuer
        self._scheduler = scheduler
        self._clock = clock

    async def _scope(self, owner_id: str) -> Scope:
        """这位主人的系统作用域；主人不是 active 时抛 ``OwnerInactive``（事件留着，恢复后重投）。"""
        return await self._issuer().system(OwnerId(owner_id), actor_id=_ACTOR_ID)

    async def run_branch(self, envelope: EventEnvelope) -> None:
        """拍板批准或久不回按说好的办：经 ``CommandBus.resume`` 执行；别的事件什么都不做。

        暂存上已挂的判定号与事件的对不上时记 ERROR、不执行：这条事件不属于这份暂存，重投也不会变，
        抛出去只会让分发器一直重试、卡住这位主人后面的门后执行。处理函数自己抛的错照常往外抛
        （``resume`` 已记 ``unknown``，重投时领不到、不会重发）。
        """
        target = _run_target(envelope)
        if target is None:
            return
        deferral_id, decision_id, basis = target
        scope = await self._scope(envelope.owner_id)
        current = await self._store.get(scope, deferral_id)
        if current is not None and current.decision_id not in (None, decision_id):
            logger.error("暂存 %s 挂的判定与事件 %s 的判定 %s 对不上，不执行",
                         deferral_id, envelope.event_id, decision_id)
            return
        result = await self._bus().resume(scope, deferral_id, decision_id=decision_id,
                                          basis=basis)
        if result.reason == "already_handled" and current is None:
            # 批准了却没有这份暂存（挂判定失败后被当孤儿清掉）：命令不会执行，说清楚
            logger.error("判定 %s 已批准，暂存 %s 却不存在，命令不会执行", decision_id,
                         deferral_id)

    async def void_branch(self, envelope: EventEnvelope) -> None:
        """拒绝、久不回不办、收回：作废暂存并删掉它的上传；别的事件什么都不做。"""
        target = _void_target(envelope)
        if target is None:
            return
        deferral_id, reason = target
        await self._void(await self._scope(envelope.owner_id), deferral_id, reason=reason)

    async def _void(self, scope: Scope, deferral_id: str, *, reason: str) -> None:
        """作废一份还没执行的暂存；作废了就逐个删 ``upload_keys``（已经不在的记 WARNING 后继续）。"""
        if not await self._store.void(scope, deferral_id, reason=reason):
            return
        voided = await self._store.get(scope, deferral_id)
        if voided is None:
            raise NotFound(f"暂存 {deferral_id} 刚作废却读不到")
        await self._delete_uploads(scope, voided)

    async def _delete_uploads(self, scope: Scope, deferred: DeferredCommand) -> None:
        """逐个删暂存的 ``upload_keys``；已经不在的记 WARNING 后继续（作废与清孤儿共用）。"""
        blobs = self._storage().blobs
        for key in deferred.upload_keys:
            try:
                await blobs.delete(scope, BlobRef(key, 0, ""))
            except NotFound:
                # 对象已经没了（别处删过）：要删的本来就不在，记下来继续删别的
                logger.warning("暂存 %s 的上传 %s 已不在", deferred.id, key)

    async def on_timer(self, envelope: EventEnvelope) -> None:
        """清理定时到点：删 1 小时前还没挂上判定的孤儿 ``provisional``，再排下一次（清失败也排）。"""
        if envelope.payload["topic"] != DEFERRED_SWEEP_TOPIC:
            return
        scope = await self._scope(envelope.owner_id)
        try:
            await self.sweep(scope)
        finally:
            await self._schedule_next(scope)

    async def sweep(self, scope: Scope) -> int:
        """删这位主人的孤儿 ``provisional`` 与它们的上传，再回收用完的幂等键占位；交回删了几份暂存。

        读到之后刚被挂上判定或领走的（``ConflictError``）、刚被删掉的（``NotFound``）不再是孤儿，
        记 INFO 跳过。
        """
        orphans = await self._store.stale(scope, states={"provisional"},
                                          older_than=self._clock() - ORPHAN_AGE)
        dropped = await self._drop_orphans(scope, orphans)
        # 孤儿删掉之后再清占位：指向已终了或已删掉的暂存的那些一并回收
        await self._store.prune_keys(scope)
        return dropped

    async def _drop_orphans(self, scope: Scope, orphans: Sequence[DeferredCommand]) -> int:
        """逐个删孤儿与它的上传，交回删了几份。"""
        dropped = 0
        for orphan in orphans:
            try:
                await self._store.drop(scope, orphan.id)
            except (ConflictError, NotFound):
                logger.info("暂存 %s 读到后已不是孤儿，跳过", orphan.id)
                continue
            await self._delete_uploads(scope, orphan)
            dropped += 1
        return dropped

    async def _schedule_next(self, scope: Scope) -> None:
        """排下一次清理：一天之后。"""
        await self._scheduler().schedule(scope, key=DEFERRED_SWEEP_KEY,
                                         at=self._clock() + SWEEP_EVERY,
                                         topic=DEFERRED_SWEEP_TOPIC, payload={})

    async def ensure_sweep(self, scope: Scope) -> None:
        """保证这位主人有一个待触发的清理定时。"""
        if not await self._scheduler().pending(scope, topic=DEFERRED_SWEEP_TOPIC):
            await self._schedule_next(scope)

    async def recover_all(self) -> None:
        """启动时：每位主人 ``running`` 的暂存一律记 ``unknown``、不重跑，并保证有清理定时。

        主人不是 active 的跳过并记 WARNING。
        """
        skipped: list[str] = []
        async for owner in self._storage().owners():
            try:
                scope = await self._scope(owner)
            except OwnerInactive:
                skipped.append(owner)
                continue
            await self.recover(scope)
            await self.ensure_sweep(scope)
        if skipped:
            logger.warning("门后执行的重启恢复跳过了不是 active 的主人：%s", "、".join(skipped))

    async def recover(self, scope: Scope) -> None:
        """把这位主人 ``running`` 的暂存记 ``unknown``：先在判定上记结果不明，再记暂存的终态。

        先记判定：若记完判定、记暂存之前又退出，下次重启再记一遍同样的 ``unknown`` 是空操作。
        判定上已记过结果（处理函数跑完、``record`` 提交了、``finish`` 之前退出）时 ``record`` 抛
        ``ConflictError``：记 WARNING（含判定号），已记的结果不动，暂存照样进 ``unknown``。
        """
        for running in await self._store.stale(scope, states={"running"},
                                               older_than=_FAR_FUTURE):
            if running.decision_id is None:
                logger.warning("暂存 %s 在执行中却没有判定号，只记暂存 unknown", running.id)
            else:
                try:
                    await self._gate().record(scope, running.decision_id, outcome="unknown",
                                              receipt_ref=None)
                except ConflictError:
                    logger.warning("暂存 %s 的判定 %s 已记过结果，不改；暂存记 unknown",
                                   running.id, running.decision_id)
            await self._store.finish(scope, running.id, state="unknown", reason="restart")
