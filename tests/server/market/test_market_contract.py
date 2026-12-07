"""官方市场真实现 ``MarketCatalogService`` 跑 ``MarketAndSigningContract``（内存、SQLite、Postgres）。"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from typing import TYPE_CHECKING

import pytest

from server.kernel.config_sections.v3_market import MarketSection
from server.kernel.plugins.market_v3.crypto import signature_to_dict
from server.kernel.plugins.market_v3.service import MarketCatalogService
from server.kernel.storage.memory import MemoryStorage
from server.kernel.storage.objectstore import LocalObjectStore
from server.kernel.storage.postgres import PostgresStorage
from server.kernel.storage.sqlite import SqliteStorage
from tests.contracts.market_suite import MarketAndSigningContract
from tests.contracts.test_storage_postgres import close_env, open_env

if TYPE_CHECKING:
    from collections.abc import AsyncIterator, Sequence
    from pathlib import Path

    from server.kernel.plugins.ports import MarketCatalogPort
    from server.kernel.storage.ports import Storage
    from tests.fakes.plugins import OfficialRelease

_FIXED_NOW = datetime(2026, 12, 7, 10, 0, tzinfo=UTC)


def _write_mirror_releases(mirror_dir: Path, releases: Sequence[OfficialRelease]) -> None:
    """把契约套件的 ``OfficialRelease`` 写成离线签名镜像文件供真实现读取。"""
    mirror_dir.mkdir(parents=True, exist_ok=True)
    for idx, item in enumerate(releases):
        stem = mirror_dir / f"pkg_{idx:02d}"
        zip_path = stem.with_suffix(".zip")
        zip_path.write_bytes(item.archive)
        stem.with_suffix(".sig.json").write_text(
            json.dumps(signature_to_dict(item.signature), ensure_ascii=False),
            encoding="utf-8",
        )
        stem.with_suffix(".meta.json").write_text(
            json.dumps(
                {"display_name": item.display_name, "summary": item.summary},
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )


def _build_service(
    tmp_path: Path,
    storage: Storage,
    *,
    official_keys: Sequence[str],
    releases: Sequence[OfficialRelease],
) -> MarketCatalogService:
    """基于给定存储后端与离线镜像目录构造 ``MarketCatalogService``。"""
    mirror_dir = tmp_path / "mirror"
    _write_mirror_releases(mirror_dir, releases)
    cfg = MarketSection(
        index_url="",
        official_public_keys=tuple(official_keys),
        mirror_dirs=(mirror_dir,),
    )
    return MarketCatalogService(cfg, storage=lambda: storage, clock=lambda: _FIXED_NOW)


class TestMarketServiceMemory(MarketAndSigningContract):
    """内存存储上的 ``MarketCatalogService`` 通过全部市场与签名契约。"""

    @pytest.fixture(autouse=True)
    def _setup(self, tmp_path: Path) -> None:
        """为每条用例准备临时镜像目录与内存存储。"""
        self._tmp = tmp_path
        self._storage = MemoryStorage()

    def make_market(
        self,
        *,
        official_keys: Sequence[str],
        releases: Sequence[OfficialRelease],
    ) -> MarketCatalogPort:
        """构造内存后端的真实现。"""
        return _build_service(
            self._tmp, self._storage, official_keys=official_keys, releases=releases
        )


class TestMarketServiceSqlite(MarketAndSigningContract):
    """SQLite 存储上的 ``MarketCatalogService`` 通过全部市场与签名契约。"""

    @pytest.fixture(autouse=True)
    async def _setup(self, tmp_path: Path) -> AsyncIterator[None]:
        """每条用例开一个独立 SQLite 库并在结束时关闭。"""
        self._tmp = tmp_path
        self._storage = await SqliteStorage.open(
            tmp_path / "market.db", blob_dir=tmp_path / "blobs"
        )
        try:
            yield
        finally:
            await self._storage.close()

    def make_market(
        self,
        *,
        official_keys: Sequence[str],
        releases: Sequence[OfficialRelease],
    ) -> MarketCatalogPort:
        """构造 SQLite 后端的真实现。"""
        return _build_service(
            self._tmp, self._storage, official_keys=official_keys, releases=releases
        )


@pytest.mark.postgres
class TestMarketServicePostgres(MarketAndSigningContract):
    """Postgres 存储上的 ``MarketCatalogService`` 通过全部市场与签名契约（无库时自动跳过）。"""

    @pytest.fixture(autouse=True)
    async def _setup(self, postgres_dsn: str, tmp_path: Path) -> AsyncIterator[None]:
        """每条用例建临时 Postgres schema 与连接池。"""
        self._tmp = tmp_path
        env = await open_env(postgres_dsn)
        storage = await PostgresStorage.open(
            env.app, env.namespace, blobs=LocalObjectStore(tmp_path / "objects")
        )
        self._storage = storage
        try:
            yield
        finally:
            await close_env(env)

    def make_market(
        self,
        *,
        official_keys: Sequence[str],
        releases: Sequence[OfficialRelease],
    ) -> MarketCatalogPort:
        """构造 Postgres 后端的真实现。"""
        return _build_service(
            self._tmp, self._storage, official_keys=official_keys, releases=releases
        )
