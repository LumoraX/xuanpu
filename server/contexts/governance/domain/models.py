"""治理的领域模型：判定、撤回句柄、留痕行，以及与文档 body 的互转。"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, Literal

from server.kernel.gate.ports import Origin
from server.kernel.scope import Actor


def stamp(dt: datetime) -> str:
    """时间存成可按字典序比较的字符串：要求带时区，换成 UTC 后取微秒精度的 ISO 格式。"""
    if dt.tzinfo is None or dt.utcoffset() is None:
        raise ValueError("时间必须带时区")
    return dt.astimezone(UTC).isoformat(timespec="microseconds")


def parse(text: str) -> datetime:
    """``stamp`` 的逆：把存着的字符串读回带时区的时间。"""
    return datetime.fromisoformat(text)


def _stamp_opt(dt: datetime | None) -> str | None:
    """可空时间转字符串。"""
    return None if dt is None else stamp(dt)


def _parse_opt(text: str | None) -> datetime | None:
    """可空字符串转时间。"""
    return None if text is None else parse(text)


@dataclass(frozen=True, kw_only=True)
class Decision:
    """一次过闸（文档 ``governance.decision``）。"""

    id: str
    effect: str
    action: str
    target: str | None
    origin: Origin
    tainted: bool
    summary: str
    verdict: Literal["allow", "confirm", "deny"]
    rule: str
    reason: str
    outcome: Literal["done", "failed", "unknown"] | None = None
    receipt_ref: str | None = None
    waiting: Literal["none", "confirm", "unknown_outcome"] = "none"
    resolution: Literal["approved", "rejected", "silence_act", "silence_skip",
                        "withdrawn"] | None = None
    basis: Literal["owner_said", "grant", "silence_rule", "seat_accepted"] | None = None
    grant_id: str | None = None
    wait_until: datetime | None = None
    on_silence: Literal["do", "skip"] | None = None
    created_at: datetime
    resolved_at: datetime | None = None
    idempotency_key: str | None = None
    commission_id: str | None = None
    # 第二版加法（W3-0 契约稿第 3.3 节）：旧文档没有这些键，读成空
    evidence_ref: str | None = None
    draft_ref: str | None = None
    answers: str | None = None
    deferral_ref: str | None = None
    claimed_origin: str | None = None
    counterparty_ids: tuple[str, ...] = ()
    deadline: datetime | None = None
    settle_reason: str | None = None

    @property
    def is_waiting(self) -> bool:
        """还在「等我」：进了等待状态且没拍板。"""
        return self.waiting != "none" and self.resolution is None

    @property
    def allows_effect(self) -> bool:
        """放行了：直接放行，或要确认且主人批准了、或久不回按说好的办；可以记动作的结果。"""
        return self.verdict == "allow" or (
            self.verdict == "confirm" and self.resolution in ("approved", "silence_act"))

    @property
    def is_settled(self) -> bool:
        """已了结：拍过板，或不用等且（被拒或有了确定结果）。"""
        return self.resolution is not None or (
            self.waiting == "none"
            and (self.verdict == "deny" or self.outcome in ("done", "failed"))
        )

    def to_body(self) -> dict[str, Any]:
        """转成文档 body（时间用 ``stamp``，枚举存字符串）。"""
        return {
            "effect": self.effect, "action": self.action, "target": self.target,
            "origin": str(self.origin.value), "tainted": self.tainted,
            "summary": self.summary, "verdict": self.verdict, "rule": self.rule,
            "reason": self.reason, "outcome": self.outcome,
            "receipt_ref": self.receipt_ref, "waiting": self.waiting,
            "resolution": self.resolution, "basis": self.basis,
            "grant_id": self.grant_id, "wait_until": _stamp_opt(self.wait_until),
            "on_silence": self.on_silence, "created_at": stamp(self.created_at),
            "resolved_at": _stamp_opt(self.resolved_at),
            "idempotency_key": self.idempotency_key,
            "commission_id": self.commission_id,
            "evidence_ref": self.evidence_ref, "draft_ref": self.draft_ref,
            "answers": self.answers, "deferral_ref": self.deferral_ref,
            "claimed_origin": self.claimed_origin,
            "counterparty_ids": list(self.counterparty_ids),
            "deadline": _stamp_opt(self.deadline), "settle_reason": self.settle_reason,
        }

    @classmethod
    def from_body(cls, id: str, body: dict[str, Any]) -> Decision:
        """从文档 body 还原；第一版的键缺了直接抛 ``KeyError``，不补默认。

        第二版加的键用 ``.get``：合并前写的文档没有它们，按「没记」读成空。
        """
        counterparties = body.get("counterparty_ids")
        return cls(
            id=id, effect=body["effect"], action=body["action"], target=body["target"],
            origin=Origin(body["origin"]), tainted=body["tainted"],
            summary=body["summary"], verdict=body["verdict"], rule=body["rule"],
            reason=body["reason"], outcome=body["outcome"],
            receipt_ref=body["receipt_ref"], waiting=body["waiting"],
            resolution=body["resolution"], basis=body["basis"],
            grant_id=body["grant_id"], wait_until=_parse_opt(body["wait_until"]),
            on_silence=body["on_silence"], created_at=parse(body["created_at"]),
            resolved_at=_parse_opt(body["resolved_at"]),
            idempotency_key=body["idempotency_key"],
            commission_id=body["commission_id"],
            evidence_ref=body.get("evidence_ref"), draft_ref=body.get("draft_ref"),
            answers=body.get("answers"), deferral_ref=body.get("deferral_ref"),
            claimed_origin=body.get("claimed_origin"),
            counterparty_ids=() if counterparties is None else tuple(counterparties),
            deadline=_parse_opt(body.get("deadline")),
            settle_reason=body.get("settle_reason"),
        )


@dataclass(frozen=True, kw_only=True)
class UndoEntry:
    """一个撤回句柄（文档 ``governance.undo``）。"""

    id: str
    command: str
    inverse: dict[str, Any]
    summary: str
    status: Literal["available", "running", "done", "unknown", "discarded"]
    result: dict[str, Any] | None = None
    created_at: datetime
    expires_at: datetime
    started_at: datetime | None = None

    def to_body(self) -> dict[str, Any]:
        """转成文档 body。"""
        return {
            "command": self.command, "inverse": self.inverse, "summary": self.summary,
            "status": self.status, "result": self.result,
            "created_at": stamp(self.created_at), "expires_at": stamp(self.expires_at),
            "started_at": _stamp_opt(self.started_at),
        }

    @classmethod
    def from_body(cls, id: str, body: dict[str, Any]) -> UndoEntry:
        """从文档 body 还原；缺字段直接抛 ``KeyError``。"""
        return cls(
            id=id, command=body["command"], inverse=body["inverse"],
            summary=body["summary"], status=body["status"], result=body["result"],
            created_at=parse(body["created_at"]), expires_at=parse(body["expires_at"]),
            started_at=_parse_opt(body["started_at"]),
        )


@dataclass(frozen=True, kw_only=True)
class RecordItem:
    """留痕列表的一行（文档 ``governance.record``）；只新建，不改不删。"""

    id: str
    at: datetime
    actor: Actor
    kind: Literal["decided", "outcome", "resolved", "undo_registered",
                  "undo_performed", "forgotten", "settled", "withdrawn"]
    action: str
    summary: str
    effect: str | None = None
    verdict: str | None = None
    outcome: str | None = None
    ref: str | None = None
    undo_id: str | None = None
    target: str | None = None
    origin: str | None = None
    decision_id: str | None = None
    basis: str | None = None

    def to_body(self) -> dict[str, Any]:
        """转成文档 body；另写 ``sort_key``（``stamp(at)|id``）供倒序翻页。"""
        return {
            "at": stamp(self.at), "sort_key": f"{stamp(self.at)}|{self.id}",
            "actor": {"kind": self.actor.kind, "id": self.actor.id},
            "kind": self.kind, "action": self.action, "summary": self.summary,
            "effect": self.effect, "verdict": self.verdict, "outcome": self.outcome,
            "ref": self.ref, "undo_id": self.undo_id,
            "target": self.target, "origin": self.origin, "decision_id": self.decision_id,
            "basis": self.basis,
        }

    @classmethod
    def from_body(cls, id: str, body: dict[str, Any]) -> RecordItem:
        """从文档 body 还原；缺字段直接抛 ``KeyError``。"""
        actor = body["actor"]
        return cls(
            id=id, at=parse(body["at"]), actor=Actor(actor["kind"], actor["id"]),
            kind=body["kind"], action=body["action"], summary=body["summary"],
            effect=body["effect"], verdict=body["verdict"], outcome=body["outcome"],
            ref=body["ref"], undo_id=body["undo_id"],
            # target / origin / decision_id / basis 是后加的字段：旧留痕行没有它们，按「没记」读成 None
            target=body.get("target"), origin=body.get("origin"),
            decision_id=body.get("decision_id"), basis=body.get("basis"),
        )
