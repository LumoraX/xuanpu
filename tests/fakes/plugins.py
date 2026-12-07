"""插件市场、按主人插件宿主与沙盒测试的假实现（W4-0 契约稿第 7 节）。

- ``FakeMarketCatalog``：内存里的官方市场；上架时就验签（只收官方根公钥签的），预检按归档摘要认
  是不是上架过的官方版本；
- ``FakeOwnerPluginHost``：每位主人一张已装插件表、一块插件命名空间数据，互不相通；验签用真
  Ed25519（``server.kernel.plugins.trust``）；
- ``FakeSandboxTestRunner``：不真跑 pytest，静态数 ``test_*.py`` 里的 ``test_`` 函数，函数体里有
  ``assert False`` 的算失败。

``build_archive`` 造确定性的插件归档（zip），供套件与测试共用。
"""

from __future__ import annotations

import ast
import io
import zipfile
from dataclasses import dataclass, field, replace
from typing import TYPE_CHECKING, Any

import anyio.to_thread
from ulid import ULID

from server.kernel.errors import ConflictError, NotFoundError, PackageInvalidError
from server.kernel.plugins.ports import (
    InstalledPlugin,
    MarketListing,
    PluginRiskNotAccepted,
    PluginSignatureInvalid,
    SandboxTestResult,
)
from server.kernel.plugins.trust import (
    install_risk_report,
    signed_by_official,
    verify_archive_signature,
)
from spec.errors import SpecError
from spec.manifest import version_key
from spec.plugin import read_plugin_manifest
from spec.signing import sha256_hex

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping, Sequence
    from datetime import datetime
    from pathlib import Path

    from server.kernel.plugins.ports import (
        InstallRiskReport,
        PluginSource,
        UninstallDataAction,
    )
    from server.kernel.scope import Scope
    from spec.plugin import PluginKind, PluginManifestV1
    from spec.signing import ArchiveSignature

_FIXED_TIME = (2020, 1, 1, 0, 0, 0)


def build_archive(files: Mapping[str, str]) -> bytes:
    """按「包内路径 → 文本」造一个确定性的 zip 归档（路径排序、固定时间戳）。"""
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        for name in sorted(files):
            info = zipfile.ZipInfo(name, date_time=_FIXED_TIME)
            info.compress_type = zipfile.ZIP_DEFLATED
            archive.writestr(info, files[name].encode("utf-8"))
    return buffer.getvalue()


def read_manifest(archive: bytes) -> tuple[PluginManifestV1, bytes]:
    """读归档里的清单；归档或清单不合规范抛 ``PackageInvalidError``。"""
    try:
        return read_plugin_manifest(archive)
    except SpecError as exc:
        raise PackageInvalidError(f"插件包不合规范：{exc}") from exc


@dataclass(frozen=True)
class OfficialRelease:
    """官方市场上架的一个版本：归档、官方签名与给人看的名字、说明。"""

    archive: bytes
    signature: ArchiveSignature
    display_name: dict[str, str]
    summary: dict[str, str]


def _matches(listing: MarketListing, query: str) -> bool:
    """关键词（不分大小写）出现在插件标识、名字或说明里。"""
    needle = query.strip().lower()
    haystack = [listing.plugin_id, *listing.display_name.values(), *listing.summary.values()]
    return not needle or any(needle in text.lower() for text in haystack)


