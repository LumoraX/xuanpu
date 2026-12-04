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

存在主人自己的文档存储里（集合 ``kernel.deferred_command``），文档标签取 ``labels`` 里最不可信的
``trust``、最严的 ``sensitivity``（隔间取作用域的）；内存、SQLite、Postgres 存储都能用。时间存成
带时区、UTC、微秒精度的 ISO 字串，按字典序比较即按时间比较。
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any, Literal, Protocol, get_args

from ulid import ULID

from server.kernel.errors import ConflictError
from server.kernel.gate.ports import Origin
from server.kernel.scope import Actor, Compartment, Label
from server.kernel.storage.ports import NotFound, VersionConflict

if TYPE_CHECKING:
    from collections.abc import Callable, Collection, Mapping, Sequence

    from server.kernel.scope import Scope, Sensitivity, Trust
    from server.kernel.storage.ports import Document, Storage

__all__ = [
    "COLLECTION",
    "ORPHAN_AGE",
    "DeferredCommand",
    "DeferredState",
    "DeferredStore",
    "DocumentDeferredStore",
]

DeferredState = Literal["provisional", "waiting", "running", "done", "failed", "unknown", "void"]
"""暂存的状态。"""

COLLECTION = "kernel.deferred_command"
"""暂存文档的集合名。"""

ORPHAN_AGE = timedelta(hours=1)
"""``provisional`` 超过这么久还没挂上判定的是孤儿（写暂存后、过闸前进程退出）。"""

_STATES: frozenset[str] = frozenset(get_args(DeferredState))
_CLAIMABLE = frozenset({"provisional", "waiting"})
_FINISHED = frozenset({"done", "failed", "unknown"})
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


class DeferredStore(Protocol):
    """暂存端口；真实现 ``DocumentDeferredStore``。"""

    async def put_provisional(self, scope: Scope, *, command: str, payload: Mapping[str, Any],
                              labels: Sequence[Label], origin: Origin,
                              idempotency_key: str | None, evidence_ref: str | None,
                              upload_keys: Sequence[str] = ()) -> DeferredCommand:
        """写一份 ``provisional`` 暂存；执行者取 ``scope.actor``。"""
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


def doc_label(scope: Scope, labels: Sequence[Label]) -> Label:
    """暂存文档的标签：作用域的隔间，``labels`` 里最不可信的 trust、最严的 sensitivity。

    没有标签（主人本人、没用到任何数据）时就是主人自己的：``trust="owner"``、``normal``。
    """
    owner: Trust = "owner"
    normal: Sensitivity = "normal"
    trust = max((lb.trust for lb in labels), key=_TRUST_RANK.__getitem__, default=owner)
    sensitivity = max((lb.sensitivity for lb in labels), key=_SENSITIVITY_RANK.__getitem__,
                      default=normal)
    return Label(scope.compartment, trust, sensitivity)


def _body(d: DeferredCommand) -> dict[str, Any]:
    """暂存的文档正文（id 是文档 id，不进正文）。"""
    return {"decision_id": d.decision_id, "command": d.command, "payload": d.payload,
            "labels": [_label_json(lb) for lb in d.labels], "origin": d.origin.value,
            "actor": {"kind": d.actor.kind, "id": d.actor.id},
            "idempotency_key": d.idempotency_key, "evidence_ref": d.evidence_ref,
            "upload_keys": list(d.upload_keys), "state": d.state, "reason": d.reason,
            "created_at": _stamp(d.created_at), "updated_at": _stamp(d.updated_at),
            "decision_reason": d.decision_reason}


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
        decision_reason=b["decision_reason"])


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
        """写一份 ``provisional`` 暂存；执行者取 ``scope.actor``。"""
        now = self._clock()
        d = DeferredCommand(
            id=f"dfr_{ULID()}", decision_id=None, command=command, payload=dict(payload),
            labels=tuple(labels), origin=origin, actor=scope.actor,
            idempotency_key=idempotency_key, evidence_ref=evidence_ref,
            upload_keys=tuple(upload_keys), state="provisional", reason=None,
            created_at=now, updated_at=now)
        async with self._storage().unit_of_work(scope) as uow:
            await uow.documents.put(scope, COLLECTION, d.id, _body(d),
                                    label=doc_label(scope, d.labels), expected_version=None)
        return d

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
                            label=doc_label(scope, after.labels), expected_version=doc.version)
                return before, after
            except VersionConflict:
                # 比较交换输了：别人刚改过，重读后按新状态再判一次
                if attempt == _RETRIES - 1:
                    raise
        raise AssertionError("unreachable")
