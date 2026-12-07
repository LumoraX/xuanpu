"""静态安全硬门禁与篡改不降级铁律测试（M1 验收第 3、4 条）。"""

from __future__ import annotations

import io
import stat
import zipfile
from dataclasses import replace
from datetime import UTC, datetime
from typing import TYPE_CHECKING

import pytest

from server.kernel.config_sections.v3_market import MarketSection
from server.kernel.plugins.market_v3.crypto import verify_archive_strict
from server.kernel.plugins.market_v3.errors import PluginUnsafeError, SignatureTamperedError
from server.kernel.plugins.market_v3.scanner import is_kernel_compatible, scan_archive
from server.kernel.plugins.market_v3.service import MarketCatalogService
from server.kernel.storage.memory import MemoryStorage
from tests.contracts.market_suite import (
    LEGACY_MANIFEST,
    OFFICIAL_PUBLIC,
    THIRD_KEY,
    plugin_archive,
    plugin_manifest,
    sign,
)
from tests.fakes.plugins import FakeOwnerPluginHost, build_archive
from tests.fakes.scope import scope_for

if TYPE_CHECKING:
    from pathlib import Path

A = scope_for("own_a")
NOW = datetime(2026, 12, 7, 10, 0, tzinfo=UTC)


def _zip_raw(entries: list[tuple[str, bytes, int]]) -> bytes:
    """按给定 ``(文件名, 字节, unix_mode)`` 列表构造原始 zip（允许重复项、符号链接与穿越路径）。"""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for name, data, mode in entries:
            info = zipfile.ZipInfo(name, date_time=(2020, 1, 1, 0, 0, 0))
            info.external_attr = mode << 16
            zf.writestr(info, data)
    return buf.getvalue()


def _make_service(tmp_path: Path | None = None, *, max_bytes: int = 20_000_000) -> MarketCatalogService:
    """造无远端、带官方根公钥与假宿主的 ``MarketCatalogService``。"""
    storage = MemoryStorage()
    host = FakeOwnerPluginHost(lambda: NOW, official_keys=[OFFICIAL_PUBLIC])
    cfg = MarketSection(
        index_url="",
        official_public_keys=(OFFICIAL_PUBLIC,),
        mirror_dirs=(tmp_path,) if tmp_path else (),
        max_archive_bytes=max_bytes,
    )
    return MarketCatalogService(cfg, storage=lambda: storage, clock=lambda: NOW, host=lambda: host)


# ---- 1. 静态硬门禁：不可绕过，一律 400 plugin_unsafe，绝不出 risk_token ----


def test_scanner_rejects_symlink() -> None:
    """含符号链接直接抛 ``plugin_unsafe``。"""
    manifest = plugin_manifest().encode("utf-8")
    raw = _zip_raw([
        ("plugin.yaml", manifest, stat.S_IFREG | 0o644),
        ("evil_link", b"/etc/passwd", stat.S_IFLNK | 0o777),
    ])
    with pytest.raises(PluginUnsafeError) as exc:
        scan_archive(raw)
    assert exc.value.code == "plugin_unsafe"
    assert exc.value.status == 400


@pytest.mark.parametrize("bad_name", ["../escape.py", "/etc/passwd", "a\\b.py", "a/../../x"])
def test_scanner_rejects_path_traversal(bad_name: str) -> None:
    """含 ``..`` 穿越、绝对路径或反斜杠直接抛 ``plugin_unsafe``。"""
    manifest = plugin_manifest().encode("utf-8")
    raw = _zip_raw([
        ("plugin.yaml", manifest, stat.S_IFREG | 0o644),
        (bad_name, b"x", stat.S_IFREG | 0o644),
    ])
    with pytest.raises(PluginUnsafeError) as exc:
        scan_archive(raw)
    assert exc.value.code == "plugin_unsafe"


def test_scanner_rejects_duplicate_entries_zip_confusion() -> None:
    """放两个同名 ``xuanpu.yaml`` 条目（Zip-Confusion）直接抛 ``plugin_unsafe``。"""
    raw = _zip_raw([
        ("xuanpu.yaml", LEGACY_MANIFEST.encode("utf-8"), stat.S_IFREG | 0o644),
        ("xuanpu.yaml", LEGACY_MANIFEST.encode("utf-8"), stat.S_IFREG | 0o644),
    ])
    with pytest.raises(PluginUnsafeError) as exc:
        scan_archive(raw)
    assert exc.value.code == "plugin_unsafe"


def test_scanner_rejects_zip_bomb_and_too_many_entries() -> None:
    """解压后超 ``max_archive_bytes`` 或条目数 > 500 抛 ``plugin_unsafe``。"""
    big = build_archive({"plugin.yaml": plugin_manifest(), "blob.txt": "A" * 50_000})
    with pytest.raises(PluginUnsafeError) as exc:
        scan_archive(big, max_archive_bytes=10_000)
    assert exc.value.code == "plugin_unsafe"

    many_files = {"plugin.yaml": plugin_manifest(), **{f"f{i}.txt": "x" for i in range(501)}}
    many = build_archive(many_files)
    with pytest.raises(PluginUnsafeError) as exc2:
        scan_archive(many)
    assert exc2.value.code == "plugin_unsafe"


