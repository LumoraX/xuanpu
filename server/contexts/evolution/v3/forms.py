"""进化流水线的领域命令、查询与声明式表单（E1 设计稿第 4 节、W4-0 契约稿第 12.2 节）。

四条命令均归「更多 · 设置」（``settings`` 栏），效应为 ``OWNER_DOMAIN``，全部在管家拒绝清单内
（``evolution.`` 前缀），仅允许主人本人或组织唯一管理员执行：
- ``evolution.approve_proposal``（``touches={"plugin"}``）
- ``evolution.reject_proposal``（``touches={"plugin"}``）
- ``evolution.rollback_capability``（``touches={"plugin"}``）
- ``evolution.share_conversation``（``touches={"setting"}``）

三条只读查询：
- ``evolution.proposals``
- ``evolution.releases``
- ``evolution.shared_trajectories``
"""

from __future__ import annotations

from dataclasses import replace
from typing import TYPE_CHECKING, Any, Literal, cast

from pydantic import BaseModel, ConfigDict, Field

from server.contexts.evolution.api import (
    CapabilityProposal,
    ProposalId,
    SharedTrajectoryPreview,
)
from server.kernel.commands import CommandResult, CommandSpec, QuerySpec
from server.kernel.forms import form_from_model
from server.kernel.gate.ports import EffectClass, Protected

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable

    from server.contexts.evolution.v3.adapters.documents import SharedTrajectoryRecord
    from server.contexts.evolution.v3.application.service import EvolutionService
    from server.contexts.evolution.v3.domain.ledger import ReleaseLedgerEntry
    from server.kernel.commands import Change, CommandContext
    from server.kernel.plugins.ports import InstalledPlugin
    from server.kernel.scope import Scope

SECTION = "settings"
PROPOSAL_LIST_QUERY = "evolution.proposals"
RELEASE_LIST_QUERY = "evolution.releases"
TRAJECTORY_LIST_QUERY = "evolution.shared_trajectories"

_FORBID = ConfigDict(extra="forbid")


def _label(zh: str, en: str) -> dict[str, Any]:
    """表单字段中英双语标签。"""
    return {"label": {"zh": zh, "en": en}}


class ProposalTargetInput(BaseModel):
    """批准或拒绝提议的入参。"""

    model_config = _FORBID

    proposal_id: str = Field(min_length=1, max_length=64,
                             json_schema_extra=_label("提议编号", "Proposal ID"))


class RollbackCapabilityInput(BaseModel):
    """一键退回自造本事上一版的入参。"""

    model_config = _FORBID

    plugin_id: str = Field(min_length=1, max_length=128,
                           json_schema_extra=_label("本事标识", "Capability ID"))


class ShareConversationInput(BaseModel):
    """主人确认分享脱敏对话预览的入参。"""

    model_config = _FORBID

    preview_id: str = Field(min_length=1, max_length=64,
                            json_schema_extra=_label("脱敏预览编号", "Redacted Preview ID"))


class ProposalsParams(BaseModel):
    """``evolution.proposals`` 查询参数。"""

    model_config = _FORBID

    state: Literal["all", "pending_owner", "approved", "rejected", "rolled_back"] = "all"


class ReleasesParams(BaseModel):
    """``evolution.releases`` 查询参数。"""

    model_config = _FORBID

    plugin_id: str | None = None


class TrajectoriesParams(BaseModel):
    """``evolution.shared_trajectories`` 查询参数。"""

    model_config = _FORBID

    limit: int = Field(50, ge=1, le=200)


def proposal_json(proposal: CapabilityProposal) -> dict[str, Any]:
    """将 ``CapabilityProposal`` 转为对外 JSON 字典。"""
    report = proposal.gate_report
    l2 = report.l2_sandbox_tests
    return {
        "proposal_id": str(proposal.proposal_id),
        "draft_id": str(proposal.draft_id),
        "plugin_id": proposal.plugin_id,
        "version": proposal.version,
        "kind": proposal.kind,
        "title": proposal.title,
        "why_repeated": proposal.why_repeated,
        "permissions": {
            "network": list(proposal.permissions.network),
            "memory_write": list(proposal.permissions.memory_write),
            "effects": list(proposal.permissions.effects),
        },
        "gate_report": {
            "l1_manifest_ok": report.l1_manifest_ok,
            "l2_sandbox_tests": {
                "passed": l2.passed,
                "total": l2.total,
                "failed": l2.failed,
                "duration_ms": l2.duration_ms,
                "summary": l2.summary,
            },
            "l3_eval_closure": report.l3_eval_closure,
            "l3_over_proactive": report.l3_over_proactive,
            "l3_incidents": report.l3_incidents,
            "all_passed": report.all_passed,
            "reasons": list(report.reasons),
        },
        "state": proposal.state,
        "previous_version": proposal.previous_version,
        "created_at": proposal.created_at.isoformat(),
    }


