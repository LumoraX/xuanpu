"""官方市场与归档签名的契约套件（W4-0 契约稿第 7、11 节）。

假实现在 W4-0 跑，M1 的真实现继承同一个类再跑一遍。

用法：继承 ``MarketAndSigningContract``，实现钩子 ``make_market(*, official_keys, releases)``：交回
``MarketCatalogPort``，``official_keys`` 是官方根公钥（``MarketSection.official_public_keys``），
``releases`` 是已经上架的官方版本（真实现可写进 ``mirror_dirs`` 的离线签名包）。

签名本身的断言（改 1 字节验不过、自称官方却不是官方钥匙签的验不过）跑的是
``server.kernel.plugins.trust`` 的纯函数，各实现共用。本模块不以 ``test_`` 开头、基类不以 ``Test``
开头，pytest 不会单独收集它。
"""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime
from typing import TYPE_CHECKING

import pytest

from server.kernel.errors import NotFoundError, PackageInvalidError
from server.kernel.federation.wire import public_key_of
from server.kernel.plugins.ports import NOT_FROM_OFFICIAL_MARKET
from server.kernel.plugins.trust import sign_archive, signed_by_official, verify_archive_signature
from spec.signing import sha256_hex
from tests.fakes.plugins import OfficialRelease, build_archive
from tests.fakes.scope import scope_for

if TYPE_CHECKING:
    from collections.abc import Sequence

    from server.kernel.plugins.ports import MarketCatalogPort
    from spec.signing import ArchiveSignature, SignatureIssuer

A = scope_for("own_a")
OFFICIAL_KEY = bytes(range(32))
"""官方根私钥（测试用的固定种子）。"""
THIRD_KEY = bytes(range(32, 64))
"""第三方私钥。"""
OFFICIAL_PUBLIC = public_key_of(OFFICIAL_KEY)
SIGNED_AT = datetime(2026, 12, 7, 9, tzinfo=UTC)
SEARCH_ID = "example.search.web"
DOCS_ID = "example.artisan.docs"

LEGACY_MANIFEST = """\
apiVersion: xuanpu/v1
kind: Package
metadata:
  name: support-desk
  version: 1.0.0
spec:
  skills:
    entries: [triage]
"""


def plugin_manifest(plugin_id: str = SEARCH_ID, version: str = "1.0.0", *,
                    kind: str = "connection", network: Sequence[str] = ("api.search.example.com",),
                    name: str = "网页搜索") -> str:
    """一份 ``plugin/1`` 清单的 YAML。"""
    hosts = ", ".join(network)
    extra = "artisan: {accepts: [text], produces: [md]}\n" if kind == "artisan" else ""
    return (f"id: {plugin_id}\nversion: {version}\nkind: {kind}\nisolation: process\n"
            f"displayName: {name}\npermissions:\n  network: [{hosts}]\n"
            f"  memory.write: [observation]\n{extra}")


def plugin_archive(plugin_id: str = SEARCH_ID, version: str = "1.0.0", *,
                   kind: str = "connection", body: str = "print('hi')\n",
                   network: Sequence[str] = ("api.search.example.com",),
                   name: str = "网页搜索") -> tuple[bytes, bytes]:
    """造一个插件归档，交回 ``(归档字节, 清单原文字节)``。"""
    manifest = plugin_manifest(plugin_id, version, kind=kind, network=network, name=name)
    return build_archive({"plugin.yaml": manifest, "worker.py": body}), manifest.encode("utf-8")


def sign(archive: bytes, raw: bytes, *, key: bytes = OFFICIAL_KEY,
         issuer: SignatureIssuer = "lumorax_market", eval_score: float | None = 0.9,
         ) -> ArchiveSignature:
    """给归档签名。"""
    return sign_archive(key, archive_bytes=archive, manifest_raw=raw, signed_at=SIGNED_AT,
                        issuer=issuer, eval_score=eval_score)


def release(plugin_id: str = SEARCH_ID, version: str = "1.0.0", *, kind: str = "connection",
            eval_score: float = 0.9, name: str = "网页搜索") -> OfficialRelease:
    """一个官方签名的上架版本。"""
    archive, raw = plugin_archive(plugin_id, version, kind=kind, name=name)
    return OfficialRelease(archive=archive, signature=sign(archive, raw, eval_score=eval_score),
                           display_name={"zh-CN": name}, summary={"zh-CN": f"{name}的说明"})


