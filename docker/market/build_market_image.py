"""构建玄圃静态插件市场镜像：签名插件包、生成 ``index.json``、离线验签并打成 Docker 镜像。

特点：
- 签名私钥严格保留在宿主机指定路径，绝不进入 Docker 构建上下文；
- 归档路径按 ``/v1/archives/<plugin_id>/<version>.zip`` 摆放，与 ``index.json`` 的
  ``download_url`` 逐字节一致；
- 构建镜像前自动对每个归档与 ``index.json`` 执行离线严格验签，验签不通过立即中止。
"""

from __future__ import annotations

import argparse
import json
import shutil
import subprocess
import sys
import tempfile
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from collections.abc import Sequence

REPO_ROOT = Path(__file__).resolve().parents[2]
MARKET_DIR = Path(__file__).resolve().parent

DEFAULT_PLUGINS: tuple[str, ...] = (
    "examples/stage-skin-demo",
    "examples/shared-reader",
    "examples/doc-analyst",
    "examples/office-assistant",
)
"""默认打进测试/演示市场镜像的样例插件目录（均过静态硬门禁）。"""


def _ensure_repo_on_path() -> None:
    """保证以独立脚本方式运行时可以导入仓库内的 ``cli`` 与 ``server`` 模块。"""
    root = str(REPO_ROOT)
    if root not in sys.path:
        sys.path.insert(0, root)


