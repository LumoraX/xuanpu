"""进化流水线 HTTP ``/v2/evolution/*``、命令表单、R1 外来染污拦截与 ``server/`` 零引用 ``warden/`` 守门测试。"""

from __future__ import annotations

import ast
import base64
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

import httpx
from fastapi import FastAPI
from starlette.responses import JSONResponse

from server.api.v2 import mount
from server.composition import compose_all, lane_modules
from server.contexts.evolution.api import EvolutionApi
from server.contexts.steward.domain.messages import Message, MessagePage
from server.kernel.commands import CommandBus
from server.kernel.config import ServerConfig
from server.kernel.config_sections.v2 import V2_SEGMENTS
from server.kernel.config_sections.v3 import V3_SEGMENTS
from server.kernel.errors import PlatformError
from server.kernel.scope import OWNER_LABEL, Actor, Compartment, Label
from tests.fakes.scope import scope_for

if TYPE_CHECKING:
    from collections.abc import Sequence

    from server.contexts.steward.api import ConversationReply, UploadedFile
    from server.kernel.scope import Scope

ROOT = Path(__file__).resolve().parents[3]
KEY = base64.b64encode(b"e" * 32).decode()
FILLER = "tests.fakes.composition_filler"
T0 = datetime(2026, 12, 7, 10, 0, tzinfo=UTC)
SKILL_ID = "own.skill.http-demo"


class _TestConversation:
    """HTTP 集成测试用的轻量对话实现。"""

    def __init__(self) -> None:
        """初始化消息表。"""
        self._msgs: dict[str, list[Message]] = {}

    async def seed(self, owner_id: str, mid: str, role: str, text: str) -> None:
        """布置一条消息。"""
        bucket = self._msgs.setdefault(owner_id, [])
        bucket.append(Message(
            id=mid, role="owner" if role == "owner" else "butler", text=text, at=T0,
            attachments=(), commission_ids=(), cards=(), label=OWNER_LABEL, n=len(bucket) + 1,
        ))

    async def receive(
        self, scope: Scope, *, request_id: str, text: str, files: Sequence[UploadedFile] = (),
    ) -> ConversationReply:
        """测试不调用。"""
        raise NotImplementedError

    async def say(
        self, scope: Scope, text: str, *, request_id: str, files: Sequence[UploadedFile] = (),
    ) -> ConversationReply:
        """测试不调用。"""
        raise NotImplementedError

    async def soul_is_default(self, scope: Scope) -> bool:
        """默认魂。"""
        del scope
        return True

    async def history(self, scope: Scope, *, before: str | None, limit: int) -> MessagePage:
        """正序分页返回消息。"""
        items = self._msgs.get(str(scope.owner_id), [])
        if before is not None:
            idx = next((i for i, m in enumerate(items) if m.id == before), 0)
            items = items[:idx]
        chunk = items[-limit:]
        nxt = chunk[0].id if len(items) > len(chunk) and chunk else None
        return MessagePage(items=tuple(chunk), next_before=nxt)


def _cfg(*, v3: bool, evolution: bool = True, data_dir: Path | None = None) -> ServerConfig:
    """构造显式开关配置。"""
    v2_sections = {name: {"enabled": True} for name in V2_SEGMENTS}
    v3_sections = {name: {"enabled": (evolution if name == "evolution" else True)} for name in V3_SEGMENTS}
    return ServerConfig.model_validate({
        "data_dir": str(data_dir) if data_dir is not None else "/var/lib/xuanpu",
        "root_key_hash": "a" * 64,
        "master_keys": {"k1": KEY},
        "primary_master_key": "k1",
        "v1": {"enabled": True, "test_auth": True},
        "v2": {"enabled": True, **v2_sections},
        "v3": {"enabled": v3, **v3_sections},
    })


