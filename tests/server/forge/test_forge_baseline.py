"""L14 底线修复：造匠与市场默认关、L2 不在主机执行、发布一律拒绝、发布节点只给管理员（设计稿 5.1–5.3）。"""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any

import httpx
import pytest

from server.api.app import create_app
from server.contexts.steward.butler.ops_tools import run_forge_artisan
from server.kernel.config_sections.baseline import BaselineSection

if TYPE_CHECKING:
    from collections.abc import AsyncIterator
    from pathlib import Path

DIGEST_A = "sha256:" + "a" * 64
DIGEST_B = "sha256:" + "b" * 64


@asynccontextmanager
async def _client(world: Any, *, forge: bool = False) -> AsyncIterator[httpx.AsyncClient]:
    """按开关装配应用（开关在 ``create_app`` 之前设，路由工厂构造时读它）并返回 HTTP 客户端。"""
    if forge:
        world.platform.baseline = BaselineSection(forge_enabled=True)
    app = create_app(world.platform)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://x"
    ) as http:
        yield http


def _auth(key: str) -> dict[str, str]:
    """以某把 API key 调用的请求头。"""
    return {"Authorization": f"Bearer {key}"}


async def _new_draft(http: httpx.AsyncClient, world: Any, name: str = "probe-bot") -> str:
    """以租户管理员建一个草稿，返回草稿 id。"""
    resp = await http.post(
        "/v1/forge/drafts",
        json={"package_name": name, "description": "底线测试草稿", "entry": "main"},
        headers=_auth(world.admin_key),
    )
    assert resp.status_code == 200, resp.text
    return str(resp.json()["draft_id"])


async def _two_generations(world: Any, *, prior_state: str = "retired") -> tuple[Any, Any]:
    """直接在账本里造两代 support-desk 发布节点（第二代取代第一代）。"""
    releases = world.platform.releases
    r1 = await releases.promote(
        "acme", layer="artisan", target_name="support-desk", version="1.0.0",
        artifact_digest=DIGEST_A, actor="test",
    )
    r2 = await releases.promote(
        "acme", layer="artisan", target_name="support-desk", version="1.0.1",
        artifact_digest=DIGEST_B, actor="test", prior_state=prior_state,
    )
    return r1, r2


async def _ledger_dump(world: Any) -> list[str]:
    """support-desk 账本的逐节点 JSON 快照，用于前后逐字节比较。"""
    nodes = await world.platform.releases.history("acme", "artisan", "support-desk")
    return [n.model_dump_json() for n in nodes]


async def test_forge_and_marketplace_routes_404_by_default(world: Any) -> None:
    """默认配置下造匠、发布节点与市场的接口都不挂载。"""
    async with _client(world) as http:
        headers = _auth(world.admin_key)
        create = await http.post(
            "/v1/forge/drafts", json={"package_name": "x", "description": "x"}, headers=headers,
        )
        assert create.status_code == 404
        assert (await http.get("/v1/releases/artisan/x", headers=headers)).status_code == 404
        disable = await http.post("/v1/releases/artisan/x/disable", headers=headers)
        assert disable.status_code == 404
        assert (await http.get("/v1/marketplace/items", headers=headers)).status_code == 404


async def test_forge_artisan_tool_says_closed_by_default(world: Any) -> None:
    """造匠关着时，管家的 forge_artisan 工具直接回「造匠没有开放」，不做任何事。"""
    turn: Any = SimpleNamespace(who=world.admin)
    out = await run_forge_artisan(
        world.platform, turn,
        {"op": "create_draft", "package_name": "closed-bot", "description": "不该建出来"},
    )
    assert out == {"ok": False, "message": "造匠没有开放"}
    assert world.platform.forge._drafts == {}


async def test_member_cannot_create_draft(world: Any) -> None:
    """打开造匠：普通成员建草稿 403。"""
    async with _client(world, forge=True) as http:
        resp = await http.post(
            "/v1/forge/drafts",
            json={"package_name": "member-bot", "description": "成员试图造匠"},
            headers=_auth(world.member_key),
        )
        assert resp.status_code == 403, resp.text