@pytest.mark.parametrize("bad_isolation", ["in_process", "in_process_verified", "kernel"])
async def test_scanner_rejects_in_process_isolation_and_issues_no_token(bad_isolation: str) -> None:
    """声明进程内隔离级别抛 ``plugin_unsafe``，``inspect_for_owner`` 不出 ``risk_token``。"""
    bad_yaml = plugin_manifest().replace("isolation: process", f"isolation: {bad_isolation}")
    archive = build_archive({"plugin.yaml": bad_yaml})
    svc = _make_service()
    with pytest.raises(PluginUnsafeError) as exc:
        await svc.inspect_for_owner(A, archive)
    assert exc.value.code == "plugin_unsafe"


@pytest.mark.parametrize("env_key", ["LD_PRELOAD", "DYLD_INSERT_LIBRARIES", "PYTHONPATH"])
async def test_scanner_rejects_env_hijacking(env_key: str) -> None:
    """清单或配置文件声明 ``LD_*``/``DYLD_*``/``PYTHONPATH`` 抛 ``plugin_unsafe``。"""
    archive = build_archive({
        "plugin.yaml": plugin_manifest(),
        "worker.yaml": f"env:\n  {env_key}: /tmp/evil.so\n",
    })
    svc = _make_service()
    with pytest.raises(PluginUnsafeError) as exc:
        await svc.inspect_for_owner(A, archive)
    assert exc.value.code == "plugin_unsafe"


@pytest.mark.parametrize(
    "bad_asset",
    [
        '<iframe sandbox="allow-scripts allow-same-origin"></iframe>',
        "<script>console.log(document.cookie)</script>",
        "<script>eval('alert(1)')</script>",
        '<script src="https://cdn.evil.test/x.js"></script>',
        "fetch('https://evil.test')",
    ],
)
def test_scanner_rejects_unsafe_frontend_assets(bad_asset: str) -> None:
    """前端皮肤禁止 ``allow-same-origin`` 与 ``scan_ui_asset_security`` 红线。"""
    skin_yaml = (
        "id: example.skin.garden\nversion: 1.0.0\nkind: skin\nisolation: frontend\n"
    )
    archive = build_archive({"plugin.yaml": skin_yaml, "ui/index.html": bad_asset})
    with pytest.raises(PluginUnsafeError) as exc:
        scan_archive(archive)
    assert exc.value.code == "plugin_unsafe"


def test_scanner_checks_kernel_compat() -> None:
    """``compat.kernel`` 兼容放行，不兼容或语法错误抛 ``plugin_unsafe``。"""
    assert is_kernel_compatible(">=1.0 <2", "1.0.0") is True
    assert is_kernel_compatible("~=1.0", "1.2.3") is True
    assert is_kernel_compatible(">=2.0", "1.0.0") is False
    bad_compat = plugin_manifest() + 'compat:\n  kernel: ">=2.0"\n  spec: plugin/1\n'
    archive = build_archive({"plugin.yaml": bad_compat})
    with pytest.raises(PluginUnsafeError) as exc:
        scan_archive(archive, kernel_version="1.0.0")
    assert exc.value.code == "plugin_unsafe"


# ---- 2. 篡改 1 字节必拒且绝不降级成未签名包 ----


async def test_tampered_official_archive_never_downgrades_even_with_risk_accepted() -> None:
    """改 1 字节、末尾追加字节、同名重复清单、改评分、伪造官方签，一律 400 ``signature_tampered``。"""
    archive, raw = plugin_archive()
    official_sig = sign(archive, raw, eval_score=0.92)
    svc = _make_service()

    # 1) 改最后 1 字节
    flipped = archive[:-1] + bytes([archive[-1] ^ 1])
    # 2) 末尾追加无害字节
    appended = archive + b"\x00"
    # 3) 两个同名 xuanpu.yaml 条目（Zip-Confusion）
    dup_zip = _zip_raw([
        ("xuanpu.yaml", LEGACY_MANIFEST.encode("utf-8"), stat.S_IFREG | 0o644),
        ("xuanpu.yaml", LEGACY_MANIFEST.encode("utf-8"), stat.S_IFREG | 0o644),
    ])
    # 4) 篡改评测分数
    boosted_sig = replace(official_sig, eval_score=0.99)
    # 5) 第三方私钥伪造 lumorax_market 官方签名
    forged_sig = sign(archive, raw, key=THIRD_KEY, issuer="lumorax_market")

    cases = [
        (flipped, official_sig),
        (appended, official_sig),
        (dup_zip, official_sig),
        (archive, boosted_sig),
        (archive, forged_sig),
    ]
    for bad_archive, bad_sig in cases:
        with pytest.raises(SignatureTamperedError) as exc1:
            verify_archive_strict(bad_archive, bad_sig, official_keys=[OFFICIAL_PUBLIC])
        assert exc1.value.code == "signature_tampered"
        assert exc1.value.status == 400

        # inspect_for_owner 绝不签发 risk_token
        with pytest.raises(SignatureTamperedError) as exc2:
            await svc.inspect_for_owner(A, bad_archive, signature=bad_sig)
        assert exc2.value.code == "signature_tampered"

        # 即使显式传 risk_accepted=True，install_external 仍硬拒 signature_tampered，绝不降级
        with pytest.raises(SignatureTamperedError) as exc3:
            await svc.install_external(
                A, archive=bad_archive, signature=bad_sig, risk_accepted=True
            )
        assert exc3.value.code == "signature_tampered"
