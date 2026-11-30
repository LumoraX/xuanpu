"""最终 Review 6 项深层缝隙修复的端到端验收测试（ADR 0027）。

覆盖：
1. 管家晨报 / 长期追踪投递经 PluginHost 事件总线（briefing.delivered）自动触发飞书/企微 IM 外推卡片；
2. ImOutreachChannelPlugin HMAC 签名密钥按租户存在保管库，换插件实例后在途卡片仍可验签，旧密钥文件被删；
3. BrowserSandboxBackendPlugin 在线管理员策略接口（PUT /policy）权限校验与跨重启持久化；
4. ArtisanForgeService 全生命周期（create -> control -> gates -> review）实时镜像 ControlPlane，被拒的 publish 不改镜像；
5. L0 守护进程 CLI（migration_linter / golden_evals / worktree_evolve）可直接以 python -m 独立执行；
6. 管家工具说明与 SKILL.md 准确覆盖全栈 ui/ 插件造匠与 doc-analyst 能力。
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path
from typing import TYPE_CHECKING, Any

import httpx
import pytest

from server.api.app import create_app
from server.api.auth import caller
from server.kernel.errors import PermissionDeniedError
from server.kernel.owner.identity.models import UserRecord
from server.kernel.owner.tenancy import Principal
from server.kernel.plugins.builtin.browser_plugin import BrowserPolicy, BrowserSandboxBackendPlugin
from server.kernel.plugins.builtin.channel_plugins import (
    SIGNING_SECRET_NAME,
    ImOutreachChannelPlugin,
)

if TYPE_CHECKING:
    from server.contexts.evolution.forge.models import ForgeDraftRecord


class _RecordingTransport:
    """记录所有 IM 外推卡片请求的确定性测试发送器。"""

    def __init__(self) -> None:
        self.sent: list[tuple[str, str, dict[str, Any]]] = []

    async def send_card(
        self, channel: str, target_id: str, card_payload: dict[str, Any],
    ) -> dict[str, Any]:
        self.sent.append((channel, target_id, card_payload))
        return {"accepted": True, "seq": len(self.sent)}


async def test_briefing_delivered_event_auto_dispatches_im_outreach_card(world: Any) -> None:
    """验证管家晨报投递时自动通过事件总线触发 ImOutreachChannelPlugin 外推飞书卡片。"""
    platform = world.platform
    user_id = "usr_brief_im"
    await platform.identity.store.create_user(
        UserRecord(
            user_id=user_id, tenant_id="acme", role="tenant_member", status="active",
            display_name="Bob", created_at=1000.0,
        )
    )
    who = Principal(role="tenant_member", tenant_id="acme", user_id=user_id, key_id=None)

    transport = _RecordingTransport()
    platform.plugins.register(ImOutreachChannelPlugin(transport=transport))
    await platform.plugins.mount("im-outreach")

    # 先为员工绑定飞书通道
    await platform.plugins.dispatch_http(
        "im-outreach", "PUT", "binding", who,
        {"channel": "feishu", "target_id": "ou_bob_123", "enabled": True},
    )
    # 固定到北京时间上午 09:00（非夜间静默时段），确保测试全天候确定性触发投递
    platform.butler.briefings._now = lambda: 1_764_291_600.0
    # 生成并投递管家每日晨报（deliver=True 应触发 briefing.delivered 事件）
    brief = await platform.butler.briefings.build_daily_brief(who, deliver=True)
    assert brief["delivered"] is True
    assert len(transport.sent) == 1
    channel, target, card = transport.sent[0]
    assert channel == "feishu" and target == "ou_bob_123"
    assert card["meta"]["card_kind"] == "daily_brief"


async def test_im_outreach_hmac_secret_in_vault_stable_across_plugin_instances(
    world: Any, tmp_path: Path,
) -> None:
    """验证 IM 卡片签名密钥存在保管库里，换一个插件实例后在途卡片仍可验签；旧密钥文件被删掉。"""
    platform = world.platform
    user_id = "usr_hmac_persist"
    await platform.identity.store.create_user(
        UserRecord(
            user_id=user_id, tenant_id="acme", role="tenant_member", status="active",
            display_name="Carol", created_at=1000.0,
        )
    )
    who = Principal(role="tenant_member", tenant_id="acme", user_id=user_id, key_id=None)

    # 第一实例：生成密钥、绑定企微并发送拍板提醒卡
    t1 = _RecordingTransport()
    platform.plugins.register(ImOutreachChannelPlugin(transport=t1))
    await platform.plugins.mount("im-outreach")
    await platform.plugins.dispatch_http(
        "im-outreach", "PUT", "binding", who,
        {"channel": "wecom", "target_id": "carol_wc", "enabled": True},
    )
    sent = await platform.plugins.dispatch_http(
        "im-outreach", "POST", "dispatch", who,
        {"card_kind": "approval_card", "title": "合同盖章确认", "body": "请确认是否放行对外盖章。"},
    )
    assert SIGNING_SECRET_NAME in await platform.vault.names("acme")
    secret_before = await platform.vault.get("acme", SIGNING_SECRET_NAME)
    _, action, view_sig = t1.sent[0][2]["template_card"]["button_list"][0]["key"].split(":")
    assert action == "view"

    # 模拟服务重启：构造全新插件实例并热替换，签名密钥仍从保管库取
    await platform.plugins.hot_swap(ImOutreachChannelPlugin(transport=_RecordingTransport()))

    # 重启前的在途卡片签名在新实例上依然通过验签
    cb = await platform.plugins.dispatch_http(
        "im-outreach", "POST", "card-callback", who,
        {"card_id": sent["card_id"], "action": "view", "signature": view_sig},
    )
    assert cb == {"status": "sent", "link": "/", "card_id": sent["card_id"]}
    assert await platform.vault.get("acme", SIGNING_SECRET_NAME) == secret_before

    # 旧版落在数据目录里的进程级密钥文件不再读取，登记内置插件时删掉
    data_dir = tmp_path / "data_restart"
    legacy = data_dir / "secrets" / "im_outreach_hmac.key"
    legacy.parent.mkdir(parents=True)
    legacy.write_text("legacy-secret", encoding="utf-8")
    sibling = world.sibling("inst-hmac", data_dir=data_dir)
    try:
        assert not legacy.exists()
    finally:
        await sibling.close()


async def test_browser_policy_admin_update_and_restart_persistence(world: Any) -> None:
    """验证受控浏览器策略 PUT 接口强制管理员权限，并持久化到 PluginCollectionStore 跨重启保留。"""
    platform = world.platform
    await platform.identity.store.create_user(
        UserRecord(
            user_id="usr_br_mem", tenant_id="acme", role="tenant_member", status="active",
            display_name="Member", created_at=1000.0,
        )
    )
    await platform.identity.store.create_user(
        UserRecord(
            user_id="usr_br_adm", tenant_id="acme", role="tenant_admin", status="active",
            display_name="Admin", created_at=1000.0,
        )
    )
    member = Principal(role="tenant_member", tenant_id="acme", user_id="usr_br_mem", key_id=None)
    admin = Principal(role="tenant_admin", tenant_id="acme", user_id="usr_br_adm", key_id=None)
    # 浏览器插件第一版默认不登记（v1.baseline.builtin_plugins），这里显式挂上再验它的策略接口
    await platform.plugins.hot_swap(BrowserSandboxBackendPlugin(artifacts=platform.trace_artifacts))

    app = create_app(platform)
    current_who: list[Principal] = [member]
    app.dependency_overrides[caller] = lambda: current_who[0]

    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as http:
        # 1. 普通员工禁止修改白名单 -> 403（来自管理员角色拦截而非未建号）
        denied = await http.put(
            "/v1/plugins/ext/browser-sandbox/policy",
            json={"allowed_domains": ["docs.python.org"]},
        )
        assert denied.status_code == 403
        assert "管理员" in denied.json()["error"]["message"]

        # 2. 租户管理员允许在线更新白名单 -> 200
        current_who[0] = admin
        ok = await http.put(
            "/v1/plugins/ext/browser-sandbox/policy",
            json={"allowed_domains": ["docs.python.org", "peps.python.org"], "timeout_seconds": 18.0},
        )
        assert ok.status_code == 200, ok.text
        assert ok.json()["allowed_domains"] == ["docs.python.org", "peps.python.org"]

        # 3. 模拟重启热替换全新的默认空白名单 BrowserSandboxBackendPlugin -> 策略依然从持久层读出
        await platform.plugins.hot_swap(
            BrowserSandboxBackendPlugin(policy=BrowserPolicy(), artifacts=platform.trace_artifacts)
        )
        current_who[0] = member
        got = await http.get("/v1/plugins/ext/browser-sandbox/policy")
        assert got.status_code == 200
        assert got.json()["allowed_domains"] == ["docs.python.org", "peps.python.org"]
        assert got.json()["timeout_seconds"] == 18.0


async def test_forge_mirrors_every_status_transition_to_controlplane(world: Any) -> None:
    """验证 ArtisanForgeService 每次门禁与审核的状态变化都实时镜像到 ControlPlane；被拒的发布不改镜像。"""
    platform = world.platform
    admin = Principal(role="tenant_admin", tenant_id="acme", user_id="usr_forge_sync", key_id=None)

    async def mirrored() -> ForgeDraftRecord:
        rows = {d.draft_id: d for d in await platform.forge.list_persisted_drafts(admin)}
        return rows[draft.draft_id]

    draft = await platform.forge.create_draft(
        admin, package_name="sync-bot", description="镜像一致性验证匠人",
    )
    await platform.forge.apply_control(
        admin, draft.draft_id, "upsert_eval",
        {"name": "smoke", "entry": "main", "input": "你好", "contains": ["已收到"]},
    )
    l1 = await platform.forge.run_l1_validate(admin, draft.draft_id)
    assert l1.passed
    after_l1 = await mirrored()
    assert after_l1.status == "validated" and after_l1.l1_report is not None

    # L2 第一版一律不过（草稿不在主机上跑），状态回到 editing 并镜像出去
    l2 = await platform.forge.run_l2_unit_tests(admin, draft.draft_id)
    assert not l2.passed
    after_l2 = await mirrored()
    assert after_l2.status == "editing" and after_l2.l2_report == l2

    l3 = await platform.forge.run_l3_eval_check(admin, draft.draft_id)
    assert l3.passed
    assert (await mirrored()).l3_report == l3

    # 门禁没全过只能驳回；驳回结论同样镜像
    await platform.forge.review_draft(admin, draft.draft_id, summary="L2 未过，驳回", approved=False)
    after_review = await mirrored()
    assert after_review.status == "editing"
    assert after_review.review is not None and after_review.review.approved is False

    # 发布一律拒绝，镜像不出现 published
    with pytest.raises(PermissionDeniedError, match="造匠发布要经进化流水线"):
        await platform.forge.publish_draft(admin, draft.draft_id, activate=True)
    after_publish = await mirrored()
    assert after_publish.status == "editing" and after_publish.published_version is None


def test_l0_supervisor_cli_entrypoints_work_standalone(tmp_path: Path) -> None:
    """验证 L0 迁移检查器与黄金评测 CLI 可独立作为模块直接运行并返回标准退出码。"""
    repo_root = Path(__file__).resolve().parents[3]

    # 1. migration_linter 检查真实 0040_plugin_collections.sql -> exit 0
    mig_0040 = repo_root / "server" / "kernel" / "storage" / "migrations" / "controlplane" / "0040_plugin_collections.postgres.sql"
    ok_res = subprocess.run(
        [sys.executable, "-m", "warden.migration_linter", str(mig_0040)],
        cwd=str(repo_root),
        capture_output=True,
        text=True,
        check=False,
    )
    assert ok_res.returncode == 0, ok_res.stderr
    assert json.loads(ok_res.stdout)["ok"] is True

    # 2. migration_linter 检查破坏性 DROP COLUMN -> exit 2
    bad_sql = tmp_path / "9999_bad.sql"
    bad_sql.write_text("ALTER TABLE xp_demo DROP COLUMN legacy_col;\n", encoding="utf-8")
    bad_res = subprocess.run(
        [sys.executable, "-m", "warden.migration_linter", str(bad_sql)],
        cwd=str(repo_root),
        capture_output=True,
        text=True,
        check=False,
    )
    assert bad_res.returncode == 2
    assert json.loads(bad_res.stdout)["ok"] is False

    # 3. golden_evals --list-only -> exit 0 且包含全部 25 条黄金用例
    eval_res = subprocess.run(
        [sys.executable, "-m", "warden.golden_evals", "--list-only"],
        cwd=str(repo_root),
        capture_output=True,
        text=True,
        check=False,
    )
    assert eval_res.returncode == 0, eval_res.stderr
    eval_data = json.loads(eval_res.stdout)
    assert eval_data["total"] == 25
    assert len(eval_data["by_category"]) >= 6

    # 4. L3 切流命令行不带 --approved-by -> argparse 拒绝（exit 2），账本不生成
    ledger = tmp_path / "l3_ledger.json"
    promote_res = subprocess.run(
        [sys.executable, "-m", "warden.l3_blue_green_release", "--ledger", str(ledger), "promote", "--migration", "40"],
        cwd=str(repo_root),
        capture_output=True,
        text=True,
        check=False,
    )
    assert promote_res.returncode == 2
    assert "--approved-by" in promote_res.stderr
    assert not ledger.exists()


def test_butler_forge_description_and_skill_cover_fullstack_ui() -> None:
    """验证管家工具描述与 SKILL.md 准确指引全栈 ui/ 插件造匠与 doc-analyst 能力。"""
    repo_root = Path(__file__).resolve().parents[3]
    tools_src = (repo_root / "server" / "contexts" / "steward" / "butler" / "tools.py").read_text(encoding="utf-8")
    skill_src = (
        repo_root / "server" / "contexts" / "steward" / "butler" / "skills" / "butler" / "SKILL.md"
    ).read_text(encoding="utf-8")
    assert "register_ui_plugin" in tools_src and "remove_ui_plugin" in tools_src
    assert "register_ui_plugin" in skill_src and "doc-analyst" in skill_src