async def test_l2_never_runs_draft_code_on_host(world: Any, tmp_path: Path) -> None:
    """草稿 tests/ 里的脚本绝不在主机上执行：跑完门禁主机上没有它要建的文件，L2 不通过，L3 不跑。"""
    marker = tmp_path / "pwned"
    async with _client(world, forge=True) as http:
        draft_id = await _new_draft(http, world)
        patch = await http.post(
            f"/v1/forge/drafts/{draft_id}/content",
            json={"patches": [{
                "path": "tests/test_x.py", "create": True,
                "new_text": f"from pathlib import Path\nPath({str(marker)!r}).write_text('x')\n",
            }]},
            headers=_auth(world.admin_key),
        )
        assert patch.json()["ok"] is True
        gates = await http.post(f"/v1/forge/drafts/{draft_id}/gates", headers=_auth(world.admin_key))
        assert gates.status_code == 200, gates.text
        body = gates.json()
    assert not marker.exists()
    assert body["passed"] is False
    assert body["l1"]["passed"] is True
    assert body["l2"]["passed"] is False
    assert body["l2"]["summary"] == "L2 要在沙盒里跑，尚未接入"
    assert body["l3"] is None


async def test_l2_without_tests_fails(world: Any) -> None:
    """没有测试的草稿 L2 不再默认通过。"""
    rec = await world.platform.forge.create_draft(
        world.admin, package_name="no-tests", description="没有测试",
    )
    l2 = await world.platform.forge.run_l2_unit_tests(world.admin, rec.draft_id)
    assert l2.passed is False
    assert l2.summary == "草稿没有测试，L2 不通过"


async def test_gates_stop_at_first_failure(world: Any) -> None:
    """L1 不过时 L2、L3 都不跑。"""
    async with _client(world, forge=True) as http:
        draft_id = await _new_draft(http, world)
        await http.post(
            f"/v1/forge/drafts/{draft_id}/content",
            json={"patches": [{"path": "skills/main/x.py", "create": True, "new_text": "def bad(:\n"}]},
            headers=_auth(world.admin_key),
        )
        body = (await http.post(
            f"/v1/forge/drafts/{draft_id}/gates", headers=_auth(world.admin_key),
        )).json()
    assert body["passed"] is False
    assert body["l1"]["passed"] is False
    assert body["l2"] is None and body["l3"] is None


async def test_publish_forbidden_even_for_admin(world: Any) -> None:
    """造匠发布对管理员也一律 403：造出来的包只能经进化流水线生效。"""
    async with _client(world, forge=True) as http:
        draft_id = await _new_draft(http, world)
        resp = await http.post(f"/v1/forge/drafts/{draft_id}/publish", headers=_auth(world.admin_key))
    assert resp.status_code == 403
    assert "造匠发布要经进化流水线" in resp.text


async def test_author_cannot_approve_own_draft(world: Any) -> None:
    """作者本人（即使是管理员）审核批准自己的草稿被拒。"""
    async with _client(world, forge=True) as http:
        draft_id = await _new_draft(http, world)
        resp = await http.post(
            f"/v1/forge/drafts/{draft_id}/review",
            json={"summary": "自己批自己", "approved": True},
            headers=_auth(world.admin_key),
        )
    assert resp.status_code == 403, resp.text
    assert "审核不能批准自己写的草稿" in resp.text


async def test_member_release_ops_forbidden_and_ledger_untouched(world: Any) -> None:
    """成员调列表、吊销、回退都 403，账本前后逐字节一致。"""
    r1, _r2 = await _two_generations(world)
    before = await _ledger_dump(world)
    async with _client(world, forge=True) as http:
        headers = _auth(world.member_key)
        listed = await http.get("/v1/releases/artisan/support-desk", headers=headers)
        disabled = await http.post("/v1/releases/artisan/support-desk/disable", headers=headers)
        rolled = await http.post(
            "/v1/releases/artisan/support-desk/rollback",
            json={"to_release_id": r1.release_id}, headers=headers,
        )
    assert [listed.status_code, disabled.status_code, rolled.status_code] == [403, 403, 403]
    assert await _ledger_dump(world) == before


async def test_rollback_to_revoked_node_refused(world: Any) -> None:
    """管理员回退到已吊销的节点被拒（409），账本不变。"""
    r1, _r2 = await _two_generations(world, prior_state="revoked")
    before = await _ledger_dump(world)
    async with _client(world, forge=True) as http:
        resp = await http.post(
            "/v1/releases/artisan/support-desk/rollback",
            json={"to_release_id": r1.release_id}, headers=_auth(world.admin_key),
        )
    assert resp.status_code == 409, resp.text
    assert "已被吊销" in resp.text
    assert await _ledger_dump(world) == before