def _ensure_keypair(
    key_path: Path, pub_path: Path, *, keygen_if_missing: bool
) -> tuple[bytes, str]:
    """读取签名私钥；若开启 ``keygen_if_missing`` 且私钥不存在则先生成（0600）并写出公钥。"""
    _ensure_repo_on_path()
    from cli.commands.plugin_sign import PRIV_KEY_PREFIX, read_private_key_file
    from server.kernel.federation.wire import generate_private_key, public_key_of

    if not key_path.is_file():
        if not keygen_if_missing:
            raise SystemExit(f"找不到市场签名私钥：{key_path}（可加 --keygen-if-missing 自动生成）")
        import base64
        import os

        raw = generate_private_key()
        b64 = base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")
        key_path.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(key_path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        try:
            os.write(fd, f"{PRIV_KEY_PREFIX}{b64}\n".encode())
        finally:
            os.close(fd)
        os.chmod(key_path, 0o600)
    private_raw = read_private_key_file(key_path)
    pub_text = public_key_of(private_raw)
    pub_path.parent.mkdir(parents=True, exist_ok=True)
    pub_path.write_text(f"{pub_text}\n", encoding="utf-8")
    return private_raw, pub_text


def _build_entry(
    *,
    source: Path,
    private_raw: bytes,
    archives_dir: Path,
    base_url: str,
    now: datetime,
) -> tuple[dict[str, Any], Path, bytes]:
    """扫描、打包并签名单个插件，落盘到 ``archives/<id>/<version>.zip`` 与 ``.sig.json``。"""
    _ensure_repo_on_path()
    from cli.commands.plugin_sign import pack_plugin_dir
    from server.kernel.plugins.market_v3.crypto import signature_to_dict
    from server.kernel.plugins.market_v3.deps_resolver import extract_uses
    from server.kernel.plugins.market_v3.scanner import scan_archive
    from server.kernel.plugins.trust import sign_archive

    archive_bytes = pack_plugin_dir(source) if source.is_dir() else source.read_bytes()
    scanned = scan_archive(archive_bytes)
    manifest = scanned.manifest
    sig = sign_archive(
        private_raw,
        archive_bytes=archive_bytes,
        manifest_raw=scanned.manifest_raw,
        signed_at=now,
        issuer="lumorax_market",
    )
    zip_out = archives_dir / manifest.id / f"{manifest.version}.zip"
    zip_out.parent.mkdir(parents=True, exist_ok=True)
    zip_out.write_bytes(archive_bytes)
    sig_dict = signature_to_dict(sig)
    zip_out.with_suffix(".sig.json").write_text(
        json.dumps(sig_dict, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    display_name = (
        dict(manifest.display_name)
        if isinstance(manifest.display_name, dict)
        else {"zh-CN": manifest.display_name or manifest.id}
    )
    summary = {"zh-CN": manifest.description} if manifest.description else {"zh-CN": manifest.id}
    entry: dict[str, Any] = {
        "plugin_id": manifest.id,
        "version": manifest.version,
        "kind": manifest.kind,
        "isolation": manifest.isolation,
        "display_name": display_name,
        "summary": summary,
        "permissions": manifest.permissions.model_dump(mode="json", by_alias=True),
        "uses": list(dict.fromkeys(extract_uses(manifest))),
        "eval_score": sig.eval_score,
        "download_url": f"{base_url.rstrip('/')}/{manifest.id}/{manifest.version}.zip",
        "archive_sha256": sig.archive_sha256,
        "signature": sig_dict,
    }
    return entry, zip_out, archive_bytes


def prepare_market_context(
    context_dir: Path,
    *,
    private_raw: bytes,
    public_key: str,
    base_url: str,
    plugin_sources: Sequence[Path],
) -> dict[str, Any]:
    """在隔离目录生成 ``Dockerfile``、``nginx.conf`` 与已验签的 ``site/v1/...``，返回索引对象。"""
    _ensure_repo_on_path()
    from server.kernel.plugins.market_v3.crypto import (
        INDEX_SCHEMA_VERSION,
        sign_index_document,
        signature_from_dict,
        verify_archive_strict,
        verify_index_document,
    )

    if not base_url.startswith("https://"):
        raise ValueError(f"市场归档基址必须是 https://：{base_url!r}")
    if not plugin_sources:
        raise ValueError("至少需要一个插件源目录或归档")

    site_v1 = context_dir / "site" / "v1"
    archives_dir = site_v1 / "archives"
    archives_dir.mkdir(parents=True, exist_ok=True)
    now = datetime.now(UTC)

    entries: list[dict[str, Any]] = []
    built: list[tuple[dict[str, Any], bytes]] = []
    for source in plugin_sources:
        entry, _, archive_bytes = _build_entry(
            source=source,
            private_raw=private_raw,
            archives_dir=archives_dir,
            base_url=base_url,
            now=now,
        )
        entries.append(entry)
        built.append((entry, archive_bytes))

    entries.sort(key=lambda item: (str(item["plugin_id"]), str(item["version"])))
    body = {
        "schema_version": INDEX_SCHEMA_VERSION,
        "generated_at": now.isoformat(),
        "plugins": entries,
        "revoked": [],
    }
    signed_index = sign_index_document(private_raw, body, signed_at=now)
    (site_v1 / "index.json").write_text(
        json.dumps(signed_index, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )

    # 离线自检：确保每个归档与 index.json 都严格通过官方验签
    verify_index_document(signed_index, official_keys=(public_key,))
    for entry, archive_bytes in built:
        verify_archive_strict(
            archive_bytes,
            signature=signature_from_dict(entry["signature"]),
            official_keys=(public_key,),
        )

    shutil.copy2(MARKET_DIR / "Dockerfile", context_dir / "Dockerfile")
    shutil.copy2(MARKET_DIR / "nginx.conf", context_dir / "nginx.conf")
    return signed_index


def _resolve_base_url(base_url: str | None, market_domain: str | None) -> str:
    """优先使用显式 ``--base-url``，否则由 ``--market-domain`` 拼出标准 ``/v1/archives`` 地址。"""
    if base_url:
        return base_url.rstrip("/")
    if market_domain:
        domain = market_domain.strip().removeprefix("https://").removeprefix("http://").rstrip("/")
        return f"https://{domain}/v1/archives"
    raise SystemExit("需要 --base-url 或 --market-domain（例如 market.example.com）")


def _parse_args(argv: Sequence[str] | None) -> argparse.Namespace:
    """解析命令行参数。"""
    parser = argparse.ArgumentParser(description="签名插件并构建玄圃静态市场 Docker 镜像")
    parser.add_argument("--image", required=True, help="市场镜像仓库名（不含 tag）")
    parser.add_argument("--version", required=True, help="镜像 tag")
    parser.add_argument("--key", required=True, help="Ed25519 签名私钥路径（留在宿主，不进镜像）")
    parser.add_argument("--public-out", help="写出官方公钥路径（默认取私钥同路径加 .pub）")
    parser.add_argument("--keygen-if-missing", action="store_true", help="私钥不存在时自动生成")
    parser.add_argument("--market-domain", help="市场域名（自动拼 https://<域名>/v1/archives）")
    parser.add_argument("--base-url", help="归档下载基址（覆盖 --market-domain）")
    parser.add_argument("--plugin", action="append", help="待签名打包的插件目录或 .zip，可重复")
    parser.add_argument("--platform", default="linux/amd64", help="Docker 目标平台")
    parser.add_argument("--push", action="store_true", help="构建后推送至镜像仓库")
    return parser.parse_args(argv)


def main(argv: Sequence[str] | None = None) -> int:
    """准备签名站点上下文并调用 ``docker buildx build`` 生成市场镜像。"""
    args = _parse_args(argv)
    base_url = _resolve_base_url(args.base_url, args.market_domain)
    key_path = Path(args.key).resolve()
    pub_path = Path(args.public_out).resolve() if args.public_out else key_path.with_suffix(".pub")
    private_raw, pub_text = _ensure_keypair(
        key_path, pub_path, keygen_if_missing=bool(args.keygen_if_missing)
    )
    sources = [
        (REPO_ROOT / p if not Path(p).is_absolute() else Path(p)).resolve()
        for p in (args.plugin or DEFAULT_PLUGINS)
    ]
    tag = f"{args.image}:{args.version}"
    with tempfile.TemporaryDirectory(prefix="xuanpu-market-") as td:
        context_dir = Path(td)
        index_doc = prepare_market_context(
            context_dir,
            private_raw=private_raw,
            public_key=pub_text,
            base_url=base_url,
            plugin_sources=sources,
        )
        docker_bin = shutil.which("docker")
        if docker_bin is None:
            raise SystemExit("找不到 docker 命令，请先安装并启动 Docker")
        subprocess.run(  # noqa: S603 —— 参数全部来自受控 CLI 与临时目录
            [
                docker_bin,
                "buildx",
                "build",
                "--platform",
                args.platform,
                "--file",
                str(context_dir / "Dockerfile"),
                "--tag",
                tag,
                "--output",
                "type=docker",
                str(context_dir),
            ],
            check=True,
        )
        if args.push:
            subprocess.run([docker_bin, "push", tag], check=True)  # noqa: S603
    print(f"市场镜像已就绪：{tag}（含 {len(index_doc['plugins'])} 个已签名插件）")
    print(f"官方市场公钥（写入 v3.market.official_public_keys）：{pub_text}")
    print(f"公钥文件：{pub_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
