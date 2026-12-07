"""命令行子命令 ``xuanpu plugin-sign``：Ed25519 密钥生成、插件打包签名、静态市场索引与离线验签。

经 ``cli/commands/`` 自动发现，不修改 ``cli/main.py``。支持三个子动作：
- ``xuanpu plugin-sign keygen``：生成 Ed25519 密钥对；
- ``xuanpu plugin-sign sign``：过静态硬门禁、确定性打包、签出 ``.zip`` 与 ``.sig.json``，
  可选更新签名 ``index.json``；
- ``xuanpu plugin-sign verify``：离线校验归档签名、静态硬门禁与可选 ``index.json``。
"""

from __future__ import annotations

import base64
import binascii
import io
import json
import os
import stat
import sys
import zipfile
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

from server.kernel.errors import PlatformError
from server.kernel.federation.wire import generate_private_key, public_key_of
from server.kernel.plugins.market_v3.crypto import (
    INDEX_SCHEMA_VERSION,
    sign_index_document,
    signature_from_dict,
    signature_to_dict,
    verify_archive_strict,
    verify_index_document,
)
from server.kernel.plugins.market_v3.deps_resolver import extract_uses
from server.kernel.plugins.market_v3.errors import PluginUnsafeError, SignatureTamperedError
from server.kernel.plugins.market_v3.scanner import scan_archive
from server.kernel.plugins.trust import sign_archive
from spec.manifest import MANIFEST_FILENAME
from spec.plugin import PLUGIN_MANIFEST_FILENAME
from spec.signing import key_id_for

if TYPE_CHECKING:
    import argparse

__all__ = [
    "PRIV_KEY_PREFIX",
    "pack_plugin_dir",
    "read_private_key_file",
    "register",
]

EXIT_OK = 0
EXIT_FAILED = 1
PRIV_KEY_PREFIX = "ed25519-priv:"
_FIXED_TIME = (2020, 1, 1, 0, 0, 0)
_SKIPPED_DIRS = frozenset({
    ".git", ".hg", ".svn", "__pycache__", ".venv", "node_modules", ".pytest_cache", ".mypy_cache",
})
_SKIPPED_FILES = frozenset({".DS_Store", ".env"})


def _b64(raw: bytes) -> str:
    """无填充 base64url 编码。"""
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def _unb64(text: str) -> bytes:
    """无填充 base64url 解码；格式错误抛 ``ValueError``。"""
    try:
        return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))
    except (binascii.Error, ValueError) as exc:
        raise ValueError(f"密钥不是合法的 base64url：{exc}") from exc


def _write_secure(path: Path, text: str, *, mode: int, force: bool) -> None:
    """写出文件并设置权限；已存在且未传 ``--force`` 时拒绝覆盖。"""
    if path.exists() and not force:
        raise OSError(f"文件已存在（如需覆盖请加 --force）：{path}")
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, mode)
    try:
        os.write(fd, text.encode("utf-8"))
    finally:
        os.close(fd)
    os.chmod(path, mode)


def read_private_key_file(path: Path) -> bytes:
    """从文件读取 32 字节原始 Ed25519 私钥（支持 ``ed25519-priv:<base64url>``）。"""
    text = path.read_text(encoding="utf-8").strip()
    if not text.startswith(PRIV_KEY_PREFIX):
        raise ValueError(f"私钥文件必须以 {PRIV_KEY_PREFIX!r} 开头：{path}")
    raw = _unb64(text[len(PRIV_KEY_PREFIX):])
    if len(raw) != 32:
        raise ValueError("Ed25519 私钥长度必须是 32 字节")
    return raw


def _read_public_key_arg(raw: str) -> str:
    """把 ``--public-key`` 参数解析为 ``ed25519:...`` 文本（可直接传文本，也可传公钥文件路径）。"""
    stripped = raw.strip()
    if stripped.startswith("ed25519:"):
        return stripped
    path = Path(stripped)
    if path.is_file():
        return path.read_text(encoding="utf-8").strip()
    raise ValueError(f"不是合法的公钥文本或可读文件：{raw!r}")


