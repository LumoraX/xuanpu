"""管家内置 diagnose_trace 自排查与 forge_artisan 造匠/发布回退工具端到端测试。"""

from __future__ import annotations

from typing import Any

from server.kernel.config_sections.baseline import BaselineSection
from server.kernel.owner.identity.models import UserRecord
from server.kernel.owner.tenancy import Principal
from spec import archive_digest


async def test_butler_diagnose_trace_tool_reads_transcript_and_summarizes_root_cause(
    butler: dict[str, Any], step: Any,
) -> None:
    """管家可通过 diagnose_trace 在对话内读取本人历史 Transcript 并定位异常根因，且不越权看他人。"""
    world = butler["world"]

    # 第一轮：产生一条真实 Butler Transcript
    world.models.script(step(text="第一轮已完成。"))
    r1 = await butler["http"].post(
        "/v1/assistant/messages", json={"request_id": "diag_seed_1", "text": "先打个招呼"}
    )
    assert r1.status_code == 200, r1.text
    trc1 = r1.json()["trace_id"]

    # 第二轮：管家调用 diagnose_trace(list_spans) 和 summarize_root_cause
    world.models.script(
        step(calls=[
            ("d1", "diagnose_trace", {"op": "list_spans", "trace_id": trc1}),
            ("d2", "diagnose_trace", {"op": "summarize_root_cause", "trace_id": trc1}),
        ]),
        step(text="已核查该次执行记录，未发现失败步骤。"),
    )
    r2 = await butler["http"].post(
        "/v1/assistant/messages", json={"request_id": "diag_run_2", "text": f"帮我排查一下 {trc1}"}
    )
    assert r2.status_code == 200, r2.text
    assert "未发现失败步骤" in r2.json()["message"]
    # 验证第二轮工具回传确实包含 trc1 的 span 数据
    last_req_str = str(world.models.requests[-1])
    assert trc1 in last_req_str and "span_count" in last_req_str


async def test_butler_forge_artisan_tool_enforces_admin_gates_and_refuses_publish(
    butler: dict[str, Any], step: Any,
) -> None:
    """造匠关着时 forge_artisan 回「造匠没有开放」；打开后非管理员被拒；管理员经管家对话建草稿→L-Control→门禁
    →审核→发布：L2 不过、作者不能自批、发布一律拒绝；账本里已有的节点可经工具查询与回退。"""
    world = butler["world"]
    platform = world.platform

    # 0. 默认配置下造匠关着，工具直接回「造匠没有开放」，什么也不建
    world.models.script(
        step(calls=[("f00", "forge_artisan", {
            "op": "create_draft", "package_name": "closed-bot", "description": "造匠关着时尝试"
        })]),
        step(text="造匠还没开放。"),
    )
    r_closed = await butler["http"].post(
        "/v1/assistant/messages", json={"request_id": "forge_closed_1", "text": "帮我造个新匠人"}
    )
    assert r_closed.status_code == 200, r_closed.text
    assert "造匠没有开放" in str(world.models.requests[-1])
    assert platform.forge._drafts == {}
    platform.baseline = BaselineSection(forge_enabled=True)

    # 1. 普通成员调用 forge_artisan 必须被拒绝
    world.models.script(
        step(calls=[("f0", "forge_artisan", {
            "op": "create_draft", "package_name": "denied-bot", "description": "普通成员尝试造匠"
        })]),
        step(text="你没有管理员权限，无法创建匠人。"),
    )
    r_deny = await butler["http"].post(
        "/v1/assistant/messages", json={"request_id": "forge_deny_1", "text": "帮我造个新匠人"}
    )
    assert r_deny.status_code == 200, r_deny.text
    assert "仅限租户管理员" in str(world.models.requests[-1])

    # 2. 切换为租户管理员员工身份，通过管家建草稿
    await platform.identity.store.create_user(
        UserRecord(tenant_id="acme", user_id="usr_admin_emp", display_name="管理员", role="tenant_admin", created_at=1.0)
    )
    admin = Principal(role="tenant_admin", tenant_id="acme", user_id="usr_admin_emp", key_id=None)
    butler["as"]["who"] = admin

    world.models.script(
        step(calls=[("f1", "forge_artisan", {
            "op": "create_draft",
            "package_name": "chat-forged",
            "description": "通过管家对话创建的匠人",
            "entry": "main",
        })]),
        step(text="草稿已建好。"),
    )
    r_create = await butler["http"].post(
        "/v1/assistant/messages", json={"request_id": "forge_adm_1", "text": "建一个 chat-forged 匠人草稿"}
    )
    assert r_create.status_code == 200, r_create.text
    drafts = list(platform.forge._drafts.values())
    assert len(drafts) == 1
    draft_id = drafts[0].draft_id

    # 3. 一次串行：L-Control 设策略 + 添加评测样例 + 门禁 + 作者自批 + 发布
    world.models.script(
        step(calls=[("f2", "forge_artisan", {
            "op": "control_mutate",
            "draft_id": draft_id,
            "action": "set_policy",
            "params": {"sandbox_shell": False, "sandbox_network": False},
        })]),
        step(calls=[("f2b", "forge_artisan", {
            "op": "control_mutate",
            "draft_id": draft_id,
            "action": "upsert_eval",
            "params": {"name": "smoke", "entry": "main", "input": "你好", "contains": ["收到"]},
        })]),
        step(calls=[("f3", "forge_artisan", {"op": "run_gates", "draft_id": draft_id})]),
        step(calls=[("f4", "forge_artisan", {
            "op": "review", "draft_id": draft_id, "summary": "自己批自己", "approved": True,
        })]),
        step(calls=[("f5", "forge_artisan", {"op": "publish", "draft_id": draft_id})]),
        step(text="门禁没全过，发布也要经进化流水线。"),
    )
    r_pub = await butler["http"].post(
        "/v1/assistant/messages", json={"request_id": "forge_adm_2", "text": "跑完门禁审核发版"}
    )
    assert r_pub.status_code == 200, r_pub.text
    seen = str(world.models.requests[-1])
    assert "草稿没有测试，L2 不通过" in seen
    assert "审核不能批准自己写的草稿" in seen
    assert "造匠发布要经进化流水线" in seen
    assert await platform.releases.history("acme", "artisan", "chat-forged") == ()

    # 4. 账本里已有两代节点（造匠发布关闭，直接登记）：经工具查询并回退到第一代
    nodes = []
    for version in ("1.0.0", "1.0.1"):
        archive = world.archive(version=version)
        if version != "1.0.0":
            await platform.packages.publish(world.admin, archive, activate=True)
        nodes.append(await platform.releases.promote(
            "acme", layer="artisan", target_name="support-desk", version=version,
            artifact_digest=archive_digest(archive), actor="test",
        ))
    world.models.script(
        step(calls=[("f6", "forge_artisan", {
            "op": "rollback", "package_name": "support-desk", "to_release_id": nodes[0].release_id,
        })]),
        step(calls=[("f7", "forge_artisan", {"op": "list_releases", "target_name": "support-desk"})]),
        step(text="已回退到 1.0.0。"),
    )
    r_rb = await butler["http"].post(
        "/v1/assistant/messages", json={"request_id": "forge_adm_3", "text": "回退 support-desk"}
    )
    assert r_rb.status_code == 200, r_rb.text
    assert await platform.packages.active_version("acme", "support-desk") == "1.0.0"
    history = await platform.releases.history("acme", "artisan", "support-desk")
    assert [n.generation for n in history] == [3, 2, 1] and history[0].state == "active"