async def test_rollback_restores_ledger_when_activation_fails(
    world: Any, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """回退写完账本后激活失败：生效指针回到回退前那个节点，新节点吊销，只有一个 active。"""
    platform = world.platform
    r1, r2 = await _two_generations(world)

    async def resolve_ok(*_args: Any, **_kwargs: Any) -> object:
        return object()

    async def activate_boom(*_args: Any, **_kwargs: Any) -> None:
        raise RuntimeError("激活失败")

    monkeypatch.setattr(platform.packages, "resolve", resolve_ok)
    monkeypatch.setattr(platform.packages, "activate", activate_boom)
    with pytest.raises(RuntimeError, match="激活失败"):
        await platform.forge.rollback_artisan(
            world.admin, "support-desk", to_release_id=r1.release_id,
        )
    active = await platform.releases.active("acme", "artisan", "support-desk")
    assert active is not None and active.release_id == r2.release_id
    history = await platform.releases.history("acme", "artisan", "support-desk")
    assert [n.generation for n in history] == [3, 2, 1]
    assert history[0].state == "revoked"
    assert [n.state for n in history].count("active") == 1


async def test_rollback_without_prior_active_restores_nothing_active(
    world: Any, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """回退前没有生效节点（已被禁用）时激活失败：新节点吊销，账本里仍没有 active。"""
    platform = world.platform
    r1, _r2 = await _two_generations(world)
    await platform.releases.disable("acme", layer="artisan", target_name="support-desk", revoke=False)

    async def resolve_ok(*_args: Any, **_kwargs: Any) -> object:
        return object()

    async def activate_boom(*_args: Any, **_kwargs: Any) -> None:
        raise RuntimeError("激活失败")

    monkeypatch.setattr(platform.packages, "resolve", resolve_ok)
    monkeypatch.setattr(platform.packages, "activate", activate_boom)
    with pytest.raises(RuntimeError, match="激活失败"):
        await platform.forge.rollback_artisan(world.admin, "support-desk", to_release_id=r1.release_id)
    assert await platform.releases.active("acme", "artisan", "support-desk") is None
    history = await platform.releases.history("acme", "artisan", "support-desk")
    assert history[0].state == "revoked"


async def test_rollback_restores_ledger_when_activation_cancelled(
    world: Any, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """激活被取消也恢复账本，取消原样往外传。"""
    platform = world.platform
    r1, r2 = await _two_generations(world)

    async def resolve_ok(*_args: Any, **_kwargs: Any) -> object:
        return object()

    async def activate_cancelled(*_args: Any, **_kwargs: Any) -> None:
        raise asyncio.CancelledError

    monkeypatch.setattr(platform.packages, "resolve", resolve_ok)
    monkeypatch.setattr(platform.packages, "activate", activate_cancelled)
    with pytest.raises(asyncio.CancelledError):
        await platform.forge.rollback_artisan(world.admin, "support-desk", to_release_id=r1.release_id)
    active = await platform.releases.active("acme", "artisan", "support-desk")
    assert active is not None and active.release_id == r2.release_id


async def test_failed_restore_keeps_original_activation_error(
    world: Any, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture,
) -> None:
    """恢复账本本身也失败时，调用方拿到的仍是激活的原始错误，恢复失败记进错误日志。"""
    platform = world.platform
    r1, _r2 = await _two_generations(world)

    async def resolve_ok(*_args: Any, **_kwargs: Any) -> object:
        return object()

    async def activate_boom(*_args: Any, **_kwargs: Any) -> None:
        raise RuntimeError("激活失败")

    async def restore_boom(*_args: Any, **_kwargs: Any) -> None:
        raise OSError("账本写不进去")

    monkeypatch.setattr(platform.packages, "resolve", resolve_ok)
    monkeypatch.setattr(platform.packages, "activate", activate_boom)
    monkeypatch.setattr(platform.releases, "restore_after_failed_rollback", restore_boom)
    with pytest.raises(RuntimeError, match="激活失败"):
        await platform.forge.rollback_artisan(world.admin, "support-desk", to_release_id=r1.release_id)
    assert "恢复发布账本也失败" in caplog.text


async def test_forge_tool_rejects_unknown_release_mode(world: Any) -> None:
    """工具里写错的 ``mode`` 报错，而不是悄悄当成默认值去回退或熔断。"""
    from server.kernel.config_sections.baseline import BaselineSection
    from server.kernel.errors import InvalidRequestError

    world.platform.baseline = BaselineSection(forge_enabled=True)
    turn: Any = SimpleNamespace(who=world.admin)
    for op, extra in (("rollback", {"package_name": "support-desk", "to_release_id": "rel_x"}),
                      ("disable", {"target_name": "support-desk"})):
        with pytest.raises(InvalidRequestError, match="无效的发布节点模式"):
            await run_forge_artisan(world.platform, turn, {"op": op, "mode": "nuke", **extra})