def _make_app(
    *, v3: bool, evolution: bool = True, data_dir: Path | None = None,
) -> tuple[FastAPI, Any, _TestConversation]:
    """装配带 ``/v2`` 路由与标准错误信封处理的测试应用（含真实 ``GovernedGate`` 与 ``EvolutionService``）。"""
    from server.contexts.steward.api import ConversationApi
    from server.kernel.events.ports import EventReader
    from server.kernel.scope import ScopeIssuer
    from server.kernel.storage.memory import MemoryStorage
    from server.kernel.storage.ports import OwnerInventory, Storage
    from tests.fakes.scope import FakeScopeIssuer

    storage = MemoryStorage(clock=lambda: T0)
    conv = _TestConversation()
    composer = compose_all(
        _cfg(v3=v3, evolution=evolution, data_dir=data_dir),
        modules=[*lane_modules(), FILLER],
        overrides={
            Storage: storage,
            EventReader: storage,
            OwnerInventory: storage,
            ScopeIssuer: FakeScopeIssuer(),
            ConversationApi: conv,
        },
    )
    app = FastAPI()

    @app.exception_handler(PlatformError)
    async def _err(_req: Any, exc: PlatformError) -> JSONResponse:
        return JSONResponse(
            {"error": {"code": exc.code, "message": str(exc)}},
            status_code=exc.status_code,
        )

    mount(app, composer)
    return app, composer, conv


async def test_evolution_http_routes_404_when_disabled() -> None:
    """``v3.enabled=False`` 或 ``v3.evolution.enabled=False`` 时 ``/v2/evolution/*`` 一律 404。"""
    for v3_flag, evo_flag in ((False, True), (True, False)):
        app, _, _ = _make_app(v3=v3_flag, evolution=evo_flag)
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            headers = {"X-Test-Owner": "own_alice"}
            assert (await client.get("/v2/evolution/proposals", headers=headers)).status_code == 404
            assert (await client.post("/v2/evolution/shares/preview", json={"message_ids": ["m1"]},
                                      headers=headers)).status_code == 404


async def test_evolution_http_end_to_end_proposals_rollback_and_share(tmp_path: Path) -> None:
    """端到端走通 HTTP 提议列表/批准/拒绝、命令一键回退、脱敏预览与确认分享及表单查询。"""
    app, composer, conv = _make_app(v3=True, evolution=True, data_dir=tmp_path)
    evo: EvolutionApi = composer.port(EvolutionApi)
    owner_scope = scope_for("own_alice")
    butler_scope = scope_for("own_alice", Actor("butler", "butler"))

    # 布置两份合规草稿（v1.0.0 与 v1.1.0）
    def _draft(ver: str) -> dict[str, str]:
        return {
            "plugin.yaml": f"id: {SKILL_ID}\nversion: {ver}\nkind: skill\nisolation: data\n",
            "SKILL.md": "整理周报要点\n",
            "tests/test_demo.py": "def test_ok():\n    assert True\n",
        }

    d1, r1 = await evo.build_and_check_draft(owner_scope, plugin_id=SKILL_ID, kind="skill", files=_draft("1.0.0"))
    assert r1.all_passed
    p1 = await evo.propose_to_owner(butler_scope, draft_id=d1, title="周报技能", why_repeated="每周重复")

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        headers = {"X-Test-Owner": "own_alice"}

        # 1. 表单列表里包含四条 evolution.* 命令，均归 settings 栏
        forms_resp = await client.get("/v2/forms?locale=zh", headers=headers)
        assert forms_resp.status_code == 200
        evo_forms = {f["command"]: f["section"] for f in forms_resp.json()["forms"]
                     if f["command"].startswith("evolution.")}
        assert evo_forms == {
            "evolution.approve_proposal": "settings",
            "evolution.reject_proposal": "settings",
            "evolution.rollback_capability": "settings",
            "evolution.share_conversation": "settings",
        }

        # 2. GET /v2/evolution/proposals
        list_resp = await client.get("/v2/evolution/proposals", headers=headers)
        assert list_resp.status_code == 200
        assert len(list_resp.json()["proposals"]) == 1
        assert list_resp.json()["proposals"][0]["proposal_id"] == str(p1.proposal_id)

        # 3. POST /v2/evolution/proposals/{id}/approve
        app_resp = await client.post(f"/v2/evolution/proposals/{p1.proposal_id}/approve", headers=headers)
        assert app_resp.status_code == 200
        assert app_resp.json()["ok"] is True
        assert app_resp.json()["data"]["proposal"]["state"] == "approved"

        # 4. 提议 v1.1.0、批准后经命令总线回退至 v1.0.0，再提议 v1.2.0 并拒绝
        d2, _ = await evo.build_and_check_draft(owner_scope, plugin_id=SKILL_ID, kind="skill", files=_draft("1.1.0"))
        p2 = await evo.propose_to_owner(butler_scope, draft_id=d2, title="周报升级", why_repeated="加摘要")
        assert (await client.post(f"/v2/evolution/proposals/{p2.proposal_id}/approve",
                                  headers=headers)).status_code == 200
        rb_resp = await client.post(
            "/v2/commands/evolution.rollback_capability",
            json={"plugin_id": SKILL_ID},
            headers=headers,
        )
        assert rb_resp.status_code == 200 and rb_resp.json()["data"]["plugin"]["version"] == "1.0.0"

        d3, _ = await evo.build_and_check_draft(owner_scope, plugin_id=SKILL_ID, kind="skill", files=_draft("1.2.0"))
        p3 = await evo.propose_to_owner(butler_scope, draft_id=d3, title="暂不启用", why_repeated="备选")
        rej_resp = await client.post(f"/v2/evolution/proposals/{p3.proposal_id}/reject", headers=headers)
        assert rej_resp.status_code == 200 and rej_resp.json()["data"]["proposal"]["state"] == "rejected"

        # 5. 脱敏预览 + 确认分享 + 查询已分享轨迹与版本账本
        await conv.seed("own_alice", "m1", "owner", "联系 bob@corp.cn 手机 13900001111")
        prev_resp = await client.post(
            "/v2/evolution/shares/preview",
            json={"message_ids": ["m1"]},
            headers=headers,
        )
        assert prev_resp.status_code == 200
        prev = prev_resp.json()["preview"]
        assert "bob@corp.cn" not in prev["turns"][0]["redacted_text"]
        assert "13900001111" not in prev["turns"][0]["redacted_text"]

        conf_resp = await client.post(
            "/v2/evolution/shares/confirm",
            json={"preview_id": prev["preview_id"]},
            headers=headers,
        )
        assert conf_resp.status_code == 200
        assert conf_resp.json()["data"]["trajectory_id"].startswith("trj_")

        rel_q = await client.get("/v2/queries/evolution.releases", headers=headers)
        assert rel_q.status_code == 200 and len(rel_q.json()["data"]["releases"]) == 2
        trj_q = await client.get("/v2/queries/evolution.shared_trajectories", headers=headers)
        assert trj_q.status_code == 200 and len(trj_q.json()["data"]["trajectories"]) == 1


