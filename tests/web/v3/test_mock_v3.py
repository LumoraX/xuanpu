"""第三版假服务（``mock_v3.py``）接口与双模式验证测试。"""

from __future__ import annotations

import httpx

from tests.web.v1.mock_v2 import DEMO_PASSWORD
from tests.web.v3.mock_v3 import create_v3_app

CSRF = {"X-Requested-By": "xuanpu"}


async def _login(client: httpx.AsyncClient) -> None:
    """用演示账号登录假服务。"""
    res = await client.post("/v2/auth/login", json={"email": "lin.zhou@example.com", "password": DEMO_PASSWORD},
                            headers=CSRF)
    assert res.status_code == 200


async def test_mock_v3_disabled_mode_hides_v3_keys_and_returns_404() -> None:
    """v2 关闭模式下，/v2/me 无第三版新键，所有第三版新路径回 404。"""
    app = create_v3_app(mode="v2")
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        await _login(client)
        me = (await client.get("/v2/me")).json()
        assert "kind" not in me and "managed_organizations" not in me
        for path in ("/v2/market/items", "/v2/plugins", "/v2/plugins/ui",
                     "/v2/compartments", "/v2/evolution/proposals", "/v2/learning/insights"):
            assert (await client.get(path)).status_code == 404, path


async def test_mock_v3_org_switch_goals_limit_market_and_share() -> None:
    """v3 开启模式下：组织切换头校验、目标上限 5 条、市场安装与卸载三选一、脱敏分享全闭环。"""
    app = create_v3_app(mode="v3", is_admin=True)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        await _login(client)
        me = (await client.get("/v2/me")).json()
        assert me["kind"] == "person"
        assert me["managed_organizations"][0]["org_owner_id"] == "own_org_xinghe"

        org_hdr = {**CSRF, "X-Xuanpu-Owner": "own_org_xinghe"}
        org_me = (await client.get("/v2/me", headers=org_hdr)).json()
        assert org_me["kind"] == "organization" and org_me["owner_id"] == "own_org_xinghe"

        bad = await client.get("/v2/me", headers={"X-Xuanpu-Owner": "own_org_other"})
        assert bad.status_code == 403 and bad.json()["error"]["code"] == "not_org_admin"

        # 组织目标满 5 条后第 6 条 429
        for i in range(4):
            r = await client.post("/v2/organizations/goals",
                                  json={"title": f"目标 {i}", "why": "原因", "deadline": "2026-12-31",
                                        "responsible_seat_id": "seat_contract", "priority": i + 2},
                                  headers=org_hdr)
            assert r.status_code == 201
        r6 = await client.post("/v2/organizations/goals",
                               json={"title": "第 6 条", "why": "超限", "deadline": "2026-12-31",
                                     "responsible_seat_id": "seat_contract", "priority": 5},
                               headers=org_hdr)
        assert r6.status_code == 429

        # 非官方插件缺 risk_accepted 403，带上 201；卸载缺 data_action 400，带 keep 200
        denied = await client.post("/v2/market/install", json={"plugin_id": "ext.x"}, headers=CSRF)
        assert denied.status_code == 403
        ok = await client.post("/v2/market/install", json={"plugin_id": "ext.x", "risk_accepted": True}, headers=CSRF)
        assert ok.status_code == 201
        assert (await client.delete("/v2/plugins/ext.x", headers=CSRF)).status_code == 400
        assert (await client.delete("/v2/plugins/ext.x?data_action=keep", headers=CSRF)).status_code == 200

        # 脱敏分享预览 + 确认
        prev = (await client.post("/v2/evolution/shares/preview", json={"message_ids": ["m-v3-cross"]},
                                  headers=CSRF)).json()
        assert prev["preview_id"].startswith("shr_")
        conf = (await client.post("/v2/evolution/shares/confirm", json={"preview_id": prev["preview_id"]},
                                  headers=CSRF)).json()
        assert conf["trajectory_id"].startswith("trj_")
