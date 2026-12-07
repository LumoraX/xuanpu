"""HTTP ``/v2/compartments*`` 路由、开关关闭零登记与 ``X-Xuanpu-Compartment`` 准入集成测试（O3）。"""

from __future__ import annotations

import base64
from datetime import UTC, date, datetime

import httpx
from fastapi import FastAPI

from server.api.app import _install_error_handlers
from server.api.v2 import mount
from server.composition import Composer, compose_all, lane_modules
from server.contexts.governance.compartments_api import CompartmentsApi
from server.contexts.organization.api import Goal, GoalId, OrganizationApi, Seat, SeatId
from server.kernel.config import ServerConfig
from server.kernel.config_sections.v2 import V2_SEGMENTS
from server.kernel.config_sections.v3 import V3_SEGMENTS
from server.kernel.federation.ports import MembershipRegistry
from server.kernel.owner.directory import OwnerDirectory
from server.kernel.owner.directory_memory import MemoryOwnerDirectory
from server.kernel.owner.domain import Owner
from server.kernel.owner.ports import OwnerProfile
from server.kernel.owner.profiles import Preferences, ProfileStore
from server.kernel.scope import Compartment, OwnerId, ScopeIssuer
from server.kernel.secrets import SecretVault
from server.kernel.storage.memory import MemoryStorage
from server.kernel.storage.ports import Storage
from tests.fakes.federation import FakeFederationNetwork
from tests.fakes.secrets import MemorySecretVault

T0 = datetime(2026, 12, 7, 14, tzinfo=UTC)
KEY = base64.b64encode(b"k" * 32).decode()
FILLER = "tests.fakes.composition_filler"


def _make_config(*, v3: bool, compartments: bool = True) -> ServerConfig:
    """显式开关配置。"""
    v2_sections = {name: {"enabled": True} for name in V2_SEGMENTS}
    v3_sections = {
        name: {"enabled": compartments if name == "compartments" else True}
        for name in V3_SEGMENTS
    }
    return ServerConfig.model_validate({
        "data_dir": "/var/lib/xuanpu",
        "root_key_hash": "a" * 64,
        "master_keys": {"k1": KEY},
        "primary_master_key": "k1",
        "v1": {"enabled": True, "test_auth": True},
        "v2": {"enabled": True, **v2_sections},
        "v3": {"enabled": v3, **v3_sections},
    })


def _make_app(composer: Composer) -> FastAPI:
    """挂载 ``/v2`` 的最小 FastAPI 应用。"""
    app = FastAPI()
    _install_error_handlers(app)
    mount(app, composer)
    return app


async def test_compartments_routes_404_when_v3_or_segment_off() -> None:
    """``v3.enabled=False`` 或 ``v3.compartments.enabled=False`` 时三条路由全部 404 且零登记。"""
    for cfg in (_make_config(v3=False), _make_config(v3=True, compartments=False)):
        composer = compose_all(cfg, modules=[*lane_modules(), FILLER])
        assert "compartments.list" not in composer.queries()
        assert "compartments.exit" not in composer.commands()
        app = _make_app(composer)
        transport = httpx.ASGITransport(app=app, client=("127.0.0.1", 12345))
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            headers = {"X-Test-Owner": "own_a"}
            assert (await client.get("/v2/compartments", headers=headers)).status_code == 404
            assert (await client.post("/v2/compartments/rlm_1/exit", headers=headers)).status_code == 404
            assert (await client.get("/v2/compartments/rlm_1/goals", headers=headers)).status_code == 404


