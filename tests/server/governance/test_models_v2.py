"""判定文档与留痕行的第二版加法（W3-0 契约稿第 3.3、3.5 节；W3-0b 计划 Task 3）。"""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime, timedelta, timezone

import pytest

from server.contexts.governance.domain.models import Decision, RecordItem
from server.kernel.gate.ports import Origin
from server.kernel.scope import Actor

T0 = datetime(2026, 12, 3, 9, 0, tzinfo=UTC)

# 合并前 ``Decision.to_body()`` 的 21 个键，取值照第一版写法
OLD_BODY: dict[str, object] = {
    "effect": "outward", "action": "outbound.send", "target": "c1",
    "origin": "butler_drafted", "tainted": False, "summary": "给老张发消息",
    "verdict": "confirm", "rule": "R3", "reason": "对外发声要主人定",
    "outcome": None, "receipt_ref": None, "waiting": "confirm",
    "resolution": None, "basis": None, "grant_id": None, "wait_until": None,
    "on_silence": None, "created_at": "2026-12-03T09:00:00.000000+00:00",
    "resolved_at": None, "idempotency_key": None, "commission_id": None,
}


def _decision(**changes: object) -> Decision:
    """一份要主人定的判定，``changes`` 覆盖字段。"""
    base = Decision(
        id="dec_1", effect="outward", action="outbound.send", target="c1",
        origin=Origin.BUTLER_DRAFTED, tainted=False, summary="给老张发消息",
        verdict="confirm", rule="R12", reason="要主人定", created_at=T0,
    )
    return replace(base, **changes)  # type: ignore[arg-type]


def test_old_body_has_21_keys() -> None:
    """对照用的旧 body 确实是合并前的 21 个键。"""
    assert len(OLD_BODY) == 21


def test_old_body_reads_none() -> None:
    """合并前写的判定文档照样读得回来，八个新字段读成空。"""
    d = Decision.from_body("dec_old", dict(OLD_BODY))
    assert d.verdict == "confirm"
    assert d.evidence_ref is None
    assert d.draft_ref is None
    assert d.answers is None
    assert d.deferral_ref is None
    assert d.claimed_origin is None
    assert d.counterparty_ids == ()
    assert d.deadline is None
    assert d.settle_reason is None


def test_old_keys_unchanged() -> None:
    """``to_body`` 的旧 21 个键与取值不变，只多出新键。"""
    d = Decision.from_body("dec_old", dict(OLD_BODY))
    body = d.to_body()
    assert {k: body[k] for k in OLD_BODY} == OLD_BODY


def test_roundtrip_new_fields() -> None:
    """全字段判定往返相等；带 +08:00 的期限换成 UTC 后相等。"""
    deadline = datetime(2026, 12, 5, 18, 0, tzinfo=timezone(timedelta(hours=8)))
    d = _decision(
        evidence_ref="msg_1", draft_ref="drf_1", answers="ext:cal:e1",
        deferral_ref="dfr_1", claimed_origin="owner_said",
        counterparty_ids=("c1", "c2"), deadline=deadline,
        settle_reason="到点没回，按说好的办", resolution="silence_act",
        basis="silence_rule", wait_until=T0 + timedelta(hours=8), on_silence="do",
        resolved_at=T0 + timedelta(hours=9),
    )
    back = Decision.from_body(d.id, d.to_body())
    assert back == d
    assert back.deadline == deadline.astimezone(UTC)
    assert d.to_body()["counterparty_ids"] == ["c1", "c2"]


def test_new_resolutions_stop_waiting() -> None:
    """三个新结论都算拍过板：不再等、已了结。"""
    for resolution in ("silence_act", "silence_skip", "withdrawn"):
        d = _decision(waiting="confirm", resolution=resolution)
        assert not d.is_waiting
        assert d.is_settled


@pytest.mark.parametrize(("resolution", "allowed"), [
    ("approved", True), ("silence_act", True),
    ("silence_skip", False), ("withdrawn", False), ("rejected", False), (None, False),
])
def test_allows_effect(resolution: str | None, allowed: bool) -> None:
    """要确认的判定只在主人批准或久不回按说好的办时放行。"""
    assert _decision(resolution=resolution).allows_effect is allowed


def test_record_kinds() -> None:
    """留痕行认 ``settled``、``withdrawn``，``basis`` 往返；旧 body 没有 ``basis`` 读成空。"""
    for kind in ("settled", "withdrawn"):
        item = RecordItem(
            id="rec_1", at=T0, actor=Actor("butler", "butler"), kind=kind,
            action="outbound.send", summary="你没回，我按说好的办了",
            decision_id="dec_1", basis="silence_rule",
        )
        assert RecordItem.from_body(item.id, item.to_body()) == item
    old = RecordItem(
        id="rec_2", at=T0, actor=Actor("owner", "o1"), kind="decided",
        action="outbound.send", summary="判了",
    ).to_body()
    del old["basis"]
    assert RecordItem.from_body("rec_2", old).basis is None
