"""桌面接力兑换时顺带签发 ``/v2`` 会话的小助手。"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

from server.api.desktop_login import v2_session_for
from server.composition import Composer
from server.kernel.errors import AuthenticationError
from server.kernel.owner.accounts import OwnerAccounts, SignedIn
from server.kernel.owner.legacy import LegacySessions
from server.kernel.scope import OwnerId
from tests.server.owner.test_http import make_config


class _Legacy:
    """只认一个令牌的旧会话。"""

    async def owner_for(self, token: str) -> OwnerId | None:
        """令牌是 ``good`` 才有主人。"""
        return OwnerId("own_a") if token == "good" else None


class _Accounts:
    """记下 ``start_session`` 的调用。"""

    def __init__(self) -> None:
        """没有调用。"""
        self.calls: list[tuple[str, str]] = []

    async def start_session(self, owner_id: OwnerId, *, client: str) -> SignedIn:
        """记下并回一个固定结果。"""
        self.calls.append((owner_id, client))
        return SignedIn(owner_id, "tok", 100, False)


def _request(composer: Any) -> Any:
    """只带 ``app.state.v2_composer`` 的假请求。"""
    return SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(v2_composer=composer)))


def _composer(*, accept_legacy: bool) -> Composer:
    """第一版开着、``v1.owner.accept_legacy_session`` 按参数设的组合根。"""
    config = make_config(accept_legacy_session=accept_legacy)
    return Composer(config.v1, server=config)


async def test_redeem_also_issues_v2_session() -> None:
    """对得上主人：开 desktop 会话；对不上、没令牌、没接线：None。"""
    composer = _composer(accept_legacy=True)
    accounts = _Accounts()
    composer.provide(LegacySessions, _Legacy())
    composer.provide(OwnerAccounts, accounts)
    signed = await v2_session_for(_request(composer), "good")
    assert signed is not None and signed.token == "tok"
    assert accounts.calls == [("own_a", "desktop")]
    assert await v2_session_for(_request(composer), "bad") is None
    assert await v2_session_for(_request(composer), None) is None
    assert await v2_session_for(_request(_composer(accept_legacy=True)), "good") is None
    assert await v2_session_for(SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace())),
                                "good") is None


class _InactiveAccounts(_Accounts):
    """主人在兑换途中变成非 active：开会话时拒绝。"""

    async def start_session(self, owner_id: OwnerId, *, client: str) -> SignedIn:
        """账号不可用。"""
        raise AuthenticationError("账号不可用")


async def test_redeem_with_inactive_owner_keeps_legacy_only() -> None:
    """主人不是 active：v2_session_for 回 None（旧 cookie 照给），不抛。"""
    composer = _composer(accept_legacy=True)
    composer.provide(LegacySessions, _Legacy())
    composer.provide(OwnerAccounts, _InactiveAccounts())
    assert await v2_session_for(_request(composer), "good") is None


async def test_redeem_without_accept_legacy_session_issues_nothing() -> None:
    """``accept_legacy_session`` 关着：即使端口都接了、令牌对得上，也不开 ``/v2`` 会话。"""
    composer = _composer(accept_legacy=False)
    accounts = _Accounts()
    composer.provide(LegacySessions, _Legacy())
    composer.provide(OwnerAccounts, accounts)
    assert await v2_session_for(_request(composer), "good") is None
    assert accounts.calls == []
