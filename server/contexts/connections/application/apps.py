"""平台应用凭据：按配置段与保管库拼出某一家的 ``OAuthApp``，并取这家的 OAuth 对接。"""

from __future__ import annotations

from typing import TYPE_CHECKING

from plugins.connections._common.oauth import OAuthApp
from server.kernel.errors import PlatformError, SecretMissingError

if TYPE_CHECKING:
    from collections.abc import Mapping

    from plugins.connections._common.oauth import OAuthClient
    from server.contexts.connections.application import Provider
    from server.contexts.connections.domain.models import OAuthProvider
    from server.kernel.config_sections.connections import ConnectionsSection, OAuthAppSection
    from server.kernel.secrets import SecretVault


class ProviderNotConfigured(PlatformError):  # noqa: N818 —— 名字由计划定
    """这一家在平台上没配好（应用、回调地址或应用 secret 缺了），连不了。"""

    code = "provider_not_configured"
    status = 409


def callback_url(base: str, provider: OAuthProvider) -> str:
    """回调地址：``{base}/v2/connections/{provider}/callback``（去掉 base 末尾的斜杠）。"""
    return f"{base.rstrip('/')}/v2/connections/{provider}/callback"


def client_for(clients: Mapping[str, OAuthClient], provider: OAuthProvider) -> OAuthClient:
    """取这一家的 OAuth 对接；组合根没装就抛 ``ProviderNotConfigured``。"""
    client = clients.get(provider)
    if client is None:
        raise ProviderNotConfigured(f"{provider} 的授权对接没有装上")
    return client


class AppResolver:
    """按 ``v1.connections`` 配置段拼出各家的平台应用；secret 每次从保管库取，不缓存。"""

    def __init__(self, section: ConnectionsSection, vault: Provider[SecretVault]) -> None:
        """注入配置段与保管库（延迟取）。"""
        self._section = section
        self._vault = vault

    def _app_section(self, provider: OAuthProvider) -> OAuthAppSection | None:
        """配置段里这一家的应用。"""
        return self._section.google if provider == "google" else self._section.feishu

    async def app(self, provider: OAuthProvider) -> OAuthApp:
        """这一家的平台应用。

        没配这家、没配 ``redirect_base_url`` 或保管库缺 secret 抛 ``ProviderNotConfigured``。
        """
        conf = self._app_section(provider)
        base = self._section.redirect_base_url
        missing = [name for name, absent in ((f"v1.connections.{provider}", conf is None),
                                             ("v1.connections.redirect_base_url", base is None))
                   if absent]
        if conf is None or base is None:
            raise ProviderNotConfigured(f"{provider} 没配好：缺 {'、'.join(missing)}")
        tenant = self._section.app_secrets_tenant
        try:
            secret = await self._vault().get(tenant, conf.client_secret_ref)
        except SecretMissingError as exc:
            raise ProviderNotConfigured(
                f"{provider} 没配好：保管库 {tenant} 租户里缺应用 secret "
                f"{conf.client_secret_ref}") from exc
        return OAuthApp(client_id=conf.client_id, client_secret=secret,
                        redirect_uri=callback_url(base, provider))
