"""插件归档签名的数据结构与规范摘要（W4-0 契约稿第 7.1 节，冻结；ADR 0034 第 8 条）。

官方市场（market.lumorax.ai）上架的每个版本都带一份 ``ArchiveSignature``：签名公钥、归档与清单
各自的 SHA-256、签名时间、签发方、随版本公开的评测分数，以及 Ed25519 签名。约定：

- 公钥写作 ``ed25519:`` 加 32 字节原始公钥的 base64url（不带填充），与互联身份同一写法；
- ``key_id`` 是 32 字节原始公钥 SHA-256 的小写 hex（``key_id_for``）；
- 被签的字节是 ``signing_bytes``：去掉 ``signature`` 后其余字段的规范 JSON（键排序、无空白、
  UTF-8 原样），前面加一行域分隔前缀，保证同一把钥匙签的别种数据不会被当成归档签名。

本模块只放数据结构与摘要算法，**不验签**：``spec`` 只依赖 ``pydantic`` 与 ``pyyaml``（红线 9），
Ed25519 验签的纯函数在平台侧 ``server/kernel/plugins/signing.py``。
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import json
import re
from dataclasses import asdict, dataclass
from datetime import datetime
from typing import Literal

KEY_PREFIX = "ed25519:"
"""公钥文本的前缀。"""

ARCHIVE_DIGEST_DOMAIN = b"xuanpu/plugin-archive/1\n"
"""规范摘要的域分隔前缀。"""

SIGNATURE_DOMAIN = b"xuanpu/plugin-signature/1\n"
"""被签字节的域分隔前缀。"""

SignatureIssuer = Literal["lumorax_market", "third_party"]
"""签发方：官方市场，或第三方自签。"""

_HEX64 = re.compile(r"^[0-9a-f]{64}$")


def _unb64(text: str) -> bytes:
    """解 base64url（补回填充）；格式不对抛 ``ValueError``。"""
    try:
        return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))
    except (binascii.Error, ValueError) as exc:
        raise ValueError(f"不是合法的 base64url：{exc}") from exc


def public_key_raw(public_key: str) -> bytes:
    """公钥文本转 32 字节原始公钥；前缀或长度不对抛 ``ValueError``。"""
    if not public_key.startswith(KEY_PREFIX):
        raise ValueError(f"公钥要以 {KEY_PREFIX!r} 开头")
    raw = _unb64(public_key[len(KEY_PREFIX):])
    if len(raw) != 32:
        raise ValueError("Ed25519 公钥必须是 32 字节")
    return raw


def key_id_for(public_key: str) -> str:
    """签名公钥指纹：32 字节原始公钥 SHA-256 的小写 hex；公钥不合法抛 ``ValueError``。"""
    return hashlib.sha256(public_key_raw(public_key)).hexdigest()


def sha256_hex(data: bytes) -> str:
    """``data`` 的 SHA-256，64 位小写 hex。"""
    return hashlib.sha256(data).hexdigest()


def _check_utc_iso(text: str) -> None:
    """``signed_at`` 必须是带 UTC 时区的 ISO 8601；不合抛 ``ValueError``。"""
    try:
        moment = datetime.fromisoformat(text)
    except ValueError as exc:
        raise ValueError(f"signed_at 不是 ISO 8601：{text!r}") from exc
    offset = moment.utcoffset()
    if offset is None or offset.total_seconds() != 0:
        raise ValueError(f"signed_at 必须是 UTC：{text!r}")


@dataclass(frozen=True)
class ArchiveSignature:
    """一个插件版本归档的签名。构造时核各字段形状，不合抛 ``ValueError``（不核签名本身）。

    Attributes:
        key_id: 签名公钥指纹（``key_id_for(public_key)``）。
        public_key: ``ed25519:<base64url>``。
        archive_sha256: 归档字节的 SHA-256，64 位小写 hex。
        manifest_sha256: 清单原文字节的 SHA-256，64 位小写 hex。
        signed_at: 签名时间，ISO 8601 UTC。
        issuer: 签发方。
        eval_score: 官方市场随版本公开的评测分数（0..1）；没有评测为 ``None``。
        signature: Ed25519 签名的 base64url；还没签时为空串。
    """

    key_id: str
    public_key: str
    archive_sha256: str
    manifest_sha256: str
    signed_at: str
    issuer: SignatureIssuer
    eval_score: float | None = None
    signature: str = ""

    def __post_init__(self) -> None:
        """核字段形状：公钥与指纹对得上、两个摘要是小写 hex、时间是 UTC、分数在 0..1。"""
        if key_id_for(self.public_key) != self.key_id:
            raise ValueError("key_id 与 public_key 的指纹对不上")
        for name in ("archive_sha256", "manifest_sha256"):
            if not _HEX64.fullmatch(getattr(self, name)):
                raise ValueError(f"{name} 必须是 64 位小写 hex")
        _check_utc_iso(self.signed_at)
        if self.issuer not in ("lumorax_market", "third_party"):
            raise ValueError(f"不认识的签发方：{self.issuer!r}")
        if self.eval_score is not None and not 0.0 <= self.eval_score <= 1.0:
            raise ValueError("eval_score 必须在 0..1 之间")


def canonical_archive_digest(archive_bytes: bytes, manifest_raw: bytes) -> bytes:
    """归档与清单合起来的规范摘要（32 字节）：域前缀、归档 SHA-256、清单 SHA-256 再取 SHA-256。

    同一对字节恒得同一摘要，任一边改 1 字节摘要就变；市场索引、缓存与安装去重拿它作键，
    验签时拿它核对签名里记的两个摘要（``digest_of_signature``）。
    """
    inner = hashlib.sha256(archive_bytes).digest() + hashlib.sha256(manifest_raw).digest()
    return hashlib.sha256(ARCHIVE_DIGEST_DOMAIN + inner).digest()


def digest_of_signature(signature: ArchiveSignature) -> bytes:
    """按签名里记的两个摘要算出的规范摘要；与 ``canonical_archive_digest`` 同一算法。"""
    inner = bytes.fromhex(signature.archive_sha256) + bytes.fromhex(signature.manifest_sha256)
    return hashlib.sha256(ARCHIVE_DIGEST_DOMAIN + inner).digest()


def signing_bytes(signature: ArchiveSignature) -> bytes:
    """被签的字节：域前缀加去掉 ``signature`` 后其余字段的规范 JSON。"""
    fields = asdict(signature)
    del fields["signature"]
    body = json.dumps(fields, sort_keys=True, separators=(",", ":"), ensure_ascii=False,
                      allow_nan=False)
    return SIGNATURE_DOMAIN + body.encode("utf-8")


__all__ = [
    "ARCHIVE_DIGEST_DOMAIN",
    "KEY_PREFIX",
    "SIGNATURE_DOMAIN",
    "ArchiveSignature",
    "SignatureIssuer",
    "canonical_archive_digest",
    "digest_of_signature",
    "key_id_for",
    "public_key_raw",
    "sha256_hex",
    "signing_bytes",
]
