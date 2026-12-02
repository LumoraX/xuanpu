"""连接领域规则与模型的测试。"""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest

from server.contexts.connections.domain.models import (
    Capability,
    Connection,
    NeedsAuthorization,
    OAuthAttempt,
    Primaries,
    SearchSettings,
)
from server.contexts.connections.domain.rules import (
    CATALOG,
    DEFAULT_KINDS,
    attempt_secret_name,
    capabilities_for,
    merge_grant,
    new_connection_id,
    primaries_after_connect,
    primaries_after_disconnect,
    secret_name,
    source_id,
    with_capability,
)
from server.kernel.errors import InvalidRequestError
from server.kernel.secrets import validate_secret_name

T0 = datetime(2026, 11, 30, 8, 0, tzinfo=UTC)


def _conn(cid: str, provider: str = "google", *, at: datetime = T0,
          enabled: frozenset[str] | None = None) -> Connection:
    """造一个连接；默认打开该家的默认能力。"""
    p: str = provider
    default = DEFAULT_KINDS[p] if p in DEFAULT_KINDS else frozenset()  # type: ignore[index]
    on = default if enabled is None else enabled
    return Connection(
        id=cid, provider=p, account="a@x.com", owner_external_ids=("a@x.com",),  # type: ignore[arg-type]
        status="active", capabilities=capabilities_for(p, default, on),  # type: ignore[arg-type]
        granted_scopes=("s1",), secret_refs=("conn-x-access",), connected_at=at,
        last_ok_at=None)


def test_secret_names_valid() -> None:
    """密钥名都合保管库规则，且去掉 con_ 前缀、转小写。"""
    cid = new_connection_id()
    assert cid.startswith("con_")
    for kind in ("access", "refresh", "apikey"):
        validate_secret_name(secret_name(cid, kind))
    assert secret_name("con_01HXABC", "access") == "conn-01hxabc-access"
    validate_secret_name(attempt_secret_name("a" * 64))
    assert attempt_secret_name("a" * 64) == "conn-att-" + "a" * 40
    assert source_id("google", "calendar") == "google.calendar"


def test_catalog_shape() -> None:
    """目录：飞书多消息与自发消息，自发消息不读。"""
    feishu = {k: (r, w) for k, r, w in CATALOG["feishu"]}
    assert feishu["self_message"] == (False, "self_only")
    assert feishu["message"] == (True, "none")
    assert [k for k, _, _ in CATALOG["search-key"]] == ["search"]


def test_primaries_after_connect_first_sets_second_asks() -> None:
    """第一家自动设上，第二家有同类就问主人。"""
    g = _conn("con_g")
    p, auto, ask = primaries_after_connect(Primaries(), g)
    assert p == Primaries("con_g", "con_g", "con_g")
    assert auto == ("calendar", "todo", "contact") and ask == ()
    f = _conn("con_f", "feishu")
    p2, auto2, ask2 = primaries_after_connect(p, f)
    assert p2 == p and auto2 == () and ask2 == ("calendar", "todo", "contact")
    # 同一家再连：不问
    assert primaries_after_connect(p, g)[2] == ()
    # 没打开的类不参与
    only_cal = _conn("con_h", enabled=frozenset({"calendar"}))
    p3, auto3, _ = primaries_after_connect(Primaries(todo="con_g"), only_cal)
    assert auto3 == ("calendar",) and p3.todo == "con_g"


def test_primaries_after_disconnect_falls_back_or_none() -> None:
    """断开正本：换成余下里连得最早且打开了该类的，没有就空。"""
    f = _conn("con_f", "feishu", at=T0 + timedelta(hours=1))
    h = _conn("con_h", enabled=frozenset({"calendar"}), at=T0 + timedelta(hours=2))
    p = Primaries("con_g", "con_g", None)
    new, changed = primaries_after_disconnect(p, "con_g", [h, f])
    assert changed == ("calendar", "todo")
    assert new == Primaries("con_f", "con_f", None)  # 飞书连得更早
    solo, changed2 = primaries_after_disconnect(p, "con_g", [])
    assert solo == Primaries(None, None, None) and changed2 == ("calendar", "todo")
    same, none = primaries_after_disconnect(p, "con_other", [f])
    assert same == p and none == ()


def test_with_capability_ungranted_raises_needs_authorization() -> None:
    """打开没授权的能力抛 needs_authorization；不在目录里抛 invalid_request；关闭总是行。"""
    g = _conn("con_g")
    with pytest.raises(NeedsAuthorization) as ei:
        with_capability(g, "mail", True)
    assert ei.value.code == "needs_authorization"
    assert isinstance(ei.value, InvalidRequestError)
    with pytest.raises(InvalidRequestError) as ei2:
        with_capability(g, "message", True)
    assert ei2.value.code == "invalid_request"
    off = with_capability(g, "calendar", False)
    assert [c.enabled for c in off.capabilities if c.kind == "calendar"] == [False]
    on = with_capability(off, "calendar", True)
    assert on == g


def test_merge_grant_incremental() -> None:
    """增量授权：打开这几类、范围并集、状态回 active、其余不动。"""
    g = _conn("con_g")
    g = replace(g, status="needs_reauth")
    m = merge_grant(g, kinds=frozenset({"mail"}), scopes=("s1", "s2"))
    mail = next(c for c in m.capabilities if c.kind == "mail")
    assert mail.granted and mail.enabled
    assert m.granted_scopes == ("s1", "s2") and m.status == "active"
    assert [c for c in m.capabilities if c.kind != "mail"] == [
        c for c in g.capabilities if c.kind != "mail"]
    with pytest.raises(InvalidRequestError):
        merge_grant(g, kinds=frozenset({"search"}), scopes=())


def test_body_roundtrip() -> None:
    """每个类型 from_body(to_body(x)) == x。"""
    cap = Capability("calendar", True, "self_only", True, True)
    assert Capability.from_body(cap.to_body()) == cap
    c = _conn("con_g")
    full = Connection(**{**c.__dict__, "last_ok_at": T0, "access_expires_at": T0 + timedelta(hours=1),
                         "refresh_lease_until": T0 + timedelta(seconds=30)})
    for x in (c, full):
        assert Connection.from_body(x.to_body(), id=x.id) == x
    p = Primaries("a", None, "c")
    assert Primaries.from_body(p.to_body()) == p
    s = SearchSettings(False, "search-key")
    assert SearchSettings.from_body(s.to_body()) == s
    a = OAuthAttempt("h" * 8, "feishu", ("calendar", "mail"), "bh", T0, T0 + timedelta(minutes=10))
    assert OAuthAttempt.from_body(a.to_body(), id=a.id) == a
    a2 = OAuthAttempt("h2", "google", (), None, T0, T0)
    assert OAuthAttempt.from_body(a2.to_body(), id=a2.id) == a2
    with pytest.raises(ValueError):
        Connection(**{**c.__dict__, "connected_at": datetime(2026, 1, 1)}).to_body()  # noqa: DTZ001
