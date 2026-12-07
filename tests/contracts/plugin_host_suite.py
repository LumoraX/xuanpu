"""按主人插件宿主与沙盒测试的契约套件（W4-0 契约稿第 7、11 节）。

假实现在 W4-0 跑，M2 的真实现继承同一个类再跑一遍。

用法：继承 ``OwnerPluginHostContract``，实现钩子 ``make_host(clock, *, official_keys)``：交回
``PluginHostHarness``——宿主、沙盒测试器，与读写插件命名空间数据的两个钩子（布置与核对用）。
``clock`` 给安装时间；``official_keys`` 是官方根公钥。

布置：个人主人 ``own_a``、``own_b``；归档与签名用 ``market_suite`` 的样例。本模块不以 ``test_``
开头、基类不以 ``Test`` 开头，pytest 不会单独收集它。
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

import pytest

from server.kernel.errors import ConflictError, NotFoundError, PackageInvalidError
from server.kernel.plugins.ports import PluginRiskNotAccepted, PluginSignatureInvalid
from tests.contracts.market_suite import (
    DOCS_ID,
    OFFICIAL_PUBLIC,
    SEARCH_ID,
    THIRD_KEY,
    plugin_archive,
    sign,
)
from tests.fakes.scope import scope_for

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping, Sequence
    from pathlib import Path

    from server.kernel.plugins.ports import InstalledPlugin, OwnerPluginHost, SandboxTestRunner
    from server.kernel.scope import Scope

A = scope_for("own_a")
B = scope_for("own_b")
T0 = datetime(2026, 12, 7, 9, tzinfo=UTC)


@dataclass(frozen=True)
class PluginHostHarness:
    """被测的一套宿主：两个端口与读写插件命名空间数据的钩子。"""

    host: OwnerPluginHost
    sandbox: SandboxTestRunner
    put_data: Callable[[Scope, str, Mapping[str, Any]], None]
    read_data: Callable[[Scope, str], dict[str, Any]]


class OwnerPluginHostContract:
    """``OwnerPluginHost`` 与 ``SandboxTestRunner`` 的契约。"""

    def make_host(self, clock: Callable[[], datetime], *,
                  official_keys: Sequence[str]) -> PluginHostHarness:
        """造被测实现（见模块说明）。"""
        raise NotImplementedError

    def _harness(self) -> PluginHostHarness:
        """标准布置：钟停在 ``T0``，信官方根公钥。"""
        return self.make_host(lambda: T0, official_keys=[OFFICIAL_PUBLIC])

    async def _install_official(self, host: OwnerPluginHost, scope: Scope,
                                version: str = "1.0.0") -> InstalledPlugin:
        """装一个官方签名的搜索连接。"""
        archive, raw = plugin_archive(version=version)
        return await host.install(scope, archive, signature=sign(archive, raw))

    async def test_install_official(self) -> None:
        """官方签名直接装：来源官方、已启用、授予清单的权限；只在自己名下。"""
        h = self._harness()
        got = await self._install_official(h.host, A)
        assert (got.plugin_id, got.version, got.kind, got.isolation) == (
            SEARCH_ID, "1.0.0", "connection", "process")
        assert (got.source, got.enabled, got.previous_version) == ("official_market", True, None)
        assert got.granted_permissions.network == ("api.search.example.com",)
        assert got.installed_at == T0
        assert await h.host.list_installed(A) == [got]
        assert await h.host.list_installed(B) == []

    async def test_outside_market_needs_risk_acceptance(self) -> None:
        """无签名或第三方签名：没确认风险拒装，确认后装成 ``external_confirmed``。"""
        h = self._harness()
        archive, raw = plugin_archive()
        third = sign(archive, raw, key=THIRD_KEY, issuer="third_party", eval_score=None)
        for signature in (None, third):
            with pytest.raises(PluginRiskNotAccepted):
                await h.host.install(A, archive, signature=signature)
        assert await h.host.list_installed(A) == []
        got = await h.host.install(A, archive, signature=third, risk_accepted=True)
        assert got.source == "external_confirmed"
        other, _ = plugin_archive(DOCS_ID, kind="artisan")
        assert (await h.host.install(B, other, signature=None, risk_accepted=True)).source == (
            "external_confirmed")

    async def test_bad_signature_is_rejected_even_if_risk_accepted(self) -> None:
        """签名对不上（别的归档的、第三方冒充官方的）一律拒装；坏归档抛 ``PackageInvalidError``。"""
        h = self._harness()
        archive, raw = plugin_archive()
        other, other_raw = plugin_archive(body="print('other')\n")
        for signature in (sign(other, other_raw), sign(archive, raw, key=THIRD_KEY)):
            with pytest.raises(PluginSignatureInvalid):
                await h.host.install(A, archive, signature=signature, risk_accepted=True)
        with pytest.raises(PackageInvalidError):
            await h.host.install(A, b"not a zip", signature=None, risk_accepted=True)
        assert await h.host.list_installed(A) == []

    async def test_owners_are_isolated(self) -> None:
        """主人 A 停用、卸载并删数据，主人 B 的同名插件与数据毫发无损。"""
        h = self._harness()
        await self._install_official(h.host, A)
        mine_b = await self._install_official(h.host, B)
        h.put_data(A, SEARCH_ID, {"k": "a"})
        h.put_data(B, SEARCH_ID, {"k": "b"})
        await h.host.set_enabled(A, SEARCH_ID, enabled=False)
        await h.host.uninstall(A, SEARCH_ID, data_action="delete")
        assert await h.host.list_installed(A) == []
        assert await h.host.list_installed(B) == [mine_b]
        assert h.read_data(B, SEARCH_ID) == {"k": "b"}
        assert h.read_data(A, SEARCH_ID) == {}

    async def test_toggle_and_kind_filter(self) -> None:
        """开关来回切；按种类筛；没装的插件开关、回退、卸载都抛 ``NotFoundError``。"""
        h = self._harness()
        await self._install_official(h.host, A)
        docs, docs_raw = plugin_archive(DOCS_ID, kind="artisan")
        await h.host.install(A, docs, signature=sign(docs, docs_raw))
        off = await h.host.set_enabled(A, SEARCH_ID, enabled=False)
        assert off.enabled is False
        assert (await h.host.set_enabled(A, SEARCH_ID, enabled=True)).enabled is True
        assert [p.plugin_id for p in await h.host.list_installed(A, kind="artisan")] == [DOCS_ID]
        assert [p.plugin_id for p in await h.host.list_installed(A)] == [DOCS_ID, SEARCH_ID]
        with pytest.raises(NotFoundError):
            await h.host.set_enabled(B, SEARCH_ID, enabled=False)
        with pytest.raises(NotFoundError):
            await h.host.rollback_plugin(B, SEARCH_ID)
        with pytest.raises(NotFoundError):
            await h.host.uninstall(B, SEARCH_ID, data_action="keep")

    async def test_upgrade_and_rollback(self) -> None:
        """升级记下上一版；回退恢复上一版且只退一步；同版本重装抛 ``ConflictError``。"""
        h = self._harness()
        await self._install_official(h.host, A)
        with pytest.raises(ConflictError):
            await self._install_official(h.host, A)
        upgraded = await self._install_official(h.host, A, version="1.1.0")
        assert (upgraded.version, upgraded.previous_version) == ("1.1.0", "1.0.0")
        back = await h.host.rollback_plugin(A, SEARCH_ID)
        assert (back.version, back.previous_version) == ("1.0.0", None)
        assert await h.host.list_installed(A) == [back]
        with pytest.raises(ConflictError):
            await h.host.rollback_plugin(A, SEARCH_ID)

    async def test_uninstall_data_actions(self) -> None:
        """卸载三选一：保留（重装数据还在）、导出（交回导出件引用后删）、删除（删净）。"""
        h = self._harness()
        await self._install_official(h.host, A)
        h.put_data(A, SEARCH_ID, {"x": 1, "y": 2})
        kept = await h.host.uninstall(A, SEARCH_ID, data_action="keep")
        assert kept == {"plugin_id": SEARCH_ID, "data_action": "keep", "data_items": 2,
                        "export_ref": None}
        assert await h.host.list_installed(A) == []
        await self._install_official(h.host, A)
        assert h.read_data(A, SEARCH_ID) == {"x": 1, "y": 2}
        exported = await h.host.uninstall(A, SEARCH_ID, data_action="export")
        assert (exported["data_action"], exported["data_items"]) == ("export", 2)
        assert isinstance(exported["export_ref"], str) and exported["export_ref"]
        assert h.read_data(A, SEARCH_ID) == {}
        await self._install_official(h.host, A)
        h.put_data(A, SEARCH_ID, {"z": 3})
        deleted = await h.host.uninstall(A, SEARCH_ID, data_action="delete")
        assert (deleted["data_items"], deleted["export_ref"]) == (1, None)
        assert h.read_data(A, SEARCH_ID) == {}

    async def test_sandbox_runner(self, tmp_path: Path) -> None:
        """空测试集判不通过；全过判通过；有失败判不通过；摘要不超过 400 字。"""
        h = self._harness()
        empty = await h.sandbox.run_pytest(A, tmp_path)
        assert (empty.passed, empty.total, empty.failed) == (False, 0, 0)
        tests = tmp_path / "tests"
        tests.mkdir()
        (tests / "test_ok.py").write_text(
            "def test_a():\n    assert 1 + 1 == 2\n\n\ndef test_b():\n    assert True\n",
            encoding="utf-8")
        good = await h.sandbox.run_pytest(A, tmp_path)
        assert (good.passed, good.total, good.failed) == (True, 2, 0)
        (tests / "test_bad.py").write_text("def test_c():\n    assert False\n", encoding="utf-8")
        bad = await h.sandbox.run_pytest(A, tmp_path)
        assert (bad.passed, bad.total, bad.failed) == (False, 3, 1)
        assert all(len(r.summary) <= 400 for r in (empty, good, bad))
