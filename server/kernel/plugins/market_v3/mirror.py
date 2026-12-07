"""离线镜像目录扫描（``mirror_dirs``）：支持签名 ``index.json`` 与 ``.zip`` + ``.sig.json`` 对。

离线镜像与在线官方市场走完全同一套 Ed25519 验签门禁与静态硬门禁；未签或非官方根公钥签发
的包一律不进入官方目录。扫描为同步读盘，调用方应通过 ``anyio.to_thread.run_sync`` 执行。
"""

from __future__ import annotations

import json
import logging
from collections.abc import Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any
from urllib.parse import urlsplit

from server.kernel.plugins.market_v3.crypto import (
    MarketIndexEntry,
    RevokedEntry,
    signature_from_dict,
    verify_archive_strict,
    verify_index_document,
)
from server.kernel.plugins.market_v3.deps_resolver import extract_uses
from server.kernel.plugins.market_v3.errors import PluginUnsafeError, SignatureTamperedError
from server.kernel.plugins.market_v3.scanner import scan_archive
from server.kernel.plugins.ports import MarketListing
from server.kernel.plugins.trust import is_official_key
from spec.localization import display_name_for

if TYPE_CHECKING:
    from collections.abc import Collection, Sequence
    from pathlib import Path

    from spec.signing import ArchiveSignature

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class ResolvedRelease:
    """合并后的一个官方上架版本（可能来自在线索引、离线镜像或两者）。"""

    listing: MarketListing
    signature: ArchiveSignature
    uses: tuple[str, ...] = ()
    local_path: Path | None = None


def _extract_names_from_manifest(
    display_value: object,
    description: str,
    plugin_id: str,
    meta: Mapping[str, Any],
) -> tuple[dict[str, str], dict[str, str]]:
    """把清单或附加元数据里的多语言名字与简介整理成字典。"""
    raw_dn = meta.get("display_name")
    if isinstance(raw_dn, Mapping) and raw_dn:
        display_name = {str(k): str(v) for k, v in raw_dn.items()}
    elif isinstance(display_value, Mapping):
        display_name = {str(k): str(v) for k, v in display_value.items()}
    elif isinstance(display_value, str) and display_value:
        display_name = {"zh-CN": display_value}
    else:
        fallback = display_name_for(None, "zh-CN") or plugin_id
        display_name = {"zh-CN": fallback}
    raw_sum = meta.get("summary")
    if isinstance(raw_sum, Mapping) and raw_sum:
        summary = {str(k): str(v) for k, v in raw_sum.items()}
    else:
        summary = {"zh-CN": description} if description else {}
    return display_name, summary


def _locate_mirror_zip(directory: Path, entry: MarketIndexEntry) -> Path | None:
    """按常见命名约定在镜像目录中找索引条目对应的本地归档文件。"""
    pid, ver = entry.listing.plugin_id, entry.listing.version
    candidates = [
        directory / f"{pid}-{ver}.zip",
        directory / pid / f"{ver}.zip",
        directory / f"{pid}_{ver}.zip",
    ]
    tail = urlsplit(entry.listing.download_url).path.rsplit("/", 1)[-1]
    if tail.endswith(".zip"):
        candidates.append(directory / tail)
    for path in candidates:
        if path.is_file():
            return path
    return None


def _scan_mirror_index_file(
    directory: Path,
    index_file: Path,
    *,
    official_keys: Collection[str],
    releases: dict[tuple[str, str], ResolvedRelease],
    revoked: list[RevokedEntry],
) -> None:
    """读取离线镜像目录中的签名 ``index.json`` 并定位对应的本地 ``.zip`` 文件。"""
    try:
        raw_doc = json.loads(index_file.read_text(encoding="utf-8"))
        signed_idx = verify_index_document(raw_doc, official_keys=official_keys)
    except (OSError, ValueError, SignatureTamperedError) as exc:
        logger.warning("跳过离线镜像里验签未通过的索引 %s：%s", index_file, exc)
        return
    revoked.extend(signed_idx.revoked)
    for entry in signed_idx.entries:
        local = _locate_mirror_zip(directory, entry)
        key = (entry.listing.plugin_id, entry.listing.version)
        releases[key] = ResolvedRelease(
            listing=entry.listing,
            signature=entry.signature,
            uses=entry.uses,
            local_path=local,
        )