def installed_plugin_json(plugin: InstalledPlugin) -> dict[str, Any]:
    """将 ``InstalledPlugin`` 转为对外 JSON 字典。"""
    return {
        "plugin_id": plugin.plugin_id,
        "version": plugin.version,
        "kind": plugin.kind,
        "isolation": plugin.isolation,
        "enabled": plugin.enabled,
        "source": plugin.source,
        "granted_permissions": {
            "network": list(plugin.granted_permissions.network),
            "memory_write": list(plugin.granted_permissions.memory_write),
            "effects": list(plugin.granted_permissions.effects),
        },
        "installed_at": plugin.installed_at.isoformat(),
        "previous_version": plugin.previous_version,
    }


def release_json(entry: ReleaseLedgerEntry) -> dict[str, Any]:
    """将版本链记录转为对外 JSON 字典。"""
    return {
        "release_id": entry.release_id,
        "plugin_id": entry.plugin_id,
        "version": entry.version,
        "kind": entry.kind,
        "isolation": entry.isolation,
        "proposal_id": str(entry.proposal_id),
        "previous_version": entry.previous_version,
        "state": entry.state,
        "installed_at": entry.installed_at.isoformat(),
        "retired_at": entry.retired_at.isoformat() if entry.retired_at else None,
    }


def preview_json(preview: SharedTrajectoryPreview) -> dict[str, Any]:
    """将脱敏分享预览转为对外 JSON 字典。"""
    return {
        "preview_id": preview.preview_id,
        "message_ids": list(preview.message_ids),
        "turns": [
            {
                "role": t.role,
                "redacted_text": t.redacted_text,
                "replacements_count": t.replacements_count,
            }
            for t in preview.turns
        ],
        "redacted_entities": preview.redacted_entities,
        "expires_at": preview.expires_at.isoformat(),
    }


def trajectory_json(record: SharedTrajectoryRecord) -> dict[str, Any]:
    """将已确认分享的脱敏轨迹转为对外 JSON 字典。"""
    return {
        "trajectory_id": record.trajectory_id,
        "preview_id": record.preview_id,
        "message_ids": list(record.message_ids),
        "turns": [
            {
                "role": t.role,
                "redacted_text": t.redacted_text,
                "replacements_count": t.replacements_count,
            }
            for t in record.turns
        ],
        "redacted_entities": record.redacted_entities,
        "shared_at": record.shared_at.isoformat(),
    }


def _cmd_spec(
    name: str,
    model: type[BaseModel],
    handler: Callable[[Scope, BaseModel, CommandContext], Awaitable[CommandResult]],
    *,
    title: tuple[str, str],
    change: Change,
    touches: frozenset[Protected],
    list_query: str,
) -> CommandSpec:
    """构造带双语声明式表单的进化领域命令规范。"""
    form = replace(form_from_model(model, section=SECTION), list_query=list_query)
    return CommandSpec(
        name=name,
        input_model=model,
        handler=handler,
        form=form,
        effect=EffectClass.OWNER_DOMAIN,
        change=change,
        touches=touches,
        undoable=False,
        title={"zh": title[0], "en": title[1]},
    )