def pack_plugin_dir(root: Path) -> bytes:
    """把含 ``plugin.yaml`` 或 ``xuanpu.yaml`` 的插件目录确定性打成 zip 归档（拒符号链接）。"""
    if not root.is_dir():
        raise ValueError(f"插件目录不存在：{root}")
    has_plugin = (root / PLUGIN_MANIFEST_FILENAME).is_file()
    has_legacy = (root / MANIFEST_FILENAME).is_file()
    if not has_plugin and not has_legacy:
        raise ValueError(f"{root} 下没有 {PLUGIN_MANIFEST_FILENAME} 或 {MANIFEST_FILENAME}")
    if has_plugin and has_legacy:
        raise ValueError(f"{root} 下同时存在 {PLUGIN_MANIFEST_FILENAME} 与 {MANIFEST_FILENAME}")
    files: list[Path] = []
    for path in sorted(root.rglob("*")):
        rel = path.relative_to(root)
        if any(part in _SKIPPED_DIRS for part in rel.parts):
            continue
        if path.is_symlink():
            raise PluginUnsafeError(
                f"插件目录禁止包含符号链接：{rel.as_posix()}",
                (f"包含符号链接：{rel.as_posix()}",),
            )
        if path.is_file() and path.name not in _SKIPPED_FILES:
            files.append(path)
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for path in files:
            rel_posix = path.relative_to(root).as_posix()
            info = zipfile.ZipInfo(rel_posix, date_time=_FIXED_TIME)
            info.compress_type = zipfile.ZIP_DEFLATED
            executable = bool(path.stat().st_mode & stat.S_IXUSR)
            mode = 0o755 if executable else 0o644
            info.external_attr = (stat.S_IFREG | mode) << 16
            zf.writestr(info, path.read_bytes())
    return buf.getvalue()


def _parse_locale_map(items: list[str] | None, fallback: str) -> dict[str, str]:
    """把 ``['zh-CN=名称', 'en=Name']`` 或 ``['名称']`` 解析为多语言字典。"""
    result: dict[str, str] = {}
    for entry in items or ():
        if "=" in entry:
            lang, text = entry.split("=", 1)
            if lang.strip() and text.strip():
                result[lang.strip()] = text.strip()
        elif entry.strip():
            result["zh-CN"] = entry.strip()
    if not result and fallback:
        result["zh-CN"] = fallback
    return result


def _parse_revoke_item(raw: str) -> dict[str, str]:
    """解析 ``plugin_id:version:sha256:reason`` 格式的吊销条目。"""
    parts = raw.split(":", 3)
    if len(parts) < 2 or not parts[0].strip() or not parts[1].strip():
        raise ValueError(f"--revoke 格式应为 plugin_id:version[:sha256[:reason]]，收到：{raw!r}")
    return {
        "plugin_id": parts[0].strip(),
        "version": parts[1].strip(),
        "sha256": parts[2].strip() if len(parts) >= 3 else "",
        "reason": parts[3].strip() if len(parts) == 4 and parts[3].strip() else "revoked",
    }


