"""执行现场只给本人看：管理员读不到别人的 transcript，没有员工身份一律 403（L14 第 5 条）。"""

from __future__ import annotations

from datetime import UTC, datetime
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any, cast

import httpx
import pytest

from server.api.app import create_app
from server.api.auth import caller
from server.contexts.steward.butler.ops_tools import run_diagnose_trace
from server.kernel.errors import NotFoundError, PermissionDeniedError
from server.kernel.owner.identity.models import UserRecord
from server.kernel.owner.tenancy import Principal
from server.kernel.telemetry.transcripts.models import TranscriptIndexRecord
from server.kernel.telemetry.transcripts.writer import LocalTranscriptWriter

if TYPE_CHECKING:
    from server.contexts.steward.butler.turn import ButlerTurn

_TRACE = "trc_bob_1"
_SPAN = "sp_bob_1"
_ADMIN = Principal(role="tenant_admin", tenant_id="acme", user_id="usr_admin_a", key_id=None)
_BOB = Principal(role="tenant_member", tenant_id="acme", user_id="usr_bob", key_id=None)


async def _seed(world: Any) -> None:
    """建管理员 A、成员 B 两名员工，给 B 落一份真实的 transcript 文件并写索引。

    文件落在平台读取器读的数据目录里，B 本人读得到；A 读不到只能是因为按人过滤。
    """
    store = world.platform.identity.store
    await store.create_user(UserRecord(
        tenant_id="acme", user_id="usr_admin_a", display_name="A",
        role="tenant_admin", created_at=1.0,
    ))
    await store.create_user(UserRecord(
        tenant_id="acme", user_id="usr_bob", display_name="B", created_at=1.0,
    ))
    at = datetime(2026, 11, 30, 2, 0, tzinfo=UTC)
    writer = LocalTranscriptWriter(
        world.data_dir, tenant_id="acme", trace_id=_TRACE, span_id=_SPAN, at=at,
    )
    await writer.append(kind="user_input", payload={"text": "B 的私事"}, ts=1000.0)
    await writer.append(
        kind="error", payload={"error_code": "boom"}, ts=1001.0, status="failed",
    )
    await world.platform.store.transcript_store.upsert(TranscriptIndexRecord(
        tenant_id="acme", span_id=_SPAN, trace_id=_TRACE, user_id="usr_bob",
        kind="butler", node_id=world.platform.instance_id,
        local_relpath=writer.relpath, line_count=writer.line_count,
        byte_size=writer.byte_size, status="failed", error_code="boom", created_at=at,
    ))


def _paths() -> list[str]:
    """三个对外的 transcript 接口。"""
    return [
        f"/v1/traces/{_TRACE}/transcripts",
        f"/v1/traces/{_TRACE}/transcripts/{_SPAN}?mode=full",
        "/v1/diagnostics/failed-transcripts",
    ]


async def test_admin_sees_only_own_transcripts(world: Any) -> None:
    """租户管理员以员工本人身份读同租户成员的轨迹：列表为空，切片 404；B 本人都读得到。"""
    await _seed(world)
    app = create_app(world.platform)
    current = {"who": _BOB}
    app.dependency_overrides[caller] = lambda: current["who"]
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://x"
    ) as http:
        # 对照：B 本人三个接口都读得到自己的
        own = await http.get(f"/v1/traces/{_TRACE}/transcripts")
        assert [i["span_id"] for i in own.json()["items"]] == [_SPAN]
        own_slice = await http.get(f"/v1/traces/{_TRACE}/transcripts/{_SPAN}?mode=full")
        assert own_slice.status_code == 200, own_slice.text
        assert own_slice.json()["lines"][0]["payload"] == {"text": "B 的私事"}
        own_failed = await http.get("/v1/diagnostics/failed-transcripts")
        assert [i["span_id"] for i in own_failed.json()["items"]] == [_SPAN]

        current["who"] = _ADMIN
        listed = await http.get(f"/v1/traces/{_TRACE}/transcripts")
        assert listed.status_code == 200, listed.text
        assert listed.json()["items"] == []

        sliced = await http.get(f"/v1/traces/{_TRACE}/transcripts/{_SPAN}?mode=full")
        assert sliced.status_code == 404, sliced.text

        failed = await http.get("/v1/diagnostics/failed-transcripts")
        assert failed.status_code == 200, failed.text
        assert failed.json()["items"] == []


async def test_transcripts_require_employee_identity(world: Any) -> None:
    """不代员工的成员、管理员 API key（user_id=None）调三个接口都 403。"""
    await _seed(world)
    app = create_app(world.platform)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://x"
    ) as http:
        for key in (world.member_key, world.admin_key):
            for path in _paths():
                resp = await http.get(path, headers={"Authorization": f"Bearer {key}"})
                assert resp.status_code == 403, (path, resp.text)


def _turn(who: Principal) -> ButlerTurn:
    """diagnose_trace 只用到轮次的调用者，造一个只带 ``who`` 的轮次替身。"""
    return cast("ButlerTurn", SimpleNamespace(who=who))


async def test_diagnose_trace_admin_cannot_read_others(world: Any) -> None:
    """管理员经 diagnose_trace 查不到别人的轨迹；不代员工的调用一律拒绝；B 本人查得到。"""
    await _seed(world)
    platform = world.platform

    # 对照：B 本人四个操作都拿得到自己的数据
    bob = _turn(_BOB)
    own_failed = await run_diagnose_trace(platform, bob, {"op": "list_failed"})
    assert [i["span_id"] for i in own_failed["items"]] == [_SPAN]
    own_spans = await run_diagnose_trace(platform, bob, {"op": "list_spans", "trace_id": _TRACE})
    assert [i["span_id"] for i in own_spans["spans"]] == [_SPAN]
    own_read = await run_diagnose_trace(
        platform, bob, {"op": "read_transcript", "span_id": _SPAN, "mode": "full"},
    )
    assert own_read["total_lines"] == 2
    assert own_read["lines"][0]["payload"] == {"text": "B 的私事"}
    own_summary = await run_diagnose_trace(
        platform, bob, {"op": "summarize_root_cause", "trace_id": _TRACE},
    )
    assert own_summary["finding_count"] == 1
    assert own_summary["findings"][0]["span_id"] == _SPAN

    turn = _turn(_ADMIN)

    failed = await run_diagnose_trace(platform, turn, {"op": "list_failed"})
    assert failed["items"] == []
    spans = await run_diagnose_trace(platform, turn, {"op": "list_spans", "trace_id": _TRACE})
    assert spans["spans"] == []
    with pytest.raises(NotFoundError):
        await run_diagnose_trace(platform, turn, {"op": "read_transcript", "span_id": _SPAN})
    with pytest.raises(NotFoundError):
        await run_diagnose_trace(
            platform, turn, {"op": "summarize_root_cause", "trace_id": _TRACE}
        )

    with pytest.raises(PermissionDeniedError):
        await run_diagnose_trace(platform, _turn(world.admin), {"op": "list_failed"})


async def test_diagnose_trace_rejects_unknown_read_mode(world: Any) -> None:
    """``read_transcript`` 的 ``mode`` 写错就报错，不悄悄退回 compact。"""
    from server.kernel.errors import InvalidRequestError

    await _seed(world)
    with pytest.raises(InvalidRequestError, match="无效的读取模式"):
        await run_diagnose_trace(
            world.platform, _turn(_BOB), {"op": "read_transcript", "span_id": _SPAN, "mode": "raw"},
        )