def command_specs(service: Callable[[], EvolutionService]) -> tuple[CommandSpec, ...]:
    """返回进化上下文的全部四条领域命令规范。"""

    async def approve(scope: Scope, model: BaseModel, ctx: CommandContext) -> CommandResult:
        """主人批准提议启用新本事。"""
        del ctx
        inp = cast("ProposalTargetInput", model)
        approved = await service().approve_proposal(scope, ProposalId(inp.proposal_id))
        return CommandResult(ok=True, data={"proposal": proposal_json(approved)})

    async def reject(scope: Scope, model: BaseModel, ctx: CommandContext) -> CommandResult:
        """主人拒绝提议。"""
        del ctx
        inp = cast("ProposalTargetInput", model)
        rejected = await service().reject_proposal(scope, ProposalId(inp.proposal_id))
        return CommandResult(ok=True, data={"proposal": proposal_json(rejected)})

    async def rollback(scope: Scope, model: BaseModel, ctx: CommandContext) -> CommandResult:
        """主人一键退回本事的上一版本。"""
        del ctx
        inp = cast("RollbackCapabilityInput", model)
        restored = await service().rollback_capability(scope, inp.plugin_id)
        return CommandResult(ok=True, data={"plugin": installed_plugin_json(restored)})

    async def share(scope: Scope, model: BaseModel, ctx: CommandContext) -> CommandResult:
        """主人确认将脱敏对话预览分享为评测轨迹。"""
        del ctx
        inp = cast("ShareConversationInput", model)
        trajectory_id = await service().confirm_share(scope, preview_id=inp.preview_id)
        return CommandResult(ok=True, data={"trajectory_id": trajectory_id, "preview_id": inp.preview_id})

    return (
        _cmd_spec(
            "evolution.approve_proposal", ProposalTargetInput, approve,
            title=("批准启用新本事", "Approve new capability"),
            change="modify", touches=frozenset({"plugin"}), list_query=PROPOSAL_LIST_QUERY,
        ),
        _cmd_spec(
            "evolution.reject_proposal", ProposalTargetInput, reject,
            title=("拒绝新本事提议", "Reject capability proposal"),
            change="modify", touches=frozenset({"plugin"}), list_query=PROPOSAL_LIST_QUERY,
        ),
        _cmd_spec(
            "evolution.rollback_capability", RollbackCapabilityInput, rollback,
            title=("退回本事上一版", "Rollback capability to previous version"),
            change="modify", touches=frozenset({"plugin"}), list_query=RELEASE_LIST_QUERY,
        ),
        _cmd_spec(
            "evolution.share_conversation", ShareConversationInput, share,
            title=("确认分享脱敏对话", "Confirm sharing redacted conversation"),
            change="create", touches=frozenset({"setting"}), list_query=TRAJECTORY_LIST_QUERY,
        ),
    )


def query_specs(service: Callable[[], EvolutionService]) -> tuple[QuerySpec, ...]:
    """返回进化上下文的全部三条只读查询规范。"""

    async def proposals(scope: Scope, model: BaseModel) -> dict[str, Any]:
        """按状态列出本主人的能力提议。"""
        params = cast("ProposalsParams", model)
        items = await service().list_proposals(scope)
        if params.state != "all":
            items = [p for p in items if p.state == params.state]
        return {"proposals": [proposal_json(p) for p in items]}

    async def releases(scope: Scope, model: BaseModel) -> dict[str, Any]:
        """列出本主人的能力版本链记录。"""
        params = cast("ReleasesParams", model)
        items = await service().list_releases(scope, plugin_id=params.plugin_id)
        return {"releases": [release_json(e) for e in items]}

    async def trajectories(scope: Scope, model: BaseModel) -> dict[str, Any]:
        """列出本主人已确认分享的脱敏轨迹。"""
        params = cast("TrajectoriesParams", model)
        items = await service().list_shared_trajectories(scope, limit=params.limit)
        return {"trajectories": [trajectory_json(t) for t in items]}

    return (
        QuerySpec(name=PROPOSAL_LIST_QUERY, params_model=ProposalsParams, handler=proposals),
        QuerySpec(name=RELEASE_LIST_QUERY, params_model=ReleasesParams, handler=releases),
        QuerySpec(name=TRAJECTORY_LIST_QUERY, params_model=TrajectoriesParams, handler=trajectories),
    )


__all__ = [
    "PROPOSAL_LIST_QUERY",
    "RELEASE_LIST_QUERY",
    "SECTION",
    "TRAJECTORY_LIST_QUERY",
    "ProposalTargetInput",
    "ProposalsParams",
    "ReleasesParams",
    "RollbackCapabilityInput",
    "ShareConversationInput",
    "TrajectoriesParams",
    "command_specs",
    "installed_plugin_json",
    "preview_json",
    "proposal_json",
    "query_specs",
    "release_json",
    "trajectory_json",
]
