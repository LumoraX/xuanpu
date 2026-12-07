"""第二版判定文档与事件载荷的拼装（W3-0 契约稿第 3.3、10.1 节）：纯函数，不做 IO。

``GovernedGate`` 在 ``table="v2"`` 时用这里的函数把「验戳之后的请求」与判定表的结论拼成判定文档、
``GateDecided``、``DecisionRequested``、``GrantUsed`` 的载荷。请求里的 ``owner_seal`` 一律不进
任何一处（戳只在进程里用来验，不落库、不进事件与留痕）。
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from server.contexts.governance.domain.models import Decision
from server.kernel.gate.policy import is_tainted
from server.kernel.gate.policy_v3 import format_compartment
from server.kernel.gate.seal import is_cross_compartment

if TYPE_CHECKING:
    from datetime import datetime

    from server.kernel.gate.policy import Verdict
    from server.kernel.gate.ports import GateRequest


def tainted_v2(request: GateRequest) -> bool:
    """第二版的「染了外来」：本次标签或被发送东西自带的标签（``facts.carried_labels``）有外部内容。

    与判定表第二版的 T 同一口径，判定文档与 ``GateDecided.tainted`` 因此与判定一致。
    """
    if is_tainted(request.input_labels):
        return True
    return request.facts is not None and is_tainted(request.facts.carried_labels)


def counterparty_ids(request: GateRequest) -> tuple[str, ...]:
    """请求事实里的对方联系人 id，按先后；没有事实为空。"""
    facts = request.facts
    return () if facts is None else tuple(c.contact_id for c in facts.counterparty)


def decision_from(request: GateRequest, verdict: Verdict, *, id: str,
                  now: datetime) -> Decision:
    """拼第二版判定文档；``confirm`` 时直接在等主人定（``waiting="confirm"``）。

    ``request`` 必须是 ``screen_owner_said`` 之后的请求：``origin`` 是验过之后的来源，
    ``claimed_origin`` 是降级前声称的来源。
    """
    facts = request.facts
    claimed = request.claimed_origin
    return Decision(
        id=id, effect=str(request.effect), action=request.action, target=request.target,
        origin=request.origin, tainted=tainted_v2(request), summary=request.summary,
        verdict=verdict.verdict, rule=verdict.rule, reason=verdict.reason,
        waiting="confirm" if verdict.verdict == "confirm" else "none",
        basis=verdict.basis, grant_id=verdict.grant_id, wait_until=verdict.wait_until,
        on_silence=request.on_silence, created_at=now,
        idempotency_key=request.idempotency_key, commission_id=None,
        evidence_ref=request.evidence_ref,
        draft_ref=None if facts is None else facts.draft_ref,
        answers=None if facts is None else facts.answers,
        deferral_ref=request.deferral_ref,
        claimed_origin=None if claimed is None else str(claimed.value),
        counterparty_ids=counterparty_ids(request),
        deadline=None if facts is None else facts.deadline,
    )


def _with_values(base: dict[str, Any], extra: dict[str, Any]) -> dict[str, Any]:
    """``base`` 原样，``extra`` 里只加有值的键（第二版的新键只在有值时写）。"""
    return base | {k: v for k, v in extra.items() if v is not None}


def decided_payload(decision: Decision, request: GateRequest) -> dict[str, Any]:
    """``GateDecided`` 载荷：第一版 10 个键，加契约稿第 10.1 节新键里有值的。"""
    base = {
        "decision_id": decision.id, "effect": decision.effect, "action": decision.action,
        "target": decision.target, "verdict": decision.verdict, "rule": decision.rule,
        "summary": decision.summary, "tainted": decision.tainted,
        "origin": str(decision.origin.value), "change": request.change,
    }
    return _with_values(base, {
        "basis": decision.basis, "grant_id": decision.grant_id,
        "wait_until": decision.wait_until, "on_silence": decision.on_silence,
        "claimed_origin": decision.claimed_origin, "draft_ref": decision.draft_ref,
        "answers": decision.answers, "deadline": decision.deadline,
    })


def requested_payload(decision: Decision) -> dict[str, Any]:
    """``DecisionRequested(kind="confirm")`` 载荷：有值才加 ``wait_until``、``draft_ref``。"""
    base = {"decision_id": decision.id, "kind": "confirm", "summary": decision.summary,
            "action": decision.action}
    return _with_values(base, {"wait_until": decision.wait_until,
                               "draft_ref": decision.draft_ref})


def grant_used_payload(decision: Decision) -> dict[str, Any]:
    """``GrantUsed`` 载荷：授权号、判定号、动作与对方联系人 id。"""
    assert decision.grant_id is not None  # 只在 R11 放行时调
    return {"grant_id": decision.grant_id, "decision_id": decision.id,
            "action": decision.action, "counterparty_ids": list(decision.counterparty_ids)}


def cross_compartment_payload(decision: Decision, request: GateRequest) -> dict[str, Any]:
    """``CrossCompartmentRequested`` 载荷（第三版 R14）：判定号、源隔间列表、目标隔间。"""
    _, sources = is_cross_compartment(request)
    dest = request.target_compartment or request.scope.compartment
    return {
        "decision_id": decision.id,
        "from_compartments": [format_compartment(c) for c in sources],
        "to_compartment": format_compartment(dest),
    }


__all__ = ["counterparty_ids", "cross_compartment_payload", "decided_payload", "decision_from",
           "grant_used_payload", "requested_payload", "tainted_v2"]
