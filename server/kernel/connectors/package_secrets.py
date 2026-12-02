"""按业务包清单里的密钥名取值的唯一入口：平台自管的保留名一律拒绝。

连接器清单（stdio 的 ``env``、http / remote 的 ``auth``）只写密钥名，取值时才到保管库里读。
保留名（如内置 IM 外推的卡片回调签名密钥 ``im-outreach-hmac``）只归平台：业务包要是能引用它，
就能把签名密钥送给第三方服务，伪造卡片回调。所以 ``server/kernel/connectors`` 里按清单取密钥
都经这里，先拒保留名、再读保管库。内置 IM 外推自己读自己的密钥，不经这里。
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from server.kernel.plugins.builtin_registry import refuse_reserved_secret

if TYPE_CHECKING:
    from server.kernel.secrets import SecretVault

__all__ = ["package_secret"]


async def package_secret(vault: SecretVault, tenant_id: str, name: str) -> str:
    """取业务包清单引用的一条密钥。

    Raises:
        PermissionDeniedError: ``name`` 是平台自管的保留名（保管库一次都不读）。
        SecretMissingError: 密钥尚未配置。
    """
    refuse_reserved_secret(name)
    return await vault.get(tenant_id, name)