def _scan_mirror_pair(
    zip_path: Path,
    sig_path: Path,
    *,
    official_keys: Collection[str],
    max_archive_bytes: int,
    kernel_version: str,
) -> ResolvedRelease | None:
    """校验离线镜像目录中的单个 ``.zip`` + ``.sig.json`` 对；仅收录官方信任根签名的合法包。"""
    try:
        archive_bytes = zip_path.read_bytes()
        sig_data = json.loads(sig_path.read_text(encoding="utf-8"))
        signature = signature_from_dict(sig_data)
        if signature.issuer != "lumorax_market" or not is_official_key(
            signature.public_key, official_keys
        ):
            return None
        manifest, _, is_official = verify_archive_strict(
            archive_bytes, signature, official_keys=official_keys
        )
        if not is_official:
            return None
        scan_archive(
            archive_bytes, max_archive_bytes=max_archive_bytes, kernel_version=kernel_version
        )
    except (OSError, ValueError, SignatureTamperedError, PluginUnsafeError) as exc:
        logger.warning("跳过离线镜像里不合法或验签失败的包 %s：%s", zip_path, exc)
        return None
    meta: dict[str, Any] = {}
    meta_path = zip_path.with_suffix(".meta.json")
    if meta_path.is_file():
        try:
            loaded = json.loads(meta_path.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                meta = loaded
        except (OSError, ValueError):
            meta = {}
    display_name, summary = _extract_names_from_manifest(
        manifest.display_name, manifest.description, manifest.id, meta
    )
    raw_uses = meta.get("uses")
    meta_uses = tuple(str(u) for u in raw_uses) if isinstance(raw_uses, list) else ()
    uses = tuple(dict.fromkeys([*extract_uses(manifest), *meta_uses]))
    listing = MarketListing(
        plugin_id=manifest.id,
        version=manifest.version,
        kind=manifest.kind,
        isolation=manifest.isolation,
        display_name=display_name,
        summary=summary,
        permissions=manifest.permissions,
        eval_score=signature.eval_score,
        signed_by_official=True,
        download_url=f"https://market.lumorax.ai/v1/archives/{manifest.id}/{manifest.version}.zip",
        archive_sha256=signature.archive_sha256,
    )
    return ResolvedRelease(listing=listing, signature=signature, uses=uses, local_path=zip_path)


def scan_mirror_dirs_sync(
    mirror_dirs: Sequence[Path],
    *,
    official_keys: Collection[str],
    max_archive_bytes: int,
    kernel_version: str,
) -> tuple[dict[tuple[str, str], ResolvedRelease], list[RevokedEntry]]:
    """同步扫描全部离线镜像目录（供 ``anyio.to_thread.run_sync`` 调用）。"""
    releases: dict[tuple[str, str], ResolvedRelease] = {}
    revoked: list[RevokedEntry] = []
    for directory in mirror_dirs:
        if not directory.is_dir():
            continue
        idx_file = directory / "index.json"
        if idx_file.is_file():
            _scan_mirror_index_file(
                directory, idx_file, official_keys=official_keys,
                releases=releases, revoked=revoked,
            )
        for zip_path in sorted(directory.rglob("*.zip")):
            sig_path = zip_path.with_suffix(".sig.json")
            if not sig_path.is_file():
                continue
            rel = _scan_mirror_pair(
                zip_path, sig_path, official_keys=official_keys,
                max_archive_bytes=max_archive_bytes, kernel_version=kernel_version,
            )
            if rel is not None:
                key = (rel.listing.plugin_id, rel.listing.version)
                if key not in releases or releases[key].local_path is None:
                    releases[key] = rel
    return releases, revoked


__all__ = ["ResolvedRelease", "scan_mirror_dirs_sync"]