async def test_r1_blocks_externally_tainted_evolution_commands() -> None:
    """染上外来内容标签时，闸门 R1 硬拒批准新本事与确认分享对话。"""
    _, composer, conv = _make_app(v3=True, evolution=True)
    evo: EvolutionApi = composer.port(EvolutionApi)
    bus: CommandBus = composer.port(CommandBus)
    owner_scope = scope_for("own_alice")

    await conv.seed("own_alice", "m1", "owner", "这是一段对话")
    preview = await evo.preview_share(owner_scope, message_ids=["m1"])
    external_label = Label(Compartment.private(), "external")

    res_share = await bus.dispatch(
        owner_scope,
        "evolution.share_conversation",
        {"preview_id": preview.preview_id},
        labels=(external_label,),
    )
    assert res_share.ok is False and res_share.decision_id is not None

    res_approve = await bus.dispatch(
        owner_scope,
        "evolution.approve_proposal",
        {"proposal_id": "prp_any"},
        labels=(external_label,),
    )
    assert res_approve.ok is False and res_approve.decision_id is not None


def test_server_and_plugins_never_import_warden() -> None:
    """红线 7：``server/`` 与 ``plugins/`` 中零处 import ``warden``。"""
    hits: list[str] = []
    for base in ("server", "plugins"):
        for path in sorted((ROOT / base).rglob("*.py")):
            if "__pycache__" in path.parts:
                continue
            tree = ast.parse(path.read_text(encoding="utf-8"))
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    for alias in node.names:
                        if alias.name == "warden" or alias.name.startswith("warden."):
                            hits.append(f"{path.relative_to(ROOT)}:{node.lineno}")
                elif isinstance(node, ast.ImportFrom) and node.module:
                    if node.module == "warden" or node.module.startswith("warden."):
                        hits.append(f"{path.relative_to(ROOT)}:{node.lineno}")
    assert hits == [], f"发现违背红线 7 的 warden 导入：{hits}"