class MarketAndSigningContract:
    """``MarketCatalogPort`` 与归档签名的契约。"""

    def make_market(self, *, official_keys: Sequence[str],
                    releases: Sequence[OfficialRelease]) -> MarketCatalogPort:
        """造被测实现（见模块说明）。"""
        raise NotImplementedError

    def _market(self) -> MarketCatalogPort:
        """标准布置：搜索连接两个版本、文档匠人一个版本，都已上架。"""
        releases = [release(eval_score=0.91), release(version="1.1.0", eval_score=0.93),
                    release(DOCS_ID, kind="artisan", name="文档匠人", eval_score=0.8)]
        return self.make_market(official_keys=[OFFICIAL_PUBLIC], releases=releases)

    async def test_search_lists_latest_official_versions(self) -> None:
        """每个插件交最新版本，带官方签名、归档摘要、评测分数与逐项权限；能按种类与关键词筛。"""
        market = self._market()
        found = await market.search(A)
        assert [(item.plugin_id, item.version) for item in found] == [
            (DOCS_ID, "1.0.0"), (SEARCH_ID, "1.1.0")]
        search = found[1]
        archive, _ = plugin_archive(version="1.1.0")
        assert search.signed_by_official is True
        assert search.archive_sha256 == sha256_hex(archive)
        assert search.eval_score == pytest.approx(0.93)
        assert search.permissions.network == ("api.search.example.com",)
        assert (search.kind, search.isolation) == ("connection", "process")
        assert [item.plugin_id for item in await market.search(A, kind="artisan")] == [DOCS_ID]
        assert [item.plugin_id for item in await market.search(A, query="网页")] == [SEARCH_ID]
        assert await market.search(A, query="没有这种插件") == []

    async def test_fetch_official_verifies(self) -> None:
        """拉回来的归档与签名用官方根公钥验得过；指定旧版本拿旧的；没有的抛 ``NotFoundError``。"""
        market = self._market()
        archive, signature = await market.fetch_official(SEARCH_ID)
        _, raw = plugin_archive(version="1.1.0")
        assert verify_archive_signature(signature, archive, raw, official_keys=[OFFICIAL_PUBLIC])
        assert signed_by_official(signature, archive, raw, official_keys=[OFFICIAL_PUBLIC])
        old, old_sig = await market.fetch_official(SEARCH_ID, version="1.0.0")
        assert old == plugin_archive()[0]
        assert old_sig.eval_score == pytest.approx(0.91)
        with pytest.raises(NotFoundError):
            await market.fetch_official("example.none")
        with pytest.raises(NotFoundError):
            await market.fetch_official(SEARCH_ID, version="9.9.9")

    def test_tampering_breaks_signature(self) -> None:
        """归档或清单改 1 字节、改签名里记的评测分数，都验不过。"""
        archive, raw = plugin_archive()
        signature = sign(archive, raw)
        keys = [OFFICIAL_PUBLIC]
        assert verify_archive_signature(signature, archive, raw, official_keys=keys) is True
        flipped = archive[:-1] + bytes([archive[-1] ^ 1])
        assert verify_archive_signature(signature, flipped, raw, official_keys=keys) is False
        bent = raw.replace(b"1.0.0", b"1.0.1")
        assert verify_archive_signature(signature, archive, bent, official_keys=keys) is False
        boosted = replace(signature, eval_score=0.99)
        assert verify_archive_signature(boosted, archive, raw, official_keys=keys) is False

    def test_only_official_keys_make_official(self) -> None:
        """第三方钥匙自称官方验不过；根公钥表为空谁都不是官方；第三方自签验得过但不是官方。"""
        archive, raw = plugin_archive()
        keys = [OFFICIAL_PUBLIC]
        forged = sign(archive, raw, key=THIRD_KEY)
        assert verify_archive_signature(forged, archive, raw, official_keys=keys) is False
        genuine = sign(archive, raw)
        assert verify_archive_signature(genuine, archive, raw, official_keys=()) is False
        third = sign(archive, raw, key=THIRD_KEY, issuer="third_party", eval_score=None)
        assert verify_archive_signature(third, archive, raw, official_keys=keys) is True
        assert signed_by_official(third, archive, raw, official_keys=keys) is False
        assert signed_by_official(None, archive, raw, official_keys=keys) is False

    async def test_inspect_official_archive(self) -> None:
        """上架过的官方归档：不要求确认风险，但逐项列出权限。"""
        market = self._market()
        archive, _ = plugin_archive()
        manifest, report = await market.inspect_archive(archive)
        assert (manifest.id, manifest.version) == (SEARCH_ID, "1.0.0")
        assert (report.plugin_id, report.version) == (SEARCH_ID, "1.0.0")
        assert report.signed_by_official is True
        assert report.requires_risk_acceptance is False
        assert report.warnings == ("requests_network:api.search.example.com",
                                   "requests_memory_write:observation")

    async def test_inspect_non_official_requires_risk_acceptance(self) -> None:
        """同号但内容改过 1 字节的、没上架的，都算市场之外：要主人确认风险，第一条提醒说明来源。"""
        market = self._market()
        tampered, _ = plugin_archive(body="print('hj')\n")
        unknown, _ = plugin_archive("example.other", network=("api.other.example.com",))
        for archive in (tampered, unknown):
            _, report = await market.inspect_archive(archive)
            assert report.signed_by_official is False
            assert report.requires_risk_acceptance is True
            assert report.warnings[0] == NOT_FROM_OFFICIAL_MARKET
        legacy = build_archive({"xuanpu.yaml": LEGACY_MANIFEST, "skills/triage/SKILL.md": "x"})
        manifest, report = await market.inspect_archive(legacy)
        assert (manifest.id, manifest.kind, manifest.compat.spec) == (
            "support-desk", "package", "xuanpu/v1")
        assert report.requires_risk_acceptance is True

    async def test_inspect_rejects_invalid_archives(self) -> None:
        """不是 zip、没有清单、两份清单都在、清单不合法，都抛 ``PackageInvalidError``。"""
        market = self._market()
        manifest = plugin_manifest()
        bad = [b"not a zip", build_archive({"worker.py": "x"}),
               build_archive({"plugin.yaml": manifest, "xuanpu.yaml": LEGACY_MANIFEST}),
               build_archive({"plugin.yaml": manifest.replace("kind: connection", "kind: magic")})]
        for archive in bad:
            with pytest.raises(PackageInvalidError):
                await market.inspect_archive(archive)
