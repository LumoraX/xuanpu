"""``GET /v2/learning/insights`` HTTP 路由与开关隔离测试。"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

import httpx

from server.api import create_app
from server.composition import compose_all
from server.contexts.steward.learning.adapters.documents import (
    CorrectionEntry,
    LearningDocuments,
)
from server.kernel.clock import WallClock
from server.kernel.storage.memory import MemoryStorage
from server.kernel.storage.ports import Storage
from tests.fakes.scope import scope_for
from tests.server.test_v3_wiring import FILLER, config

NOW = datetime(2026, 12, 7, 11, 0, tzinfo=UTC)
A_HDR = {"X-Test-Owner": "own_a"}
B_HDR = {"X-Test-Owner": "own_b"}
A = scope_for("own_a")

_HTTP_MODULES = [
    "server.composition.gate",
    "server.composition.memory",
    "server.composition.learning",
    FILLER,
]


class _FixedClock:
    """固定测试时钟（满足 ``WallClock`` 协议）。"""

    def __call__(self) -> datetime:
        """返回固定时刻。"""
        return NOW


async def test_http_learning_insights_on_and_owner_isolated(world: Any) -> None:
    """``v3.learning`` 开着时返回本主人纠偏学习项与纯整数计数，且主人间完全隔离。"""
    storage = MemoryStorage()
    composer = compose_all(
        config(v3=True),
        modules=_HTTP_MODULES,
        overrides={Storage: storage, WallClock: _FixedClock()},
    )
    docs = LearningDocuments(lambda: storage)
    await docs.save_correction(
        A,
        CorrectionEntry(
            correction_id="cor_http_1",
            kind="preference",
            assertion_id=None,
            predicate="pref.learning.brief",
            value="晨报最多三条",
            summary="晨报最多三条",
            replace_kind=None,
            replace_id=None,
            persisted_preference=True,
            recorded_at=NOW,
        ),
    )
    await docs.increment_count(A, "corrections_made", now=NOW, delta=2)

    app = create_app(world.platform, composer=composer)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://xuanpu",
    ) as http:
        res_a = await http.get("/v2/learning/insights", headers=A_HDR)
        assert res_a.status_code == 200, res_a.text
        body_a = res_a.json()
        assert len(body_a["learned_corrections"]) == 1
        assert body_a["learned_corrections"][0]["correction_id"] == "cor_http_1"
        assert body_a["counts"]["corrections_made"] == 2

        res_b = await http.get("/v2/learning/insights", headers=B_HDR)
        assert res_b.status_code == 200
        body_b = res_b.json()
        assert body_b["learned_corrections"] == []
        assert body_b["counts"]["corrections_made"] == 0


async def test_http_learning_insights_off_returns_404(world: Any) -> None:
    """``v3`` 关或 ``v3.learning`` 关时路由为空，请求返回 404。"""
    for cfg in (config(v3=False), config(v3=True, learning=False)):
        composer = compose_all(
            cfg,
            modules=_HTTP_MODULES,
            overrides={Storage: MemoryStorage(), WallClock: _FixedClock()},
        )
        app = create_app(world.platform, composer=composer)
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://xuanpu",
        ) as http:
            resp = await http.get("/v2/learning/insights", headers=A_HDR)
            assert resp.status_code == 404
