"""VAPID 密钥的取法与签名（N6 设计稿第 5.2 节，契约稿第 12.1 节裁定 N6-3）。

取私钥，先命中的为准：

1. 配置 ``v2.push.vapid_private_key`` 给了 → 用配置；同时给了 ``vapid_public_key`` 却与私钥算出来的
   不一致 → 抛 ``VapidConfigError``（配错了要暴露）；只给公钥不给私钥同样报错；
2. ``SecretVault.get(vapid_tenant, vapid_secret_name)`` 取到 → 用它，公钥从私钥算（只存一份）；
3. 取不到（``SecretMissingError``）→ 生成 P-256 私钥存进保管库，再取一次以存着的为准；记 INFO
   「已生成推送密钥」（不含密钥）。

联系地址取 ``vapid_subject``，没给用 ``https`` 的 ``server.public_url``；两样都没有时推送不开
（``resolve_subject`` 交回 None，由组合模块记 WARNING）。

私钥的存法：32 字节标量的 base64url（不带填充），与浏览器生态的 VAPID 私钥写法一致。
"""

from __future__ import annotations

import base64
import logging
from dataclasses import dataclass
from datetime import timedelta
from typing import TYPE_CHECKING
from urllib.parse import urlsplit

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec
from py_vapid import Vapid  # type: ignore[import-untyped]  # 该库无类型桩

from server.kernel.errors import SecretMissingError

if TYPE_CHECKING:
    from datetime import datetime

    from server.kernel.config_sections.v2_push import PushSection
    from server.kernel.secrets import SecretVault

logger = logging.getLogger(__name__)

JWT_LIFETIME = timedelta(hours=12)
"""签名的有效期（推送服务要求不超过 24 小时）。"""
VAULT_ACTOR = "notify.push"
"""写保管库时记的执行者。"""


class VapidConfigError(ValueError):
    """VAPID 配置自相矛盾（公私钥不配对、只给了公钥）：启动时就要暴露。"""


def b64url(raw: bytes) -> str:
    """base64url，不带填充。"""
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def b64url_decode(text: str) -> bytes:
    """解 base64url（补上省掉的填充）；不合法抛 ``ValueError``。"""
    padded = text + "=" * (-len(text) % 4)
    return base64.b64decode(padded, altchars=b"-_", validate=True)


@dataclass(frozen=True)
class VapidKeys:
    """就绪的一套 VAPID：私钥、公钥（base64url 的未压缩点）与联系地址。"""

    private_key: ec.EllipticCurvePrivateKey
    public_key: str
    subject: str

    def authorization(self, endpoint: str, now: datetime) -> str:
        """一次推送的 ``Authorization`` 头：JWT 的 ``aud`` 是 endpoint 的源，``exp`` 在 12 小时后。"""
        parts = urlsplit(endpoint)
        claims = {"aud": f"{parts.scheme}://{parts.netloc}",
                  "exp": int((now + JWT_LIFETIME).timestamp()), "sub": self.subject}
        return str(Vapid(self.private_key).sign(claims)["Authorization"])


def public_of(private_key: ec.EllipticCurvePrivateKey) -> str:
    """私钥对应的公钥（未压缩点的 base64url，即浏览器要的 ``applicationServerKey``）。"""
    point = private_key.public_key().public_bytes(
        serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint)
    return b64url(point)


def private_from_text(text: str) -> ec.EllipticCurvePrivateKey:
    """从 base64url 的 32 字节标量还原私钥；不合法抛 ``VapidConfigError``。"""
    try:
        raw = b64url_decode(text.strip())
    except ValueError as exc:
        raise VapidConfigError("推送私钥不是合法的 base64url") from exc
    if len(raw) != 32:
        raise VapidConfigError("推送私钥应是 32 字节的 P-256 标量")
    return ec.derive_private_key(int.from_bytes(raw, "big"), ec.SECP256R1())


def private_to_text(private_key: ec.EllipticCurvePrivateKey) -> str:
    """私钥写成 base64url 的 32 字节标量。"""
    return b64url(private_key.private_numbers().private_value.to_bytes(32, "big"))


def resolve_subject(section: PushSection, public_url: str | None) -> str | None:
    """VAPID 的联系地址：配置的 ``vapid_subject``，没给用 ``https`` 的对外地址；都没有交回 None。"""
    if section.vapid_subject:
        return section.vapid_subject
    if public_url and public_url.lower().startswith("https://"):
        return public_url.rstrip("/")
    return None


def _from_config(section: PushSection) -> ec.EllipticCurvePrivateKey | None:
    """配置里给了私钥就用它（与给的公钥核对）；只给公钥报错；都没给交回 None。"""
    if section.vapid_private_key is None:
        if section.vapid_public_key:
            raise VapidConfigError("只配了推送公钥、没配私钥（v2.push.vapid_private_key）")
        return None
    key = private_from_text(section.vapid_private_key.get_secret_value())
    if section.vapid_public_key and section.vapid_public_key.strip() != public_of(key):
        raise VapidConfigError("推送公钥与私钥不配对（v2.push.vapid_public_key）")
    return key


async def load_keys(section: PushSection, vault: SecretVault, subject: str) -> VapidKeys:
    """按「配置 → 保管库 → 生成并存入」取 VAPID 私钥。

    Raises:
        VapidConfigError: 配置自相矛盾，或保管库里存着的不是合法私钥。
    """
    key = _from_config(section)
    if key is None:
        key = await _from_vault(section, vault)
    return VapidKeys(key, public_of(key), subject)


async def _from_vault(section: PushSection, vault: SecretVault) -> ec.EllipticCurvePrivateKey:
    """保管库里有就用；没有就生成一把存进去，再取一次以存着的为准。"""
    tenant, name = section.vapid_tenant, section.vapid_secret_name
    try:
        return private_from_text(await vault.get(tenant, name))
    except SecretMissingError:
        logger.debug("保管库里还没有推送密钥，现在生成")
    fresh = ec.generate_private_key(ec.SECP256R1())
    await vault.put(tenant, name, private_to_text(fresh), actor=VAULT_ACTOR)
    logger.info("已生成推送密钥并存进保管库")
    return private_from_text(await vault.get(tenant, name))


__all__ = ["JWT_LIFETIME", "VapidConfigError", "VapidKeys", "b64url", "b64url_decode",
           "load_keys", "private_from_text", "private_to_text", "public_of", "resolve_subject"]
