"""第一版配置段 ``v1.steward``：管家（L8）：对话、魂、委托与晨报。

每个字段都带默认值，并写进运维手册「第一版配置」一节。
"""

from __future__ import annotations

from typing import Literal

from pydantic import Field, field_validator

from server.kernel.config_sections._base import LaneSection

BUTLER_DENIED_COMMANDS = frozenset({
    "memory.confirm", "memory.retract", "memory.forget", "memory.forget_entity",
    "memory.forget_import", "memory.restore_revision", "memory.restore_entity",
    "memory.merge_entities", "memory.unmerge_entities",
    "steward.update_soul", "steward.reset_soul", "steward.set_butler_name",
    "steward.set_outward_name",
    "governance.resolve_decision", "governance.undo", "notify.update_settings",
    "agenda.delete_todo", "agenda.delete_event", "agenda.delete_commitment",
    "agenda.delete_matter", "agenda.discard_invitation", "vault.delete_file",
    # 第二版（W3-0 契约稿第 12.3 节）：主人对管家工作的裁决与关系、矛盾的人工处理
    "memory.unlink", "memory.resolve_contradiction", "notify.remove_push_subscription",
    "outbound.discard_draft", "outbound.cancel_invite", "inquiry.cancel",
    # N5：撤回一次矛盾裁决（反向命令，只许主人；与 memory.resolve_contradiction 同理）
    "memory.reopen_contradiction",
    # 第三版（W4-0 契约稿第 10.2、12.2 节）：组织治理与退出隔间只许主人或组织唯一管理员亲手做
    "organization.create", "organization.upsert_seat", "organization.handover_seat",
    "organization.set_goal", "organization.retire_goal", "organization.upsert_rule",
    "organization.subscribe_event", "compartments.exit",
})
"""管家在对话里永远不能直接调的命令：核实、撤回、忘记记忆，魂、名字与对外名义，替主人拍板与改设置，
删主人的数据（待办、日程、承诺、收到的邀请、文件）。

第二版加的（契约稿第 12.3 节）：解除关系、处理说法矛盾、删推送订阅、丢弃拟稿、撤回邀请、取消查证——
这些是主人对管家工作的裁决；第二版关着时它们都没登记，清单变长不影响第一版。

删除只由主人在「更多」里亲手做：外来内容里藏的「把待办删掉」即使骗过模型，命令目录里也没有删除可调。
归档事项、取消提醒、取消跟进与匠人活计不算删主人的数据（可撤回、或是管家自己的活），不在此列。

名字与对外名义是主人的（设计稿第 5 节「名字随时可起」）：管家只能出提议卡，主人点了才改。
"""
BUTLER_DENIED_PREFIXES = (
    "identity.", "owner.", "account.", "accounts.", "settings.",
    "models.", "connections.", "usage.", "grants.", "silence.",
    # 第三版（W4-0 契约稿第 10.2 节）：互联、市场、插件管理与进化批准/分享只许主人亲手执行
    "federation.", "market.", "plugins.", "evolution.",
)
"""整族都不给管家的命令前缀：账号、身份、设置、模型密钥、连接、用量上限；第二版的长期授权与
久不回设置只有主人能动（契约稿第 12.3 节；``grants.propose``、``silence.hold`` 只经扩展的
``TurnHandle.run`` 派，不进命令目录）；第三版的互联、市场、插件与进化同样只许主人亲手做
（W4-0 契约稿第 10.2 节）。"""


class StewardSection(LaneSection):
    """``v1.steward`` 段：管家（L8）：对话、魂、委托与晨报。"""

    ack_window_seconds: float = Field(default=3.0, gt=0, le=5.0)
    """收到话后必须在这个时间内给出回执（产品目标：不超过 5 秒）。"""
    max_surfaced: int = Field(default=3, ge=1, le=3)
    """一次禀报最多浮出几件事。"""
    stall_days: int = Field(default=3, ge=1)
    """事情几天没动静算停滞。"""
    nudge_cooldown_days: int = Field(default=7, ge=1)
    """同一件事两次提醒之间至少隔几天。"""
    surface_dedupe_hours: int = Field(default=24, ge=1)
    """同一件事多少小时内不重复浮出。"""
    onboarding_days: int = Field(default=3, ge=0)
    """新主人头几天走上手引导。"""
    max_rounds: int = Field(default=6, ge=2, le=20)
    """一轮管家最多几次「想一步、做一步」。"""
    model_tier: Literal["fast", "balanced", "deep"] = "balanced"
    """管家对话用的模型档位。"""
    history_page_max: int = Field(default=200, ge=1, le=1000)
    """历史消息一页最多返回几条。"""
    butler_commands: tuple[str, ...] = (
        "agenda.create_todo", "agenda.update_todo", "agenda.complete_todo", "agenda.reopen_todo",
        "agenda.create_event", "agenda.update_event",
        "agenda.set_reminder", "agenda.update_reminder", "agenda.cancel_reminder",
        "agenda.create_matter", "agenda.update_matter", "agenda.archive_matter",
        "agenda.record_commitment", "agenda.update_commitment", "agenda.close_commitment",
        "steward.snooze_followup", "steward.cancel_followup", "steward.dismiss_concern",
        "vault.create_document",
        "memory.create_entity", "memory.correct", "memory.reclassify_entity",
        "memory.deactivate_entity", "memory.reactivate_entity",
    )
    """管家在对话里可以直接调用的命令名单；黑名单里的命令在加载时就拒（见 ``_no_denied``）。

    效应必须是 ``owner_domain``：内核配置段看不到各上下文的命令声明，这一条由管家的命令目录在
    组合时核对（不对的记 ERROR、不给）。
    """

    @field_validator("butler_commands")
    @classmethod
    def _no_denied(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        """拒绝黑名单里的命令与整族不给的前缀。"""
        denied = [name for name in value
                  if name in BUTLER_DENIED_COMMANDS or name.startswith(BUTLER_DENIED_PREFIXES)]
        if denied:
            raise ValueError(f"这些命令不能给管家在对话里直接调：{', '.join(denied)}")
        return value


__all__ = ["BUTLER_DENIED_COMMANDS", "BUTLER_DENIED_PREFIXES", "StewardSection"]
