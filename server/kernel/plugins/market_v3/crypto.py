"""官方市场 Ed25519 归档验签与静态索引签名（M1 设计稿第 2、5.2 节）。

核心不变量（篡改不降级铁律）：
- 凡是附带了 ``ArchiveSignature`` 的归档，只要验签失败（归档或清单改 1 字节、末尾追加字节、
  zip 含同名重复条目、评测分数被篡改、自称 ``lumorax_market`` 却不是官方信任根公钥签发），
  一律抛出 ``SignatureTamperedError``（400 ``signature_tampered``），**绝不降级成未签名包**；
- 静态市场索引 ``index.json`` 带 Ed25519 ``index_signature``，覆盖全部 ``plugins`` 与
  ``revoked`` 吊销列表；每条记录还绑定官方 ``ArchiveSignature``，实现索引与包双重校验。
"""

from __future__ import annotations

import hmac
from collections.abc import Mapping
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any, cast

from server.kernel.federation.wire import (
    canonical_json,
    public_key_of,
    sign_bytes,
    verify_signature,
)
from server.kernel.plugins.market_v3.errors import SignatureTamperedError
from server.kernel.plugins.market_v3.scanner import find_duplicate_entries
from server.kernel.plugins.ports import MarketListing
from server.kernel.plugins.trust import is_official_key, verify_archive_signature
from spec.errors import SpecError
from spec.plugin import (
    IsolationLevel,
    PluginKind,
    PluginManifestV1,
    PluginPermissions,
    read_plugin_manifest,
)
from spec.signing import (
    ArchiveSignature,
    key_id_for,
    sha256_hex,
    signing_bytes,
)

if TYPE_CHECKING:
    from collections.abc import Collection

INDEX_SCHEMA_VERSION = 1
"""静态市场索引 ``index.json`` 的规范版本号。"""

INDEX_SIGNATURE_DOMAIN = b"xuanpu/market-index/1\n"
"""市场索引签名的域分隔前缀，与归档签名域隔离。"""


@dataclass(frozen=True)
class RevokedEntry:
    """官方市场吊销列表中的一条记录。"""

    plugin_id: str
    version: str
    sha256: str
    reason: str


@dataclass(frozen=True)
class MarketIndexEntry:
    """静态市场索引中的一个官方上架版本。"""

    listing: MarketListing
    signature: ArchiveSignature
    uses: tuple[str, ...] = ()


@dataclass(frozen=True)
class SignedMarketIndex:
    """已通过官方信任根验签的市场静态索引。"""

    schema_version: int
    generated_at: str
    entries: tuple[MarketIndexEntry, ...]
    revoked: tuple[RevokedEntry, ...]


def signature_to_dict(sig: ArchiveSignature) -> dict[str, Any]:
    """把 ``ArchiveSignature`` 序列化为可落盘或传输的 JSON 字典。"""
    return asdict(sig)


def signature_from_dict(data: Mapping[str, Any]) -> ArchiveSignature:
    """从字典反序列化 ``ArchiveSignature``；字段缺失或形状不对抛 ``SignatureTamperedError``。"""
    try:
        eval_raw = data.get("eval_score")
        eval_score = None if eval_raw is None else float(eval_raw)
        return ArchiveSignature(
            key_id=str(data["key_id"]),
            public_key=str(data["public_key"]),
            archive_sha256=str(data["archive_sha256"]),
            manifest_sha256=str(data["manifest_sha256"]),
            signed_at=str(data["signed_at"]),
            issuer=data["issuer"],
            eval_score=eval_score,
            signature=str(data.get("signature", "")),
        )
    except (KeyError, TypeError, ValueError) as exc:
        raise SignatureTamperedError(f"插件签名数据结构非法：{exc}") from exc


def verify_archive_strict(
    archive_bytes: bytes,
    signature: ArchiveSignature,
    *,
    official_keys: Collection[str],
    expected_sha256: str | None = None,
) -> tuple[PluginManifestV1, bytes, bool]:
    """对带签名的归档执行严苛验签；任何篡改或重复条目一律抛 ``SignatureTamperedError``，绝不降级。

    Returns:
        ``(manifest, manifest_raw, is_official)``：``is_official`` 为真仅当签名由官方信任根签发且
        ``issuer == "lumorax_market"``。
    """
    try:
        duplicates = find_duplicate_entries(archive_bytes)
    except Exception as exc:
        raise SignatureTamperedError(f"带签名的归档结构已损坏：{exc}") from exc
    if duplicates:
        raise SignatureTamperedError(
            f"归档存在同名重复条目（疑似被篡改）：{', '.join(duplicates)}"
        )
    actual_sha256 = sha256_hex(archive_bytes)
    if expected_sha256 is not None and not hmac.compare_digest(actual_sha256, expected_sha256):
        raise SignatureTamperedError("归档哈希与市场声明不一致，拒绝安装")
    try:
        manifest, manifest_raw = read_plugin_manifest(archive_bytes)
    except SpecError as exc:
        raise SignatureTamperedError(f"带签名的归档清单损坏或无法读取：{exc}") from exc
    if not verify_archive_signature(
        signature, archive_bytes, manifest_raw, official_keys=official_keys
    ):
        raise SignatureTamperedError("插件归档签名校验失败（内容被篡改或签发公钥不受信任）")
    return manifest, manifest_raw, signature.issuer == "lumorax_market"


def index_signing_bytes(index_body: Mapping[str, Any]) -> bytes:
    """计算静态市场索引的待签字节（去掉 ``index_signature`` 后的规范 JSON 加域前缀）。"""
    payload = {k: v for k, v in index_body.items() if k != "index_signature"}
    return INDEX_SIGNATURE_DOMAIN + canonical_json(payload)


