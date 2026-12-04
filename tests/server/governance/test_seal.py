"""「主人说的」的戳：盖戳、验戳与闸门的降级（W3-0 契约稿第 3.1 节；开工前评审 R3）。"""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime, timedelta, timezone

import pytest

from server.kernel.gate.ports import (
    Counterparty,
    EffectClass,
    GateFacts,
    GateRequest,
    Origin,
    OwnerSaidSeal,
)
from server.kernel.gate.seal import SealKey, screen_owner_said, seal_digest
from server.kernel.scope import OWNER_LABEL, Actor
from tests.fakes.scope import scope_for

KEY = SealKey()
DEADLINE = datetime(2026, 12, 4, 1, 0, tzinfo=UTC)
FACTS = GateFacts(counterparty=(Counterparty("c:zhang", "老张"),),
                  content=("老张，我晚十分钟到",), channel="message", deadline=DEADLINE)
REQ = GateRequest(scope=scope_for("own_a", Actor("butler", "butler")),
                  effect=EffectClass.OUTWARD, action="outbound.send", target="c:zhang",
                  input_labels=(OWNER_LABEL,), origin=Origin.OWNER_SAID, summary="给老张发消息",
                  change="create", facts=FACTS, evidence_ref="msg_1", deferral_ref="dfr_1")


def sealed(request: GateRequest, key: SealKey = KEY) -> GateRequest:
    """给请求盖上戳。"""
    return replace(request, owner_seal=key.seal(request))


def test_seal_verify_roundtrip() -> None:
    """同一把钥匙盖的戳验得过；戳是 32 字节。"""
    stamped = sealed(REQ)
    assert stamped.owner_seal is not None and len(stamped.owner_seal.mac) == 32
    assert KEY.verify(stamped) is True
    assert KEY.verify(REQ) is False


def test_other_key_fails() -> None:
    """别的钥匙盖的戳验不过。"""
    assert KEY.verify(sealed(REQ, SealKey())) is False


def test_seal_bound_to_request() -> None:
    """戳挪到只改了一处的请求上就验不过。"""
    mac = KEY.seal(REQ)
    variants = [
        replace(REQ, facts=replace(FACTS, content=("老张，我不去了",))),
        replace(REQ, target="c:li"),
        replace(REQ, scope=scope_for("own_b", Actor("butler", "butler"))),
        replace(REQ, deferral_ref="dfr_2"),
        replace(REQ, facts=replace(FACTS, deadline=DEADLINE + timedelta(microseconds=1))),
        replace(REQ, on_silence="do"),
        replace(REQ, idempotency_key="k1"),
        replace(REQ, facts=replace(FACTS, counterparty=(Counterparty("c:li", "老张"),))),
    ]
    for variant in variants:
        assert KEY.verify(replace(variant, owner_seal=mac)) is False


def test_forged_seal_fails() -> None:
    """随手造的戳验不过。"""
    assert KEY.verify(replace(REQ, owner_seal=OwnerSaidSeal(b"\0" * 32))) is False


def test_screen_demotes_unsealed() -> None:
    """管家没戳：降级成管家拟的，记下声称的来源。"""
    out, vouched = screen_owner_said(REQ, KEY)
    assert vouched is False
    assert out.origin == Origin.BUTLER_DRAFTED
    assert out.claimed_origin == Origin.OWNER_SAID
    assert out.owner_seal is None


def test_screen_demotes_artisan_even_sealed() -> None:
    """匠人执行者即使带着同一把钥匙盖的戳也降级。"""
    artisan = replace(REQ, scope=scope_for("own_a", Actor("artisan", "art_1")))
    out, vouched = screen_owner_said(sealed(artisan), KEY)
    assert vouched is False
    assert (out.origin, out.claimed_origin, out.owner_seal) == (
        Origin.BUTLER_DRAFTED, Origin.OWNER_SAID, None)


def test_screen_keeps_sealed_butler() -> None:
    """管家带着验得过的戳：原样交回、算核过。"""
    stamped = sealed(REQ)
    out, vouched = screen_owner_said(stamped, KEY)
    assert vouched is True
    assert out is stamped


def test_screen_owner_untouched() -> None:
    """主人本人没戳也原样交回，但不算核过（R10 走主人分支）。"""
    owner = replace(REQ, scope=scope_for("own_a"))
    out, vouched = screen_owner_said(owner, KEY)
    assert (out, vouched) == (owner, False)


def test_screen_other_origin_untouched() -> None:
    """不声称主人说的，原样交回。"""
    drafted = replace(REQ, origin=Origin.BUTLER_DRAFTED)
    assert screen_owner_said(drafted, KEY) == (drafted, False)


def test_screen_key_none_demotes() -> None:
    """闸门没有钥匙时一律降级。"""
    out, vouched = screen_owner_said(sealed(REQ), None)
    assert vouched is False
    assert out.origin == Origin.BUTLER_DRAFTED


def test_screen_keeps_existing_claimed_origin() -> None:
    """已有的 ``claimed_origin`` 不动。"""
    request = replace(REQ, claimed_origin=Origin.EXTERNAL_DERIVED)
    out, _ = screen_owner_said(request, KEY)
    assert out.claimed_origin == Origin.EXTERNAL_DERIVED


def test_digest_stable() -> None:
    """同一请求摘要相同；同一时刻换个时区表示摘要不变；戳不进摘要。"""
    assert seal_digest(REQ) == seal_digest(REQ)
    east8 = DEADLINE.astimezone(timezone(timedelta(hours=8)))
    assert seal_digest(replace(REQ, facts=replace(FACTS, deadline=east8))) == seal_digest(REQ)
    assert seal_digest(sealed(REQ)) == seal_digest(REQ)


def test_digest_covers_nested() -> None:
    """摘要含作用域、facts 的嵌套字段与时间窗。"""
    text = seal_digest(replace(REQ, facts=replace(FACTS, window=(DEADLINE, DEADLINE)))).decode()
    assert '"owner_id":"own_a"' in text and '"said_as":"老张"' in text
    assert '"2026-12-04T01:00:00.000000+00:00"' in text
    assert '"deferral_ref":"dfr_1"' in text and "owner_seal" not in text


def test_digest_naive_time_raises() -> None:
    """不带时区的时间抛 ``ValueError``。"""
    naive = replace(REQ, facts=replace(FACTS, deadline=datetime(2026, 12, 4, 1, 0)))  # noqa: DTZ001
    with pytest.raises(ValueError):
        seal_digest(naive)
    with pytest.raises(ValueError):
        KEY.seal(naive)


def test_key_not_in_repr() -> None:
    """钥匙不出现在表示里。"""
    assert repr(KEY) == "SealKey(<hidden>)"


def test_screen_unencodable_demotes() -> None:
    """编码不出摘要的请求按验不过降级，不往外抛；``seal`` 对同样的输入照常抛。"""
    naive = replace(REQ, facts=replace(FACTS, deadline=datetime(2026, 12, 4, 1, 0)),  # noqa: DTZ001
                    owner_seal=OwnerSaidSeal(b"\0" * 32))
    surrogate = replace(REQ, summary="给老张\ud800发消息", owner_seal=OwnerSaidSeal(b"\0" * 32))
    for request in (naive, surrogate):
        out, vouched = screen_owner_said(request, KEY)
        assert vouched is False
        assert (out.origin, out.claimed_origin, out.owner_seal) == (
            Origin.BUTLER_DRAFTED, Origin.OWNER_SAID, None)
        with pytest.raises(ValueError):
            KEY.seal(request)
