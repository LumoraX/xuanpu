"""对话消息与卡片：对外 JSON 形状对应 ``conversation-message.schema.json``。"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import TYPE_CHECKING, Any, Literal

from server.contexts.steward.domain.claims import Claim
from server.kernel.scope import Compartment, Label

if TYPE_CHECKING:
    from collections.abc import Mapping

Role = Literal["owner", "butler"]


@dataclass(frozen=True)
class Attachment:
    """消息附件的引用。"""

    id: str
    name: str
    content_type: str
    size: int


@dataclass(frozen=True)
class ResultCard:
    """结果卡片：一次委托的成果。"""

    title: str
    artifact_ids: tuple[str, ...]


@dataclass(frozen=True)
class DecisionCard:
    """待主人拍板的决定。"""

    decision_id: str
    summary: str


@dataclass(frozen=True)
class ConcernCard:
    """管家的关注：摘要加几个可选的做法。"""

    summary: str
    options: tuple[str, ...]


@dataclass(frozen=True)
class UndoCard:
    """可撤回的一件事。"""

    undo_id: str
    summary: str
    expires_at: datetime


@dataclass(frozen=True)
class SoulProposalCard:
    """管家提议改魂：摘要加新魂全文。"""

    summary: str
    text: str


@dataclass(frozen=True)
class ProfileProposalCard:
    """管家提议改名字或对外名义：摘要加提议的新值（没提议的那样为 None），主人点了才改。"""

    summary: str
    name: str | None
    outward_mode: str | None


Card = (ResultCard | DecisionCard | ConcernCard | UndoCard | SoulProposalCard
        | ProfileProposalCard)


@dataclass(frozen=True)
class Message:
    """一条对话消息。"""

    id: str
    role: Role
    text: str
    at: datetime
    attachments: tuple[Attachment, ...]
    commission_ids: tuple[str, ...]
    cards: tuple[Card, ...]
    label: Label
    n: int
    claims: tuple[Claim, ...] = ()
    asks_owner: bool = False
    proactive: bool = False
    reply_to: str | None = None


def _card_json(card: Card) -> dict[str, Any]:
    """卡片的对外 JSON（按 kind 分派）。"""
    match card:
        case ResultCard():
            return {"kind": "result", "title": card.title,
                    "artifact_ids": list(card.artifact_ids)}
        case DecisionCard():
            return {"kind": "decision", "decision_id": card.decision_id,
                    "summary": card.summary}
        case ConcernCard():
            return {"kind": "concern", "summary": card.summary,
                    "options": list(card.options)}
        case UndoCard():
            return {"kind": "undo", "undo_id": card.undo_id, "summary": card.summary,
                    "expires_at": card.expires_at.isoformat()}
        case SoulProposalCard():
            return {"kind": "soul_proposal", "summary": card.summary, "text": card.text}
        case ProfileProposalCard():
            return {"kind": "profile_proposal", "summary": card.summary, "name": card.name,
                    "outward_mode": card.outward_mode}


def _card_from_json(data: Mapping[str, Any]) -> Card:
    """按 kind 还原卡片；未知 kind 抛 ``ValueError``。"""
    kind = data["kind"]
    if kind == "result":
        return ResultCard(data["title"], tuple(data["artifact_ids"]))
    if kind == "decision":
        return DecisionCard(data["decision_id"], data["summary"])
    if kind == "concern":
        return ConcernCard(data["summary"], tuple(data["options"]))
    if kind == "undo":
        return UndoCard(data["undo_id"], data["summary"],
                        datetime.fromisoformat(data["expires_at"]))
    if kind == "soul_proposal":
        return SoulProposalCard(data["summary"], data["text"])
    if kind == "profile_proposal":
        return ProfileProposalCard(data["summary"], data["name"], data["outward_mode"])
    raise ValueError(f"未知的卡片类型：{kind!r}")


def _claim_json(c: Claim) -> dict[str, Any]:
    """主张的 JSON。"""
    return {"text": c.text, "kind": c.kind, "assertion_id": c.assertion_id}


@dataclass(frozen=True)
class MessagePage:
    """一页消息（正序）；``next_before`` 是本页最早一条的 id，没有更早的时为 None。"""

    items: tuple[Message, ...]
    next_before: str | None


def message_json(m: Message) -> dict[str, Any]:
    """对外的消息 JSON：契约的形状，另加 ``claims``（契约变更请求 1）。"""
    return {
        "id": m.id, "role": m.role, "text": m.text, "at": m.at.isoformat(),
        "attachments": [
            {"id": a.id, "name": a.name, "content_type": a.content_type, "size": a.size}
            for a in m.attachments],
        "commission_ids": list(m.commission_ids),
        "cards": [_card_json(c) for c in m.cards],
        "claims": [_claim_json(c) for c in m.claims],
    }


def message_body(m: Message) -> dict[str, Any]:
    """存库用的文档正文：对外 JSON 加上标签、序号与内部字段，可无损还原。"""
    body = message_json(m)
    body.update({
        "label": {
            "kind": m.label.compartment.kind, "realm_id": m.label.compartment.realm_id,
            "trust": m.label.trust, "sensitivity": m.label.sensitivity},
        "n": m.n, "asks_owner": m.asks_owner, "proactive": m.proactive,
        "reply_to": m.reply_to,
    })
    return body


def message_from_body(body: Mapping[str, Any]) -> Message:
    """``message_body`` 的逆。"""
    lab = body["label"]
    return Message(
        id=body["id"], role=body["role"], text=body["text"],
        at=datetime.fromisoformat(body["at"]),
        attachments=tuple(Attachment(**a) for a in body["attachments"]),
        commission_ids=tuple(body["commission_ids"]),
        cards=tuple(_card_from_json(c) for c in body["cards"]),
        label=Label(Compartment(lab["kind"], lab["realm_id"]), lab["trust"],
                    lab["sensitivity"]),
        n=body["n"],
        claims=tuple(Claim(**c) for c in body["claims"]),
        asks_owner=body["asks_owner"], proactive=body["proactive"],
        reply_to=body["reply_to"])
