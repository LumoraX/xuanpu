"""``/v2`` 的等我定、留痕、撤回接口：形状、主人隔离、过期 409、开关关着 404。"""

from __future__ import annotations

import base64
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any

import httpx
import pytest
from pydantic import BaseModel, Field

from server.api import create_app
from server.composition import Composer, gate, import_event_modules
from server.contexts.governance.adapters.documents import UNDOS, GovernanceDocuments, label_for
from server.contexts.governance.domain.models import UndoEntry
from server.kernel.commands import CommandResult, CommandSpec
from server.kernel.config import ServerConfig
from server.kernel.forms import form_from_model
from server.kernel.gate.ports import EffectClass, Gate, UndoRegistry
from server.kernel.storage.ports import Storage
from tests.contracts.gate_suite import req
from tests.fakes import composition_filler
from tests.fakes.scope import scope_for

if TYPE_CHECKING:
    from collections.abc import AsyncIterator

    from server.kernel.commands import CommandContext
    from server.kernel.scope import Scope

KEY = base64.b64encode(b"k" * 32).decode()
A = {"X-Test-Owner": "own_a"}
B = {"X-Test-Owner": "own_b"}
SA = scope_for("own_a")


class RestoreInput(BaseModel):
    """测试用反向命令的入参。"""

    title: str = Field(json_schema_extra={"label": {"zh": "标题", "en": "Title"}})


async def _restore(scope: Scope, payload: BaseModel, ctx: CommandContext) -> CommandResult:
    """测试用反向命令：恒成功。"""
    return CommandResult(ok=True, data={"restored": True})


def _compose_test_command(composer: Composer) -> None:
    """登记测试用反向命令。"""
    composer.register_command(CommandSpec(
        name="notes.restore_title", input_model=RestoreInput, handler=_restore,
        form=form_from_model(RestoreInput, section="matters"), effect=EffectClass.OWNER_DOMAIN,
        title={"zh": "还原标题", "en": "Restore title"}, change="modify",
        undoable=False))


def _config(enabled: bool = True) -> ServerConfig:
    """第一版开关可调、测试认证开着的配置。"""
    return ServerConfig.model_validate({
        "data_dir": "/var/lib/xuanpu", "root_key_hash": "a" * 64, "master_keys": {"k1": KEY},
        "primary_master_key": "k1", "v1": {"enabled": True, "test_auth": True}})


def _composer(enabled: bool = True) -> Composer:
    """真治理接线 + 补齐的假端口 + 测试命令。"""
    cfg = _config(enabled)
    v1 = cfg.v1 if enabled else cfg.v1.model_copy(update={"enabled": False})
    composer = Composer(v1, server=cfg)
    import_event_modules()
    if enabled:
        gate.compose(composer)
        composition_filler.compose(composer)
        _compose_test_command(composer)
    composer.finish()
    return composer


@pytest.fixture
async def client(world: Any) -> AsyncIterator[httpx.AsyncClient]:
    """开关开着的应用。"""
    composer = _composer()
    transport = httpx.ASGITransport(app=create_app(world.platform, composer=composer))
    async with httpx.AsyncClient(transport=transport, base_url="http://xuanpu") as http:
        http.composer = composer  # type: ignore[attr-defined]
        yield http


async def _seed(composer: Composer) -> tuple[str, str]:
    """A 有一个可撤的改动与一件结果不明的待定；返回 (undo_id, decision_id)。"""
    handle = await composer.port(UndoRegistry).register(
        SA, command="notes.restore_title", inverse={"title": "旧"}, summary="改了标题")
    g = composer.port(Gate)
    d = await g.decide(req(EffectClass.OWNER_DOMAIN, key="k1"))
    await g.record(SA, d.decision_id, outcome="unknown", receipt_ref=None)
    return handle.undo_id, d.decision_id


@pytest.mark.v2_off  # 第二版开着时「等我」每项多五个键；关着的形状另见 test_pending_v2.py
async def test_shapes(client: httpx.AsyncClient) -> None:
    """四条接口的形状。"""
    undo_id, decision_id = await _seed(client.composer)  # type: ignore[attr-defined]
    pending = (await client.get("/v2/decisions", headers=A)).json()
    assert [set(d) for d in pending["decisions"]] == [
        {"decision_id", "summary", "created_at", "commission_id"}]
    assert pending["decisions"][0]["decision_id"] == decision_id
    records = (await client.get("/v2/records?limit=1", headers=A)).json()
    assert len(records["records"]) == 1 and records["next_after"] is not None
    undone = await client.post(f"/v2/undo/{undo_id}", headers=A)
    assert undone.status_code == 200 and undone.json()["ok"] is True
    assert {"undo", "decision_id", "reason"} <= set(undone.json())
    resolved = await client.post(f"/v2/decisions/{decision_id}", headers=A,
                                 json={"approved": True})
    assert resolved.status_code == 200 and resolved.json()["ok"] is True
    bad = await client.post(f"/v2/decisions/{decision_id}", headers=A, json={})
    assert bad.status_code == 400  # 应用把请求校验失败统一转成 400
    bad = await client.post(f"/v2/decisions/{decision_id}", headers=A,
                            json={"approved": "也许"})
    assert bad.status_code == 400  # 应用把请求校验失败统一转成 400


async def test_other_owner_404(client: httpx.AsyncClient) -> None:
    """主人 B 拿 A 的号一律 404。"""
    undo_id, decision_id = await _seed(client.composer)  # type: ignore[attr-defined]
    rec_id = (await client.get("/v2/records", headers=A)).json()["records"][0]["id"]
    assert (await client.post(f"/v2/undo/{undo_id}", headers=B)).status_code == 404
    assert (await client.post(f"/v2/decisions/{decision_id}", headers=B,
                              json={"approved": True})).status_code == 404
    assert (await client.get(f"/v2/records?after={rec_id}", headers=B)).status_code == 404
    assert (await client.get("/v2/decisions", headers=B)).json() == {"decisions": []}


async def test_expired_409(client: httpx.AsyncClient) -> None:
    """句柄过期：409 与 undo_expired。"""
    composer: Composer = client.composer  # type: ignore[attr-defined]
    undo_id, _ = await _seed(composer)
    storage = composer.port(Storage)
    docs = GovernanceDocuments()
    found = await docs.undo(storage.documents, SA, undo_id)
    assert found is not None
    entry, version = found
    past = datetime.now(UTC) - timedelta(days=1)
    old = UndoEntry(**{**entry.__dict__, "expires_at": past})
    async with storage.unit_of_work(SA) as uow:
        await uow.documents.put(SA, UNDOS, old.id, old.to_body(), label=label_for(SA),
                                expected_version=version)
    response = await client.post(f"/v2/undo/{undo_id}", headers=A)
    assert response.status_code == 409
    assert response.json()["error"]["code"] == "undo_expired"


async def test_disabled_404(world: Any) -> None:
    """开关关着：四条都 404。"""
    transport = httpx.ASGITransport(app=create_app(world.platform, composer=_composer(False)))
    async with httpx.AsyncClient(transport=transport, base_url="http://xuanpu") as http:
        assert (await http.get("/v2/decisions", headers=A)).status_code == 404
        assert (await http.get("/v2/records", headers=A)).status_code == 404
        assert (await http.post("/v2/undo/und_x", headers=A)).status_code == 404
        assert (await http.post("/v2/decisions/dec_x", headers=A,
                                json={"approved": True})).status_code == 404