def _update_index_file(
    index_path: Path,
    *,
    private_raw: bytes,
    entry: dict[str, Any],
    revocations: list[dict[str, str]],
    now: datetime,
) -> None:
    """读取（或初始化）静态市场 ``index.json``，更新该版本与吊销列表并重签 ``index_signature``。"""
    plugins: list[dict[str, Any]] = []
    revoked: list[dict[str, Any]] = []
    if index_path.is_file():
        existing = json.loads(index_path.read_text(encoding="utf-8"))
        plugins = [
            item
            for item in existing.get("plugins", [])
            if (item.get("plugin_id"), item.get("version"))
            != (entry["plugin_id"], entry["version"])
        ]
        revoked = list(existing.get("revoked", []))
    plugins.append(entry)
    plugins.sort(key=lambda item: (str(item["plugin_id"]), str(item["version"])))
    for rev in revocations:
        if rev not in revoked:
            revoked.append(rev)
    body = {
        "schema_version": INDEX_SCHEMA_VERSION,
        "generated_at": now.astimezone(UTC).isoformat(),
        "plugins": plugins,
        "revoked": revoked,
    }
    signed = sign_index_document(private_raw, body, signed_at=now)
    index_path.parent.mkdir(parents=True, exist_ok=True)
    index_path.write_text(
        json.dumps(signed, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )


def _cmd_keygen(args: argparse.Namespace) -> int:
    """生成 Ed25519 密钥对，可选写出私钥（0600）与公钥文件。"""
    private_raw = generate_private_key()
    priv_text = PRIV_KEY_PREFIX + _b64(private_raw)
    pub_text = public_key_of(private_raw)
    kid = key_id_for(pub_text)
    if args.private_out:
        _write_secure(Path(args.private_out), priv_text + "\n", mode=0o600, force=args.force)
    if args.public_out:
        _write_secure(Path(args.public_out), pub_text + "\n", mode=0o644, force=args.force)
    if args.json:
        payload: dict[str, Any] = {"key_id": kid, "public_key": pub_text}
        if not args.private_out:
            payload["private_key"] = priv_text
        print(json.dumps(payload, ensure_ascii=False, indent=2))
        return EXIT_OK
    print(f"key_id: {kid}")
    print(f"public_key: {pub_text}")
    if args.private_out:
        print(f"私钥已写入（0600）：{args.private_out}")
    else:
        print(f"private_key: {priv_text}")
    return EXIT_OK


def _cmd_sign(args: argparse.Namespace) -> int:
    """校验静态硬门禁、打包签名产出 ``.zip`` 与 ``.sig.json``，可选更新静态 ``index.json``。"""
    source = Path(args.source)
    private_raw = read_private_key_file(Path(args.key))
    archive_bytes = pack_plugin_dir(source) if source.is_dir() else source.read_bytes()
    scanned = scan_archive(archive_bytes)
    now = datetime.now(UTC)
    sig = sign_archive(
        private_raw,
        archive_bytes=archive_bytes,
        manifest_raw=scanned.manifest_raw,
        signed_at=now,
        issuer=args.issuer,
        eval_score=args.eval_score,
    )
    if args.output:
        zip_out = Path(args.output)
    else:
        out_dir = Path(args.output_dir)
        zip_out = out_dir / f"{scanned.manifest.id}-{scanned.manifest.version}.zip"
    zip_out.parent.mkdir(parents=True, exist_ok=True)
    zip_out.write_bytes(archive_bytes)
    sig_out = zip_out.with_suffix(".sig.json")
    sig_out.write_text(
        json.dumps(signature_to_dict(sig), ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    if args.index:
        if args.issuer != "lumorax_market":
            raise ValueError("写入静态官方市场 index.json 时 --issuer 必须是 lumorax_market")
        base_url = args.base_url.rstrip("/")
        manifest = scanned.manifest
        dn_fallback = (
            manifest.display_name if isinstance(manifest.display_name, str) else manifest.id
        )
        display_name = (
            dict(manifest.display_name)
            if isinstance(manifest.display_name, dict) and not args.display_name
            else _parse_locale_map(args.display_name, dn_fallback)
        )
        summary = _parse_locale_map(args.summary, manifest.description)
        uses = list(dict.fromkeys([*extract_uses(manifest), *(args.uses or ())]))
        entry = {
            "plugin_id": manifest.id,
            "version": manifest.version,
            "kind": manifest.kind,
            "isolation": manifest.isolation,
            "display_name": display_name,
            "summary": summary,
            "permissions": manifest.permissions.model_dump(mode="json", by_alias=True),
            "uses": uses,
            "eval_score": sig.eval_score,
            "download_url": f"{base_url}/{manifest.id}/{manifest.version}.zip",
            "archive_sha256": sig.archive_sha256,
            "signature": signature_to_dict(sig),
        }
        revocations = [_parse_revoke_item(r) for r in (args.revoke or ())]
        _update_index_file(
            Path(args.index),
            private_raw=private_raw,
            entry=entry,
            revocations=revocations,
            now=now,
        )
    print(
        f"签名成功：{scanned.manifest.id} {scanned.manifest.version}"
        f"（issuer={sig.issuer}，sha256={sig.archive_sha256[:12]}…）"
    )
    print(f"  归档：{zip_out}")
    print(f"  签名：{sig_out}")
    if args.index:
        print(f"  索引：{args.index}")
    return EXIT_OK


def _cmd_verify(args: argparse.Namespace) -> int:
    """离线校验插件归档签名、静态硬门禁与可选 ``index.json``。"""
    archive_path = Path(args.archive)
    sig_path = Path(args.signature) if args.signature else archive_path.with_suffix(".sig.json")
    official_keys = [_read_public_key_arg(k) for k in (args.public_key or ())]
    archive_bytes = archive_path.read_bytes()
    sig_data = json.loads(sig_path.read_text(encoding="utf-8"))
    sig = signature_from_dict(sig_data)
    manifest, _, is_official = verify_archive_strict(
        archive_bytes, sig, official_keys=official_keys
    )
    scan_archive(archive_bytes)
    if args.index:
        idx_doc = json.loads(Path(args.index).read_text(encoding="utf-8"))
        verify_index_document(idx_doc, official_keys=official_keys)
    label = "官方签名" if is_official else "第三方自签"
    print(
        f"验签通过：{manifest.id} {manifest.version}（{label}，key_id={sig.key_id[:12]}…，"
        f"eval_score={sig.eval_score}）"
    )
    return EXIT_OK


def _dispatch(args: argparse.Namespace) -> int:
    """统一执行并捕获可预期错误打印到 stderr 返回 1。"""
    try:
        if args.action == "keygen":
            return _cmd_keygen(args)
        if args.action == "sign":
            return _cmd_sign(args)
        if args.action == "verify":
            return _cmd_verify(args)
    except (PlatformError, SignatureTamperedError, PluginUnsafeError, ValueError, OSError) as exc:
        print(f"错误：{exc}", file=sys.stderr)
        return EXIT_FAILED
    print(f"错误：未知子命令 {args.action!r}", file=sys.stderr)
    return EXIT_FAILED


def register(subparsers: argparse._SubParsersAction[Any]) -> None:
    """向 ``xuanpu`` 主解析器登记 ``plugin-sign`` 子命令及其三个动作。"""
    parser = subparsers.add_parser(
        "plugin-sign",
        help="生成 Ed25519 密钥对、对插件包打包签名、生成市场索引及离线验签",
    )
    actions = parser.add_subparsers(dest="action", required=True)

    keygen = actions.add_parser("keygen", help="生成 Ed25519 签名密钥对")
    keygen.add_argument("--private-out", help="写出私钥文件路径（0600 权限）")
    keygen.add_argument("--public-out", help="写出公钥文件路径")
    keygen.add_argument("--force", action="store_true", help="允许覆盖已存在的密钥文件")
    keygen.add_argument("--json", action="store_true", help="以 JSON 格式输出结果")
    keygen.set_defaults(handler=_dispatch)

    sign = actions.add_parser("sign", help="校验静态硬门禁、打包并对插件归档签名")
    sign.add_argument("source", help="插件目录或 .zip 归档路径")
    sign.add_argument("--key", required=True, help="Ed25519 私钥文件路径")
    sign.add_argument("-o", "--output", help="输出 .zip 归档路径")
    sign.add_argument("--output-dir", default=".", help="未指定 --output 时的输出目录")
    sign.add_argument(
        "--issuer",
        choices=["lumorax_market", "third_party"],
        default="lumorax_market",
        help="签发方：官方市场或第三方",
    )
    sign.add_argument("--eval-score", type=float, help="官方市场随版本公开的评测分数（0..1）")
    sign.add_argument("--index", help="生成或更新静态市场 index.json 路径并签名")
    sign.add_argument(
        "--base-url",
        default="https://market.lumorax.ai/v1/archives",
        help="写入 index.json 的归档下载基址（HTTPS）",
    )
    sign.add_argument(
        "--display-name",
        action="append",
        help="多语言显示名（如 zh-CN=网页搜索），可重复",
    )
    sign.add_argument(
        "--summary",
        action="append",
        help="多语言一句话简介（如 zh-CN=…），可重复",
    )
    sign.add_argument("--uses", action="append", help="声明依赖的技能库/插件标识，可重复")
    sign.add_argument(
        "--revoke",
        action="append",
        help="追加吊销记录（plugin_id:version[:sha256[:reason]]），可重复",
    )
    sign.set_defaults(handler=_dispatch)

    verify = actions.add_parser("verify", help="离线校验插件归档签名与静态硬门禁")
    verify.add_argument("archive", help="待验签的 .zip 归档路径")
    verify.add_argument("--signature", help="签名 .sig.json 路径（缺省取同前缀 .sig.json）")
    verify.add_argument(
        "--public-key",
        action="append",
        help="信任的官方根公钥（ed25519:… 文本或文件路径），可重复",
    )
    verify.add_argument("--index", help="可选：同时验签静态市场 index.json")
    verify.set_defaults(handler=_dispatch)