def sign_index_document(
    private_raw: bytes,
    index_body: Mapping[str, Any],
    *,
    signed_at: datetime,
) -> dict[str, Any]:
    """用官方根私钥给静态市场索引 ``index.json`` 签名，返回完整索引字典。"""
    if signed_at.tzinfo is None:
        raise ValueError("signed_at 必须带时区")
    public_key = public_key_of(private_raw)
    doc = {k: v for k, v in index_body.items() if k != "index_signature"}
    sig_value = sign_bytes(private_raw, index_signing_bytes(doc))
    doc["index_signature"] = {
        "key_id": key_id_for(public_key),
        "public_key": public_key,
        "signed_at": signed_at.astimezone(UTC).isoformat(),
        "signature": sig_value,
    }
    return doc


def _parse_entry(raw: Mapping[str, Any], *, official_keys: Collection[str]) -> MarketIndexEntry:
    """解析并双重验签单条官方市场索引记录。"""
    sig_obj = raw.get("signature")
    if not isinstance(sig_obj, Mapping):
        raise SignatureTamperedError("索引条目缺少 signature 对象")
    sig = signature_from_dict(sig_obj)
    if sig.issuer != "lumorax_market" or not is_official_key(sig.public_key, official_keys):
        raise SignatureTamperedError("索引条目签名不由官方信任根公钥签发")
    if not verify_signature(sig.public_key, signing_bytes(sig), sig.signature):
        raise SignatureTamperedError("索引条目内嵌的插件签名校验失败")
    archive_sha256 = str(raw["archive_sha256"])
    if not hmac.compare_digest(archive_sha256, sig.archive_sha256):
        raise SignatureTamperedError("索引条目的 archive_sha256 与签名内摘要不一致")
    perms_raw = raw.get("permissions", {})
    perms = PluginPermissions.model_validate(perms_raw)
    uses_raw = raw.get("uses", ())
    uses = tuple(str(u) for u in uses_raw) if isinstance(uses_raw, (list, tuple)) else ()
    listing = MarketListing(
        plugin_id=str(raw["plugin_id"]),
        version=str(raw["version"]),
        kind=cast("PluginKind", raw["kind"]),
        isolation=cast("IsolationLevel", raw["isolation"]),
        display_name={str(k): str(v) for k, v in dict(raw.get("display_name", {})).items()},
        summary={str(k): str(v) for k, v in dict(raw.get("summary", {})).items()},
        permissions=perms,
        eval_score=sig.eval_score,
        signed_by_official=True,
        download_url=str(raw["download_url"]),
        archive_sha256=archive_sha256,
    )
    return MarketIndexEntry(listing=listing, signature=sig, uses=uses)


def _parse_revoked(raw: Mapping[str, Any]) -> RevokedEntry:
    """解析一条吊销记录。"""
    return RevokedEntry(
        plugin_id=str(raw["plugin_id"]),
        version=str(raw["version"]),
        sha256=str(raw.get("sha256", "")),
        reason=str(raw.get("reason", "revoked")),
    )


def verify_index_document(
    index_doc: Mapping[str, Any],
    *,
    official_keys: Collection[str],
) -> SignedMarketIndex:
    """验签静态市场索引并解析插件条目与吊销列表；任何异常或篡改抛 ``SignatureTamperedError``。"""
    if not isinstance(index_doc, Mapping):
        raise SignatureTamperedError("市场索引必须是 JSON 对象")
    if index_doc.get("schema_version") != INDEX_SCHEMA_VERSION:
        raise SignatureTamperedError(f"不支持的市场索引版本：{index_doc.get('schema_version')!r}")
    idx_sig = index_doc.get("index_signature")
    if not isinstance(idx_sig, Mapping):
        raise SignatureTamperedError("市场索引缺少 index_signature")
    pub = str(idx_sig.get("public_key", ""))
    sig_val = str(idx_sig.get("signature", ""))
    key_id = str(idx_sig.get("key_id", ""))
    if not is_official_key(pub, official_keys):
        raise SignatureTamperedError("市场索引签名公钥不在官方信任根列表内")
    try:
        expected_key_id = key_id_for(pub)
    except ValueError as exc:
        raise SignatureTamperedError(f"市场索引公钥格式非法：{exc}") from exc
    if key_id != expected_key_id:
        raise SignatureTamperedError("市场索引 key_id 与 public_key 不匹配")
    if not verify_signature(pub, index_signing_bytes(index_doc), sig_val):
        raise SignatureTamperedError("市场索引 Ed25519 签名校验失败")
    plugins_raw = index_doc.get("plugins")
    revoked_raw = index_doc.get("revoked", [])
    if not isinstance(plugins_raw, list) or not isinstance(revoked_raw, list):
        raise SignatureTamperedError("市场索引 plugins 与 revoked 必须是列表")
    try:
        entries = tuple(_parse_entry(item, official_keys=official_keys) for item in plugins_raw)
        revoked = tuple(_parse_revoked(item) for item in revoked_raw)
    except (KeyError, TypeError, ValueError) as exc:
        raise SignatureTamperedError(f"市场索引条目结构不合法：{exc}") from exc
    return SignedMarketIndex(
        schema_version=INDEX_SCHEMA_VERSION,
        generated_at=str(index_doc.get("generated_at", "")),
        entries=entries,
        revoked=revoked,
    )


__all__ = [
    "INDEX_SCHEMA_VERSION",
    "INDEX_SIGNATURE_DOMAIN",
    "MarketIndexEntry",
    "RevokedEntry",
    "SignedMarketIndex",
    "index_signing_bytes",
    "sign_index_document",
    "signature_from_dict",
    "signature_to_dict",
    "verify_archive_strict",
    "verify_index_document",
]
