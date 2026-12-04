"""长期授权的两个文档集合（契约稿第 12.4 节）：``governance.grant``、``governance.grant_use``。

授权文档的正文是普通 JSON（不是序列化对象），时间一律存 UTC 的 ISO 串（同一格式，按字串比较即按
时间比较）。读出的 ``GrantRecord`` 带文档版本，改写一律带 ``expected_version``（比较交换）。
用到记录的 id 取闸门的判定号，同一判定只记一份。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from typing import TYPE_CHECKING, Any, cast

from server.contexts.governance.api import (
    CounterpartyRule,
    Grant,
    GrantCondition,
    GrantSchedule,
    GrantScope,
    GrantUse,
)

if TYPE_CHECKING:
    from server.kernel.scope import Scope
    from server.kernel.storage.ports import Document, DocumentStore

GRANTS = "governance.grant"
"""授权文档集合，每条授权一份。"""
USES = "governance.grant_use"
"""用到记录集合，每次用到一份，id 是判定号。"""
MAX_RUNS = 10
"""文档里留最近几次定期到点的记录。"""


def iso(at: datetime) -> str:
    """时间 → UTC ISO 串（存库与比较用的统一格式）。"""
    return at.astimezone(UTC).isoformat()


def _when(text: str | None) -> datetime | None:
    """ISO 串 → 时间；空为 None。"""
    return None if text is None else datetime.fromisoformat(text)


@dataclass(frozen=True)
class GrantRecord:
    """一份授权文档：授权本身（状态未按时间折算）与附加的簿记。

    Attributes:
        grant: 授权。
        version: 文档版本（改写时比较交换）。
        uses_count: 用到的总次数。
        last_used_at: 最近一次用到。
        expired_at: 到期改状态的时刻。
        extended_at: 最近一次延期的时刻（到期提醒据此判「延过没有」）。
        next_run_at: 定期授权下一次到点。
        runs: 最近几次到点 ``{"at", "run_key"}``，新的在后。
        owner_tz: 建时主人的时区（只作展示，判条件以当时的资料为准）。
    """

    grant: Grant
    version: int
    uses_count: int = 0
    last_used_at: datetime | None = None
    expired_at: datetime | None = None
    extended_at: datetime | None = None
    next_run_at: datetime | None = None
    runs: tuple[dict[str, str], ...] = field(default_factory=tuple)
    owner_tz: str = "UTC"


def _scope_body(scope: GrantScope) -> dict[str, Any]:
    """范围 → 正文字段。"""
    schedule = scope.schedule
    return {
        "effect": scope.effect,
        "actions": list(scope.actions),
        "rules": [{"kind": r.kind, "ref": r.ref, "label": r.label}
                  for r in scope.counterparty_rules],
        "conditions": [{"kind": c.kind, "params": dict(c.params)} for c in scope.conditions],
        "until": iso(scope.until),
        "schedule": None if schedule is None else {
            "kind": schedule.kind, "at": schedule.at, "day": schedule.day,
            "brief": schedule.brief, "on": schedule.on.isoformat() if schedule.on else None},
    }


def to_body(rec: GrantRecord) -> dict[str, Any]:
    """授权记录 → 文档正文。"""
    g = rec.grant
    return {
        **_scope_body(g.scope),
        "state": g.state, "summary": g.summary, "source_message_id": g.source_message_id,
        "created_at": iso(g.created_at),
        "confirmed_at": iso(g.confirmed_at) if g.confirmed_at else None,
        "revoked_at": iso(g.revoked_at) if g.revoked_at else None,
        "uses_count": rec.uses_count,
        "last_used_at": iso(rec.last_used_at) if rec.last_used_at else None,
        "expired_at": iso(rec.expired_at) if rec.expired_at else None,
        "extended_at": iso(rec.extended_at) if rec.extended_at else None,
        "next_run_at": iso(rec.next_run_at) if rec.next_run_at else None,
        "runs": [dict(r) for r in rec.runs], "owner_tz": rec.owner_tz,
    }


def _scope_of(body: dict[str, Any]) -> GrantScope:
    """正文 → 范围（构造时的校验照常跑：库里有坏数据就响）。"""
    raw = body["schedule"]
    schedule = None if raw is None else GrantSchedule(
        kind=raw["kind"], at=raw["at"], day=int(raw["day"]), brief=raw["brief"],
        on=date.fromisoformat(raw["on"]) if raw["on"] else None)
    return GrantScope(
        effect=body["effect"], actions=tuple(body["actions"]),
        counterparty_rules=tuple(CounterpartyRule(r["kind"], r["ref"], r["label"])
                                 for r in body["rules"]),
        conditions=tuple(GrantCondition(c["kind"], dict(c["params"]))
                         for c in body["conditions"]),
        until=datetime.fromisoformat(body["until"]), schedule=schedule)


def from_doc(doc: Document) -> GrantRecord:
    """文档 → 授权记录。"""
    b = doc.body
    grant = Grant(
        id=doc.id, scope=_scope_of(b), summary=b["summary"], state=b["state"],
        source_message_id=b["source_message_id"],
        created_at=datetime.fromisoformat(b["created_at"]),
        confirmed_at=_when(b["confirmed_at"]), revoked_at=_when(b["revoked_at"]),
        label=doc.label)
    return GrantRecord(
        grant=grant, version=doc.version, uses_count=int(b["uses_count"]),
        last_used_at=_when(b["last_used_at"]), expired_at=_when(b["expired_at"]),
        extended_at=_when(b["extended_at"]), next_run_at=_when(b["next_run_at"]),
        runs=tuple(cast("list[dict[str, str]]", b["runs"])), owner_tz=b["owner_tz"])


async def load(docs: DocumentStore, scope: Scope, grant_id: str) -> GrantRecord | None:
    """读一条授权；不存在（或属于别的主人）为 None。"""
    doc = await docs.get(scope, GRANTS, grant_id)
    return None if doc is None else from_doc(doc)


async def save(docs: DocumentStore, scope: Scope, rec: GrantRecord, *,
               new: bool = False) -> GrantRecord:
    """写回一条授权（新建或按版本改写），交回带新版本的记录。"""
    doc = await docs.put(scope, GRANTS, rec.grant.id, to_body(rec), label=rec.grant.label,
                         expected_version=None if new else rec.version)
    return from_doc(doc)


async def all_grants(docs: DocumentStore, scope: Scope,
                     where: dict[str, Any] | None = None) -> list[GrantRecord]:
    """翻完这位主人的授权（可按顶层字段筛），最早建的在前。"""
    out: list[GrantRecord] = []
    after: str | None = None
    while True:
        page = await docs.query(scope, GRANTS, where=where, limit=100, after=after)
        out.extend(from_doc(d) for d in page.items)
        if page.next_after is None:
            break
        after = page.next_after
    return sorted(out, key=lambda r: (r.grant.created_at, r.grant.id))


def use_body(grant_id: str, *, decision_id: str, action: str,
             counterparty_ids: tuple[str, ...], at: datetime) -> dict[str, Any]:
    """一次用到的正文。"""
    return {"grant_id": grant_id, "decision_id": decision_id, "action": action,
            "counterparty_ids": list(counterparty_ids), "at": iso(at)}


def use_of(doc: Document) -> GrantUse:
    """用到文档 → ``GrantUse``。"""
    b = doc.body
    return GrantUse(datetime.fromisoformat(b["at"]), b["decision_id"], b["action"],
                    tuple(b["counterparty_ids"]))


async def uses_since(docs: DocumentStore, scope: Scope, grant_id: str,
                     since: datetime) -> int:
    """这条授权自 ``since`` 起用到了几次（``max_per_week`` 数本周用）。"""
    count = 0
    after: str | None = None
    where = {"grant_id": grant_id, "at": {"$gte": iso(since)}}
    while True:
        page = await docs.query(scope, USES, where=where, limit=100, after=after)
        count += len(page.items)
        if page.next_after is None:
            return count
        after = page.next_after


async def recent_uses(docs: DocumentStore, scope: Scope, grant_id: str,
                      limit: int) -> list[GrantUse]:
    """最近的用到记录，新的在前。"""
    page = await docs.query(scope, USES, where={"grant_id": grant_id}, order_by="-at",
                            limit=limit)
    return [use_of(d) for d in page.items]


__all__ = ["GRANTS", "MAX_RUNS", "USES", "GrantRecord", "all_grants", "from_doc", "iso",
           "load", "recent_uses", "save", "to_body", "use_body", "use_of",
           "uses_since"]