async def test_compartments_http_lifecycle_goals_and_header_access() -> None:
    """全开时 ``GET /v2/compartments``、``GET .../goals``、``POST .../exit`` 及退出后头校验完整打通。"""
    directory = MemoryOwnerDirectory()
    storage = MemoryStorage(clock=lambda: T0)
    composer = compose_all(
        _make_config(v3=True),
        modules=[*lane_modules(), FILLER],
        overrides={OwnerDirectory: directory, Storage: storage, SecretVault: MemorySecretVault()},
    )
    assert "compartments.list" in composer.queries()
    assert "compartments.exit" in composer.commands()
    assert "compartments.respond_assignment" in composer.commands()

    issuer: ScopeIssuer = composer.port(ScopeIssuer)
    org_api: OrganizationApi = composer.port(OrganizationApi)
    fed: MembershipRegistry = composer.port(MembershipRegistry)
    comp_api: CompartmentsApi = composer.port(CompartmentsApi)

    # 造个人主人与组织主人（用组合根已接好的真 O1/O2/O3 服务与真实 DocumentOwnerProfiles）
    person_id = OwnerId("own_person_1")
    await directory.create_owner(Owner(person_id, "active", T0, kind="person"), None)
    person_scope = await issuer.owner(person_id)
    async with storage.unit_of_work(person_scope) as uow:
        await ProfileStore(storage).create(
            uow,
            person_scope,
            OwnerProfile(person_id, "周敏", None, "zh-CN", "Asia/Shanghai", kind="person"),
            Preferences(),
        )

    org_id = await org_api.create_organization(
        person_scope, display_name="远航组织", locale="zh-CN", timezone="Asia/Shanghai"
    )
    if await directory.get_owner(org_id) is None:
        await directory.create_organization(org_id, now=T0)
    org_scope = await issuer.system(org_id, actor_id="test")

    if isinstance(fed, FakeFederationNetwork):
        fed.add_owner(str(person_id), "person", "周敏")
        fed.add_owner(str(org_id), "organization", "远航组织")
    existing = await fed.list_bindings(org_scope, state="active")
    binding = existing[0] if existing else await fed.create_admin_binding(
        org_scope, admin_owner_id=person_id
    )

    # 给本人所坐席位建一条目标，再给另一席位建一条无关目标，验证成员只看到自己席位的目标
    seat_mine = Seat(
        SeatId("seat_mine"), "产品负责", "管产品", 24, (), "member", binding.binding_id, None
    )
    seat_other = Seat(
        SeatId("seat_other"), "市场负责", "管市场", 24, (), "artisan", None, "researcher"
    )
    await org_api.upsert_seat(org_scope, seat_mine)
    await org_api.upsert_seat(org_scope, seat_other)
    await org_api.set_goal(
        org_scope,
        Goal(GoalId("goal_1"), "上线第三版", "完成发布", date(2026, 12, 31),
             seat_mine.seat_id, "全绿", 1, "active"),
    )
    await org_api.set_goal(
        org_scope,
        Goal(GoalId("goal_2"), "市场推广", "扩大影响", date(2026, 12, 31),
             seat_other.seat_id, None, 2, "active"),
    )

    rec = await comp_api.open_compartment(
        person_scope,
        realm_id=binding.compartment_id,
        display_name="远航组织",
        kind="organization",
        binding_id=binding.binding_id,
        org_owner_id=org_id,
    )
    realm_id = str(rec.compartment.realm_id)

    app = _make_app(composer)
    transport = httpx.ASGITransport(app=app, client=("127.0.0.1", 12345))
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        headers = {"X-Test-Owner": str(person_id)}

        # 1. GET /v2/compartments
        resp = await client.get("/v2/compartments", headers=headers)
        assert resp.status_code == 200
        body = resp.json()
        assert body["private"]["compartment"] == "private"
        assert len(body["compartments"]) == 1
        assert body["compartments"][0]["realm_id"] == realm_id

        # 2. GET /v2/compartments/{realm_id}/goals -> 只返回本人所坐席位的目标
        goals_resp = await client.get(f"/v2/compartments/{realm_id}/goals", headers=headers)
        assert goals_resp.status_code == 200
        goals = goals_resp.json()["goals"]
        assert [g["goal_id"] for g in goals] == ["goal_1"]

        # 3. POST /v2/compartments/{realm_id}/exit
        exit_resp = await client.post(
            f"/v2/compartments/{realm_id}/exit",
            headers=headers,
            json={"purge_cache": True},
        )
        assert exit_resp.status_code == 200
        assert exit_resp.json()["ok"] is True
        assert exit_resp.json()["data"]["compartment"]["state"] == "exited"

        # 4. 退出后：列表不再含它（include_exited=true 才含）；写请求带该隔间头 403 compartment_closed
        after = await client.get("/v2/compartments", headers=headers)
        assert after.json()["compartments"] == []
        with_exited = await client.get("/v2/compartments?include_exited=true", headers=headers)
        assert len(with_exited.json()["compartments"]) == 1

        realm_headers = {**headers, "X-Xuanpu-Compartment": f"realm:{realm_id}"}
        write_blocked = await client.post(
            f"/v2/compartments/{realm_id}/exit",
            headers=realm_headers,
            json={"purge_cache": True},
        )
        assert write_blocked.status_code == 403
        assert write_blocked.json()["error"]["code"] == "compartment_closed"

        # 主人本人读请求允许进入（供「更多」只读查看本人笔记）
        read_ok = await client.get("/v2/compartments?include_exited=true", headers=realm_headers)
        assert read_ok.status_code == 200
        assert await comp_api.is_active_compartment(person_id, Compartment("realm", realm_id)) is False
