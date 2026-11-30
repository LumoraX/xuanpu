"""密钥保管库的内存假实现：满足 ``server.kernel.secrets.SecretVault``，供 L5、L10 共用。

校验规则与 ``EncryptedVault`` 一致（密钥名、空值、长度），只是明文存在内存里。
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from server.kernel.errors import InvalidRequestError, SecretMissingError
from server.kernel.secrets import MAX_SECRET_BYTES, validate_secret_name

if TYPE_CHECKING:
    from server.kernel.secrets import SecretVault


class MemorySecretVault:
    """按租户隔离的内存密钥库；``writes`` 记下谁写了什么名字（不记取值）。"""

    def __init__(self) -> None:
        """空库。"""
        self._values: dict[tuple[str, str], str] = {}
        self.writes: list[tuple[str, str, str]] = []

    async def put(self, tenant_id: str, name: str, value: str, *, actor: str) -> None:
        """写入或覆盖。"""
        validate_secret_name(name)
        if not value:
            raise InvalidRequestError("密钥取值不能为空")
        if len(value.encode("utf-8")) > MAX_SECRET_BYTES:
            raise InvalidRequestError(f"密钥取值超过 {MAX_SECRET_BYTES} 字节")
        self._values[(tenant_id, name)] = value
        self.writes.append((tenant_id, name, actor))

    async def get(self, tenant_id: str, name: str) -> str:
        """取明文；不存在抛 ``SecretMissingError``。"""
        value = self._values.get((tenant_id, name))
        if value is None:
            raise SecretMissingError(f"密钥 {name!r} 尚未配置")
        return value

    async def names(self, tenant_id: str) -> list[str]:
        """列出名字，按名字排序。"""
        return sorted(name for tenant, name in self._values if tenant == tenant_id)

    async def delete(self, tenant_id: str, name: str) -> bool:
        """删除；返回是否确实删掉了。"""
        return self._values.pop((tenant_id, name), None) is not None


if TYPE_CHECKING:

    def _conforms(vault: MemorySecretVault) -> SecretVault:
        """静态检查：满足 ``SecretVault``。"""
        return vault