class FakeMarketCatalog:
    """内存版 ``MarketCatalogPort``。"""

    def __init__(self, *, official_keys: Sequence[str],
                 releases: Sequence[OfficialRelease] = ()) -> None:
        """记下官方根公钥并上架给的版本。"""
        self._official_keys = tuple(official_keys)
        self._releases: dict[tuple[str, str], tuple[OfficialRelease, MarketListing]] = {}
        for release in releases:
            self.publish(release)

    def publish(self, release: OfficialRelease) -> MarketListing:
        """上架一个版本；不是官方根公钥签的、或签名验不过抛 ``PluginSignatureInvalid``。"""
        manifest, raw = read_manifest(release.archive)
        if not signed_by_official(release.signature, release.archive, raw,
                                  official_keys=self._official_keys):
            raise PluginSignatureInvalid(f"{manifest.id} {manifest.version} 不是官方签名")
        listing = MarketListing(
            plugin_id=manifest.id, version=manifest.version, kind=manifest.kind,
            isolation=manifest.isolation, display_name=dict(release.display_name),
            summary=dict(release.summary), permissions=manifest.permissions,
            eval_score=release.signature.eval_score, signed_by_official=True,
            download_url=f"https://market.lumorax.ai/v1/archives/{manifest.id}/{manifest.version}.zip",
            archive_sha256=release.signature.archive_sha256)
        self._releases[(manifest.id, manifest.version)] = (release, listing)
        return listing

    def _latest(self) -> list[MarketListing]:
        """每个插件只留最新版本，按插件标识排序。"""
        latest: dict[str, MarketListing] = {}
        for _, listing in self._releases.values():
            known = latest.get(listing.plugin_id)
            if known is None or version_key(listing.version) > version_key(known.version):
                latest[listing.plugin_id] = listing
        return [latest[key] for key in sorted(latest)]

    async def search(self, scope: Scope, *, kind: PluginKind | None = None,
                     query: str = "", locale: str = "zh-CN") -> list[MarketListing]:
        """按种类与关键词搜；每个插件交最新版本。"""
        return [item for item in self._latest()
                if (kind is None or item.kind == kind) and _matches(item, query)]

    async def inspect_archive(self, archive: bytes) -> tuple[PluginManifestV1, InstallRiskReport]:
        """读清单；归档摘要与上架过的官方版本一致才算官方。"""
        manifest, _ = read_manifest(archive)
        known = self._releases.get((manifest.id, manifest.version))
        official = known is not None and known[1].archive_sha256 == sha256_hex(archive)
        return manifest, install_risk_report(manifest, official=official)

    async def fetch_official(self, plugin_id: str, *,
                             version: str | None = None) -> tuple[bytes, ArchiveSignature]:
        """拉官方归档与签名；``version`` 缺省取最新。"""
        if version is None:
            latest = {item.plugin_id: item.version for item in self._latest()}
            version = latest.get(plugin_id)
        found = self._releases.get((plugin_id, version or ""))
        if found is None:
            raise NotFoundError(f"官方市场里没有 {plugin_id} {version or ''}".strip())
        return found[0].archive, found[0].signature


@dataclass
class _Installed:
    """一个装着的插件，连同回退要用的上一版。"""

    record: InstalledPlugin
    previous: InstalledPlugin | None = None


@dataclass
class _OwnerPlugins:
    """一位主人的插件表与插件命名空间数据。"""

    installed: dict[str, _Installed] = field(default_factory=dict)
    data: dict[str, dict[str, Any]] = field(default_factory=dict)
    exports: dict[str, dict[str, Any]] = field(default_factory=dict)


