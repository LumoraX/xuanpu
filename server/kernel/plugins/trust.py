"""插件归档的 Ed25519 签名、验签与安装风险预检的纯函数（W4-0 契约稿第 7.1、7.2 节）。

``spec/signing.py`` 只放数据结构与摘要（``spec`` 不依赖 ``cryptography``，红线 9），签与验在这里：

- ``sign_archive``：按 ``spec.signing.signing_bytes`` 签一份 ``ArchiveSignature``（打包签名工具与
  测试用）；
- ``verify_archive_signature``：两个摘要对得上、Ed25519 签名对得上，且自称官方的必须是官方根公钥
  签的，才为真；
- ``install_risk_report``：按清单与「是不是官方签名」列出风险提醒。

Ed25519 的原语复用互联的 ``server.kernel.federation.wire``（同一种公钥与签名写法）。本模块不碰 IO、
不持有私钥：私钥由调用方按原始 32 字节交进来。
"""

from __future__ import annotations

import hmac
from dataclasses import replace
from datetime import UTC
from typing import TYPE_CHECKING

from server.kernel.federation.wire import public_key_of, sign_bytes, verify_signature
from server.kernel.plugins.ports import (
    NOT_FROM_OFFICIAL_MARKET,
    REQUESTS_EFFECT,
    REQUESTS_MEMORY_WRITE,
    REQUESTS_NETWORK,
    InstallRiskReport,
)
from spec.signing import (
    ArchiveSignature,
    canonical_archive_digest,
    digest_of_signature,
    key_id_for,
    sha256_hex,
    signing_bytes,
)

if TYPE_CHECKING:
    from collections.abc import Collection
    from datetime import datetime

    from spec.plugin import PluginManifestV1
    from spec.signing import SignatureIssuer


def sign_archive(private_raw: bytes, *, archive_bytes: bytes, manifest_raw: bytes,
                 signed_at: datetime, issuer: SignatureIssuer,
                 eval_score: float | None = None) -> ArchiveSignature:
    """用原始私钥给归档签名；``signed_at`` 必须带时区，按 UTC 写出。"""
    if signed_at.tzinfo is None:
        raise ValueError("signed_at 必须带时区")
    public_key = public_key_of(private_raw)
    unsigned = ArchiveSignature(
        key_id=key_id_for(public_key), public_key=public_key,
        archive_sha256=sha256_hex(archive_bytes), manifest_sha256=sha256_hex(manifest_raw),
        signed_at=signed_at.astimezone(UTC).isoformat(), issuer=issuer, eval_score=eval_score)
    signature = sign_bytes(private_raw, signing_bytes(unsigned))
    return replace(unsigned, signature=signature)


def is_official_key(public_key: str, official_keys: Collection[str]) -> bool:
    """``public_key`` 是不是官方根公钥之一；根公钥表为空时谁都不是（失败即安全）。"""
    return public_key in official_keys


def verify_archive_signature(signature: ArchiveSignature, archive_bytes: bytes,
                             manifest_raw: bytes, *, official_keys: Collection[str]) -> bool:
    """验签：摘要、Ed25519 签名都对得上，且 ``lumorax_market`` 签发的必须是官方根公钥签的。

    任何一项对不上都为假（验签的定义如此，不是吞错）。第三方签名验得过也只说明「这个包是这把
    钥匙签的、没被改过」，不等于官方背书：是否官方看 ``signed_by_official``。
    """
    actual = canonical_archive_digest(archive_bytes, manifest_raw)
    if not hmac.compare_digest(actual, digest_of_signature(signature)):
        return False
    if signature.issuer == "lumorax_market" and not is_official_key(signature.public_key,
                                                                     official_keys):
        return False
    return verify_signature(signature.public_key, signing_bytes(signature), signature.signature)


def signed_by_official(signature: ArchiveSignature | None, archive_bytes: bytes,
                       manifest_raw: bytes, *, official_keys: Collection[str]) -> bool:
    """有签名、签发方是官方市场、且验得过，才算官方签名。"""
    return (signature is not None and signature.issuer == "lumorax_market"
            and verify_archive_signature(signature, archive_bytes, manifest_raw,
                                         official_keys=official_keys))


def install_risk_report(manifest: PluginManifestV1, *, official: bool) -> InstallRiskReport:
    """按清单列风险提醒：市场之外先提醒一句，再逐项列出网域名、对外动作与写记忆。

    官方签名的包同样逐项列权限（主人安装时逐项看见），只是不要求额外确认风险。
    """
    perms = manifest.permissions
    warnings = ([] if official else [NOT_FROM_OFFICIAL_MARKET])
    warnings += [REQUESTS_NETWORK + host for host in perms.network]
    warnings += [REQUESTS_EFFECT + effect for effect in perms.effects]
    warnings += [REQUESTS_MEMORY_WRITE + item for item in perms.memory_write]
    return InstallRiskReport(
        plugin_id=manifest.id, version=manifest.version, signed_by_official=official,
        warnings=tuple(warnings), permissions=perms, requires_risk_acceptance=not official)


__all__ = [
    "install_risk_report",
    "is_official_key",
    "sign_archive",
    "signed_by_official",
    "verify_archive_signature",
]
