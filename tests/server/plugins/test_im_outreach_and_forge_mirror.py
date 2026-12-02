"""飞书/企微主动触达卡片 L2 通道插件（含 HMAC 验签防伪、IM 不接拍板与习惯反馈）及 Forge 控制面草稿镜像测试。"""

from __future__ import annotations

from typing import Any

import httpx

from server.api.app import create_app
from server.api.auth import caller
from server.kernel.owner.identity.models import UserRecord
from server.kernel.owner.tenancy import Principal
from server.kernel.plugins.builtin.channel_plugins import ImOutreachChannelPlugin


class _RecordingChannelTransport:
    """测试用 IM 卡片发送记录器。"""

    def __init__(self) -> None:
        self.sent: list[tuple[str, str, dict[str, Any]]] = []

    async def send_card(
        self, channel: str, target_id: str, card_payload: dict[str, Any],
    ) -> dict[str, Any]:
        self.sent.append((channel, target_id, card_payload))
        return {"accepted": True, "msg_id": f"im_{len(self.sent)}"}


async def test_im_outreach_feishu_wecom_cards_hmac_callback_and_forge_mirror(
    world: Any,
) -> None:
    """验证飞书/企微卡片投递、HMAC 签名防伪、IM 里拍板被指回玄圃、忽略反馈进持久化 Habit 与 Forge 控制面镜像。"""
    platform = world.platform
    user_id = "usr_im_alice"
    await platform.identity.store.create_user(
        UserRecord(
            user_id=user_id, tenant_id="acme", role="tenant_member", status="active",
            display_name="Alice", created_at=1000.0,
        )
    )
    who = Principal(role="tenant_member", tenant_id="acme", user_id=user_id, key_id=None)

    transport = _RecordingChannelTransport()
    platform.plugins.register(ImOutreachChannelPlugin(transport=transport))
    await platform.plugins.mount("im-outreach")

    app = create_app(platform)
    app.dependency_overrides[caller] = lambda: who
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as http:
        # 1. 绑定飞书通道并投递拍板提醒卡：只带「在玄圃里查看」，响应里不带卡片负载与签名
        bind_fs = await http.put(
            "/v1/plugins/ext/im-outreach/binding",
            json={"channel": "feishu", "target_id": "ou_alice_123", "enabled": True},
        )
        assert bind_fs.status_code == 200 and bind_fs.json()["bound"] is True

        disp = await http.post(
            "/v1/plugins/ext/im-outreach/dispatch",
            json={
                "card_kind": "approval_card",
                "title": "请拍板：对外发送季度报价单",
                "body": "金额 120 万元，收件人：华辰科技采购部。",
            },
        )
        assert disp.status_code == 200, disp.text
        d_body = disp.json()
        assert d_body["delivered"] is True and d_body["channel"] == "feishu"
        assert d_body["actions"] == [{"action": "view", "label": "在玄圃里查看"}]
        assert "card_payload" not in d_body
        assert len(transport.sent) == 1
        fs_card = transport.sent[0][2]
        assert fs_card["schema"] == "2.0"
        card_id = d_body["card_id"]
        # 签名只在发到 IM 的卡片按钮里
        view_value = fs_card["body"]["elements"][-1]["actions"][0]["value"]
        assert view_value["action"] == "view"
        view_sig = view_value["signature"]

        # 2. 伪造签名的「查看」回调必须返回 403
        forged = await http.post(
            "/v1/plugins/ext/im-outreach/card-callback",
            json={"card_id": card_id, "action": "view", "signature": "0" * 64},
        )
        assert forged.status_code == 403

        # 3. 合法签名的「查看」只回记录现状与跳转链接；IM 里点批准被指回玄圃，记录不变
        ok_cb = await http.post(
            "/v1/plugins/ext/im-outreach/card-callback",
            json={"card_id": card_id, "action": "view", "signature": view_sig},
        )
        assert ok_cb.status_code == 200
        assert ok_cb.json() == {"status": "sent", "link": "/", "card_id": card_id}
        approve_cb = await http.post(
            "/v1/plugins/ext/im-outreach/card-callback",
            json={"card_id": card_id, "action": "approve", "signature": view_sig},
        )
        assert approve_cb.status_code == 200
        assert approve_cb.json()["message"] == "请在玄圃里拍板"
        record = await platform.plugins.collections.get(who, "im-outreach", "deliveries", card_id)
        assert record.data["status"] == "sent"

        # 4. 切换企业微信通道投递晨报并点「暂不关注」-> 自动计入持久化 HabitCalibration
        bind_wc = await http.put(
            "/v1/plugins/ext/im-outreach/binding",
            json={"channel": "wecom", "target_id": "wx_alice", "enabled": True},
        )
        assert bind_wc.status_code == 200
        disp_wc = await http.post(
            "/v1/plugins/ext/im-outreach/dispatch",
            json={"card_kind": "daily_brief", "title": "今日要点", "body": "上午 9 点评审会。"},
        )
        assert disp_wc.status_code == 200
        wc_body = disp_wc.json()
        wc_card = transport.sent[-1][2]
        assert wc_card["msgtype"] == "template_card"
        _, ign_action, ign_sig = wc_card["template_card"]["button_list"][0]["key"].split(":")
        assert ign_action == "ignore"
        ign_cb = await http.post(
            "/v1/plugins/ext/im-outreach/card-callback",
            json={"card_id": wc_body["card_id"], "action": "ignore", "signature": ign_sig},
        )
        assert ign_cb.status_code == 200
        habit = await platform.butler.briefings.get_habit(who)
        assert habit.topic_ignored_streaks.get("daily_brief") == 1

    # 5. 验证 ArtisanForge 草稿同步镜像至统一控制面集合（跨节点可查）
    created = await platform.forge.create_draft(
        world.admin, package_name="mirror-bot", description="多节点草稿镜像验证", entry="main",
    )
    mirrored = await platform.forge.list_persisted_drafts(world.admin)
    assert any(d.draft_id == created.draft_id and d.package_name == "mirror-bot" for d in mirrored)