class FakeOwnerPluginHost:
    """内存版 ``OwnerPluginHost``：按主人分表，验签用真 Ed25519。"""

    def __init__(self, clock: Callable[[], datetime], *, official_keys: Sequence[str]) -> None:
        """``clock`` 给安装时间；``official_keys`` 是官方根公钥。"""
        self._clock = clock
        self._official_keys = tuple(official_keys)
        self._owners: dict[str, _OwnerPlugins] = {}

    def _of(self, scope: Scope) -> _OwnerPlugins:
        """本主人的那一份（按 ``owner_id`` 分）。"""
        return self._owners.setdefault(str(scope.owner_id), _OwnerPlugins())

    def _get(self, scope: Scope, plugin_id: str) -> _Installed:
        """本主人装着的这个插件；没装抛 ``NotFoundError``。"""
        found = self._of(scope).installed.get(plugin_id)
        if found is None:
            raise NotFoundError(f"没有装插件 {plugin_id}")
        return found

    def put_data(self, scope: Scope, plugin_id: str, items: Mapping[str, Any]) -> None:
        """往本主人这个插件的命名空间里写数据（测试布置用）。"""
        self._of(scope).data.setdefault(plugin_id, {}).update(items)

    def read_data(self, scope: Scope, plugin_id: str) -> dict[str, Any]:
        """读本主人这个插件的命名空间数据。"""
        return dict(self._of(scope).data.get(plugin_id, {}))

    def exported(self, scope: Scope, export_ref: str) -> dict[str, Any]:
        """读一份导出件；没有抛 ``NotFoundError``。"""
        found = self._of(scope).exports.get(export_ref)
        if found is None:
            raise NotFoundError(f"没有导出件 {export_ref}")
        return dict(found)

    async def list_installed(self, scope: Scope, *,
                             kind: PluginKind | None = None) -> list[InstalledPlugin]:
        """本主人装着的插件，按标识排序。"""
        mine = self._of(scope).installed
        return [mine[key].record for key in sorted(mine)
                if kind is None or mine[key].record.kind == kind]

    def _source(self, archive: bytes, raw: bytes, signature: ArchiveSignature | None, *,
                risk_accepted: bool) -> PluginSource:
        """验签定来源：签名验不过拒；官方签名即官方；其余要主人确认过风险。"""
        if signature is not None and not verify_archive_signature(
                signature, archive, raw, official_keys=self._official_keys):
            raise PluginSignatureInvalid("插件包的签名验不过")
        if signed_by_official(signature, archive, raw, official_keys=self._official_keys):
            return "official_market"
        if not risk_accepted:
            raise PluginRiskNotAccepted("这个包不是官方市场签名的，要主人先确认风险")
        return "external_confirmed"

    async def install(self, scope: Scope, archive: bytes, *,
                      signature: ArchiveSignature | None,
                      risk_accepted: bool = False) -> InstalledPlugin:
        """验签并安装；同插件装新版本时旧版本留作回退。"""
        manifest, raw = read_manifest(archive)
        source = self._source(archive, raw, signature, risk_accepted=risk_accepted)
        mine = self._of(scope).installed
        old = mine.get(manifest.id)
        if old is not None and old.record.version == manifest.version:
            raise ConflictError(f"{manifest.id} {manifest.version} 已经装着")
        record = InstalledPlugin(
            plugin_id=manifest.id, version=manifest.version, kind=manifest.kind,
            isolation=manifest.isolation, enabled=True, source=source,
            granted_permissions=manifest.permissions, installed_at=self._clock(),
            previous_version=old.record.version if old else None)
        mine[manifest.id] = _Installed(record, old.record if old else None)
        return record

    async def set_enabled(self, scope: Scope, plugin_id: str, *, enabled: bool) -> InstalledPlugin:
        """开或关。"""
        found = self._get(scope, plugin_id)
        found.record = replace(found.record, enabled=enabled)
        return found.record

    async def rollback_plugin(self, scope: Scope, plugin_id: str) -> InstalledPlugin:
        """退回上一版；没有上一版抛 ``ConflictError``。"""
        found = self._get(scope, plugin_id)
        if found.previous is None:
            raise ConflictError(f"{plugin_id} 没有上一版可退")
        found.record = replace(found.previous, previous_version=None,
                               enabled=found.record.enabled)
        found.previous = None
        return found.record

    async def uninstall(self, scope: Scope, plugin_id: str, *,
                        data_action: UninstallDataAction) -> dict[str, Any]:
        """卸载并处置数据：保留、导出后删、删净。"""
        self._get(scope, plugin_id)
        mine = self._of(scope)
        del mine.installed[plugin_id]
        items = mine.data.get(plugin_id, {})
        export_ref: str | None = None
        if data_action == "export":
            export_ref = f"exp_{ULID()}"
            mine.exports[export_ref] = dict(items)
        if data_action != "keep":
            mine.data.pop(plugin_id, None)
        return {"plugin_id": plugin_id, "data_action": data_action, "data_items": len(items),
                "export_ref": export_ref}


def _count_tests(source: str) -> tuple[int, int]:
    """一份测试源码里 ``test_`` 函数的条数，与其中写了 ``assert False`` 的条数。"""
    total = failed = 0
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef) and node.name.startswith(
                "test_"):
            total += 1
            failed += any(isinstance(inner, ast.Assert) and isinstance(inner.test, ast.Constant)
                          and inner.test.value is False for inner in ast.walk(node))
    return total, failed


def static_test_result(files: Mapping[str, str]) -> SandboxTestResult:
    """按「包内路径 → 文本」静态数测试：只看文件名形如 ``test_*.py`` 的；0 条判不通过。"""
    total = failed = 0
    for name in sorted(files):
        base = name.rsplit("/", 1)[-1]
        if base.startswith("test_") and base.endswith(".py"):
            counted = _count_tests(files[name])
            total, failed = total + counted[0], failed + counted[1]
    summary = f"{total} 条测试，{failed} 条失败" if total else "没有收集到测试"
    return SandboxTestResult(passed=total > 0 and failed == 0, total=total, failed=failed,
                             duration_ms=0, summary=summary[:400])


def _read_tests(package_dir: Path) -> dict[str, str]:
    """读 ``package_dir`` 下全部 ``test_*.py``（同步读盘，放在线程里跑）。"""
    return {path.relative_to(package_dir).as_posix(): path.read_text(encoding="utf-8")
            for path in sorted(package_dir.rglob("test_*.py"))}


class FakeSandboxTestRunner:
    """静态数测试的 ``SandboxTestRunner``：不执行任何代码。"""

    async def run_pytest(self, scope: Scope, package_dir: Path, *,
                         timeout_seconds: int = 30) -> SandboxTestResult:
        """数 ``package_dir`` 下全部 ``test_*.py``；0 条测试判不通过。"""
        return static_test_result(await anyio.to_thread.run_sync(_read_tests, package_dir))


__all__ = [
    "FakeMarketCatalog",
    "FakeOwnerPluginHost",
    "FakeSandboxTestRunner",
    "OfficialRelease",
    "build_archive",
    "read_manifest",
    "static_test_result",
]
