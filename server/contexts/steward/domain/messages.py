"""对话消息与卡片：对外 JSON 形状对应 ``conversation-message.schema.json``。"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import TYPE_CHECKING, Any, Literal

from server.contexts.steward.domain.claims import Claim
from server.kernel.scope import Compartment, Label

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping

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
    # 第二版的四个可选字段（契约稿第 6.3 节）：为空不出键，第一版的卡片 JSON 逐字不变
    wait_until: datetime | None = None
    on_silence: str | None = None
    basis: str | None = None
    draft_ref: str | None = None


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


@dataclass(frozen=True)
class DraftCard:
    """管家拟好、等主人过目的对外发送稿（N1 产）；``to`` 只写称呼，不含地址。"""

    draft_id: str
    channel: Literal["mail", "message", "invite", "invite_reply"]
    to: tuple[str, ...]
    subject: str | None
    preview: str
    sign_as: Literal["owner", "butler", "butler_unconfirmed"]
    decision_id: str | None = None


@dataclass(frozen=True)
class GrantCard:
    """一条长期授权的复述与状态（N2 产）。"""

    grant_id: str
    state: Literal["proposed", "active", "revoked", "expired"]
    summary: str
    counterparty: tuple[str, ...]
    actions: tuple[str, ...]
    conditions: tuple[str, ...]
    until: datetime
    reading: Literal["preference", "grant"]


@dataclass(frozen=True)
class InquiryCard:
    """一次查证（N4 产）：查到的一律待核实，出处是（标题，链接）。"""

    inquiry_id: str
    question: str
    state: Literal["open", "resolved", "shelved", "failed"]
    findings: tuple[str, ...]
    sources: tuple[tuple[str, str], ...]
    agreeing_sources: int = 0


@dataclass(frozen=True)
class ConsultCard:
    """管家请几位匠人会诊（本线的 consult_artisans 产）。"""

    consult_id: str
    question: str
    artisan_ids: tuple[str, ...]
    state: Literal["running", "concluded", "failed"]
    conclusion: str | None = None
    disagreements: tuple[str, ...] = ()


@dataclass(frozen=True)
class CrossCompartmentCard:
    """要把别的隔间的内容带过去，等主人当次确认（第三版 W4-0 / O3 产）。"""

    decision_id: str
    summary: str
    from_compartments: tuple[str, ...]
    to_compartment: str
    state: Literal["waiting", "approved", "rejected"]


@dataclass(frozen=True)
class OrgItemCard:
    """组织那边来的一件事——邀请、交办或审批（第三版 O2 / O3 产）。"""

    item_kind: Literal["invite", "assignment", "approval"]
    ref_id: str
    org_name: str
    seat_name: str | None
    summary: str
    due_at: datetime | None
    state: str


@dataclass(frozen=True)
class MarketRiskCard:
    """装官方市场之外的插件前的风险提醒，等主人确认（第三版 M1 产）。"""

    install_token: str
    plugin_id: str
    display_name: str
    version: str
    warnings: tuple[str, ...]
    network_hosts: tuple[str, ...]
    state: Literal["pending", "installed", "cancelled"]


@dataclass(frozen=True)
class SkillProposalCard:
    """管家提议一项新本事（技能或匠人），门禁全过才会有，主人同意才生效（第三版 E1 / E2 产）。"""

    proposal_id: str
    plugin_id: str
    capability_kind: Literal["skill", "artisan"]
    title: str
    why_repeated: str
    tests_passed: int
    eval_closure: float
    previous_version: str | None
    state: Literal["pending_owner", "approved", "rejected", "rolled_back"]


Card = (ResultCard | DecisionCard | ConcernCard | UndoCard | SoulProposalCard
        | ProfileProposalCard | DraftCard | GrantCard | InquiryCard | ConsultCard
        | CrossCompartmentCard | OrgItemCard | MarketRiskCard | SkillProposalCard)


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


def _decision_json(card: DecisionCard) -> dict[str, Any]:
    """等我卡的 JSON：第二版的四个可选字段为空就不出键。"""
    data: dict[str, Any] = {"kind": "decision", "decision_id": card.decision_id,
                            "summary": card.summary}
    if card.wait_until is not None:
        data["wait_until"] = card.wait_until.isoformat()
    for key in ("on_silence", "basis", "draft_ref"):
        value = getattr(card, key)
        if value is not None:
            data[key] = value
    return data


def _v2_card_json(card: DraftCard | GrantCard | InquiryCard | ConsultCard) -> dict[str, Any]:
    """第二版四种新卡的 JSON：总是输出全部键（空为 null、0 或 []，schema 全部 required）。"""
    match card:
        case DraftCard():
            return {"kind": "draft", "draft_id": card.draft_id, "channel": card.channel,
                    "to": list(card.to), "subject": card.subject, "preview": card.preview,
                    "sign_as": card.sign_as, "decision_id": card.decision_id}
        case GrantCard():
            return {"kind": "grant", "grant_id": card.grant_id, "state": card.state,
                    "summary": card.summary, "counterparty": list(card.counterparty),
                    "actions": list(card.actions), "conditions": list(card.conditions),
                    "until": card.until.isoformat(), "reading": card.reading}
        case InquiryCard():
            return {"kind": "inquiry", "inquiry_id": card.inquiry_id,
                    "question": card.question, "state": card.state,
                    "findings": list(card.findings),
                    "sources": [list(pair) for pair in card.sources],
                    "agreeing_sources": card.agreeing_sources}
        case ConsultCard():
            return {"kind": "consult", "consult_id": card.consult_id,
                    "question": card.question, "artisan_ids": list(card.artisan_ids),
                    "state": card.state, "conclusion": card.conclusion,
                    "disagreements": list(card.disagreements)}


def _v3_card_json(
    card: CrossCompartmentCard | OrgItemCard | MarketRiskCard | SkillProposalCard,
) -> dict[str, Any]:
    """第三版四种新卡的 JSON：总是输出全部键（schema 全部 required）。"""
    match card:
        case CrossCompartmentCard():
            return {"kind": "cross_compartment", "decision_id": card.decision_id,
                    "summary": card.summary, "from_compartments": list(card.from_compartments),
                    "to_compartment": card.to_compartment, "state": card.state}
        case OrgItemCard():
            return {"kind": "org_item", "item_kind": card.item_kind, "ref_id": card.ref_id,
                    "org_name": card.org_name, "seat_name": card.seat_name,
                    "summary": card.summary,
                    "due_at": None if card.due_at is None else card.due_at.isoformat(),
                    "state": card.state}
        case MarketRiskCard():
            return {"kind": "market_risk", "install_token": card.install_token,
                    "plugin_id": card.plugin_id, "display_name": card.display_name,
                    "version": card.version, "warnings": list(card.warnings),
                    "network_hosts": list(card.network_hosts), "state": card.state}
        case SkillProposalCard():
            return {"kind": "skill_proposal", "proposal_id": card.proposal_id,
                    "plugin_id": card.plugin_id, "capability_kind": card.capability_kind,
                    "title": card.title, "why_repeated": card.why_repeated,
                    "tests_passed": card.tests_passed, "eval_closure": card.eval_closure,
                    "previous_version": card.previous_version, "state": card.state}


def _card_json(card: Card) -> dict[str, Any]:
    """卡片的对外 JSON（按 kind 分派）。"""
    match card:
        case ResultCard():
            return {"kind": "result", "title": card.title,
                    "artifact_ids": list(card.artifact_ids)}
        case DecisionCard():
            return _decision_json(card)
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
        case DraftCard() | GrantCard() | InquiryCard() | ConsultCard():
            return _v2_card_json(card)
        case CrossCompartmentCard() | OrgItemCard() | MarketRiskCard() | SkillProposalCard():
            return _v3_card_json(card)


def _optional_time(value: str | None) -> datetime | None:
    """可选的 ISO 时刻还原；缺键（None）就是 None。"""
    return None if value is None else datetime.fromisoformat(value)


def _decision_from_json(data: Mapping[str, Any]) -> DecisionCard:
    """等我卡的还原：第二版的四个键缺了就是 None。"""
    return DecisionCard(
        data["decision_id"], data["summary"],
        wait_until=_optional_time(data.get("wait_until")),
        on_silence=data.get("on_silence"), basis=data.get("basis"),
        draft_ref=data.get("draft_ref"))


def _draft_from_json(data: Mapping[str, Any]) -> DraftCard:
    """拟稿卡的还原。"""
    return DraftCard(data["draft_id"], data["channel"], tuple(data["to"]), data["subject"],
                     data["preview"], data["sign_as"], decision_id=data["decision_id"])


def _grant_from_json(data: Mapping[str, Any]) -> GrantCard:
    """授权卡的还原。"""
    return GrantCard(data["grant_id"], data["state"], data["summary"],
                     tuple(data["counterparty"]), tuple(data["actions"]),
                     tuple(data["conditions"]), datetime.fromisoformat(data["until"]),
                     data["reading"])


def _inquiry_from_json(data: Mapping[str, Any]) -> InquiryCard:
    """查证卡的还原。"""
    return InquiryCard(data["inquiry_id"], data["question"], data["state"],
                       tuple(data["findings"]),
                       tuple((title, url) for title, url in data["sources"]),
                       agreeing_sources=data["agreeing_sources"])


def _consult_from_json(data: Mapping[str, Any]) -> ConsultCard:
    """会诊卡的还原。"""
    return ConsultCard(data["consult_id"], data["question"], tuple(data["artisan_ids"]),
                       data["state"], conclusion=data["conclusion"],
                       disagreements=tuple(data["disagreements"]))


def _cross_compartment_from_json(data: Mapping[str, Any]) -> CrossCompartmentCard:
    """跨隔间确认卡的还原。"""
    return CrossCompartmentCard(
        data["decision_id"], data["summary"], tuple(data["from_compartments"]),
        data["to_compartment"], data["state"])


def _org_item_from_json(data: Mapping[str, Any]) -> OrgItemCard:
    """组织事项卡的还原。"""
    return OrgItemCard(
        data["item_kind"], data["ref_id"], data["org_name"], data["seat_name"],
        data["summary"], _optional_time(data["due_at"]), data["state"])


def _market_risk_from_json(data: Mapping[str, Any]) -> MarketRiskCard:
    """市场外插件风险卡的还原。"""
    return MarketRiskCard(
        data["install_token"], data["plugin_id"], data["display_name"], data["version"],
        tuple(data["warnings"]), tuple(data["network_hosts"]), data["state"])


def _skill_proposal_from_json(data: Mapping[str, Any]) -> SkillProposalCard:
    """新本事提议卡的还原。"""
    return SkillProposalCard(
        data["proposal_id"], data["plugin_id"], data["capability_kind"], data["title"],
        data["why_repeated"], data["tests_passed"], data["eval_closure"],
        data["previous_version"], data["state"])


_CARD_PARSERS: Mapping[str, Callable[[Mapping[str, Any]], Card]] = {
    "result": lambda d: ResultCard(d["title"], tuple(d["artifact_ids"])),
    "decision": _decision_from_json,
    "concern": lambda d: ConcernCard(d["summary"], tuple(d["options"])),
    "undo": lambda d: UndoCard(d["undo_id"], d["summary"],
                               datetime.fromisoformat(d["expires_at"])),
    "soul_proposal": lambda d: SoulProposalCard(d["summary"], d["text"]),
    "profile_proposal": lambda d: ProfileProposalCard(d["summary"], d["name"],
                                                      d["outward_mode"]),
    "draft": _draft_from_json,
    "grant": _grant_from_json,
    "inquiry": _inquiry_from_json,
    "consult": _consult_from_json,
    "cross_compartment": _cross_compartment_from_json,
    "org_item": _org_item_from_json,
    "market_risk": _market_risk_from_json,
    "skill_proposal": _skill_proposal_from_json,
}


def _card_from_json(data: Mapping[str, Any]) -> Card:
    """按 kind 还原卡片；未知 kind 抛 ``ValueError``。"""
    kind = data["kind"]
    parser = _CARD_PARSERS.get(kind)
    if parser is None:
        raise ValueError(f"未知的卡片类型：{kind!r}")
    return parser(data)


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
