"""管家内置「跨节点自我排查（diagnose_trace）」与「受控造匠/发布回退（forge_artisan）」工具处理函数。

- ``diagnose_trace``（只读）：只诊断调用者本人的 trace/transcript，管理员也只看自己的（执行现场只给
  本人看，ADR 0030 第 3 条、ADR 0035 第 7 条）；不代表员工的调用一律拒绝；经三态
  ``TranscriptReader`` 透明回读本地/跨节点/对象存储脱敏日志，并提供确定性根因摘要；
- ``forge_artisan``（管理员强权限）：把 ``ArtisanForgeService`` 与 ``ReleaseLedgerService`` 暴露为
  对话内可控工具，强制走 L-Control 强类型代码修改、L-Content Hook 护栏、L1/L2/L3 门禁、审核与回退；
  造匠默认关着（回「造匠没有开放」），打开时发布也一律拒绝（要经进化流水线）。
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, Literal

from server.kernel.errors import InvalidRequestError, NotFoundError, PermissionDeniedError

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable

    from server.contexts.evolution.forge.models import ReleaseLayer
    from server.contexts.steward.butler.turn import ButlerTurn
    from server.kernel.owner.tenancy import Principal
    from server.kernel.telemetry.transcripts.models import TranscriptIndexRecord
    from server.platform import Platform

    ForgeOp = Callable[[Platform, Principal, dict[str, Any]], Awaitable[dict[str, Any]]]


def _require_str(args: dict[str, Any], key: str) -> str:
    """读取必填非空字符串参数。"""
    val = args.get(key)
    if not isinstance(val, str) or not val.strip():
        raise InvalidRequestError(f"缺少必填字符串参数：{key}")
    return val.strip()


def _is_admin(turn: ButlerTurn) -> bool:
    """判断当前调用方是否具备租户管理员或平台管理员权限。"""
    return turn.who.role in ("tenant_admin", "platform_admin")


def _span_brief(r: TranscriptIndexRecord) -> dict[str, Any]:
    """失败列表里一条 span 的摘要。"""
    return {
        "trace_id": r.trace_id,
        "span_id": r.span_id,
        "kind": r.kind,
        "node_id": r.node_id,
        "status": r.status,
        "error_code": r.error_code,
        "line_count": r.line_count,
        "created_at": r.created_at.isoformat(),
    }


def _span_node(r: TranscriptIndexRecord) -> dict[str, Any]:
    """一条 trace 下单个 span 的节点视图。"""
    return {
        "span_id": r.span_id,
        "parent_span_id": r.parent_span_id,
        "kind": r.kind,
        "node_id": r.node_id,
        "status": r.status,
        "error_code": r.error_code,
        "line_count": r.line_count,
        "archived": r.archived_at is not None,
    }


async def _own_spans(
    platform: Platform, tenant: str, user_id: str, trace_id: str,
) -> list[TranscriptIndexRecord]:
    """一条 trace 下只属于本人的 span：查询按人过滤，取回后再按人核一遍。"""
    rows = await platform.store.transcript_store.list_for_trace(tenant, trace_id, user_id=user_id)
    return [r for r in rows if r.user_id == user_id]


async def _read_own_transcript(
    platform: Platform, tenant: str, user_id: str, args: dict[str, Any],
) -> dict[str, Any]:
    """按行号回读本人的一条 transcript；不是本人的与不存在的一样报找不到。"""
    span_id = _require_str(args, "span_id")
    rec = await platform.store.transcript_store.get(tenant, span_id)
    if rec.user_id != user_id:
        raise NotFoundError(f"未找到可访问的 Transcript：{span_id}")
    raw_mode = args.get("mode") or "compact"
    if raw_mode not in ("compact", "full"):
        # 写错的模式报错，不悄悄退回 compact
        raise InvalidRequestError(f"无效的读取模式：{raw_mode}（只认 compact、full）")
    mode: Literal["compact", "full"] = "full" if raw_mode == "full" else "compact"
    start_line = max(1, int(args.get("start_line") or 1))
    end_raw = args.get("end_line")
    end_line = int(end_raw) if end_raw is not None else start_line + 79
    page = await platform.transcripts.read(
        tenant, span_id, user_id=user_id, mode=mode, start_line=start_line, end_line=end_line,
    )
    return {
        "span_id": span_id,
        "trace_id": rec.trace_id,
        "mode": mode,
        "source": page.source,
        "total_lines": page.total_lines,
        "lines": list(page.lines),
    }


def _is_failure_line(entry: dict[str, Any]) -> bool:
    """transcript 的一行是不是失败或错误步骤。"""
    return entry.get("status") in ("error", "failed", "cancelled") or entry.get("kind") in (
        "error", "turn_failed", "turn_suspended"
    )


async def _summarize_own_root_cause(
    platform: Platform, tenant: str, user_id: str, trace_id: str,
) -> dict[str, Any]:
    """在本人的 span 里找失败步骤，给出确定性根因摘要。"""
    rows = await _own_spans(platform, tenant, user_id, trace_id)
    if not rows:
        raise NotFoundError(f"未找到 trace {trace_id} 的 Transcript 记录")
    findings: list[dict[str, Any]] = []
    for rec in rows:
        page = await platform.transcripts.read(
            tenant, rec.span_id, user_id=user_id, mode="compact", start_line=1, end_line=200,
        )
        for idx, entry in enumerate(page.lines, start=1):
            if not _is_failure_line(entry):
                continue
            findings.append({
                "span_id": rec.span_id,
                "kind": rec.kind,
                "node_id": rec.node_id,
                "line": idx,
                "event_kind": entry.get("kind"),
                "status": entry.get("status"),
                "payload": entry.get("payload"),
                "truncated_fields": entry.get("truncated_fields", []),
            })
    return {
        "trace_id": trace_id,
        "span_count": len(rows),
        "finding_count": len(findings),
        "findings": findings[:25],
        "next_step_hint": (
            "如需查看某条异常完整入参或堆栈，请用 diagnose_trace(op='read_transcript', mode='full') 按行号回读"
            if findings else "未发现明显失败/错误步骤"
        ),
    }


async def run_diagnose_trace(
    platform: Platform, turn: ButlerTurn, args: dict[str, Any],
) -> dict[str, Any]:
    """执行跨节点 Transcript 自排查工具（只读，只看调用者本人的轨迹，管理员也一样）。

    Raises:
        PermissionDeniedError: 调用者不代表员工（没有「本人」可查）。
        NotFoundError: 要读的 transcript 不存在或不是本人的。
    """
    tenant = turn.who.require_tenant()
    user_id = turn.who.user_id
    if user_id is None:
        raise PermissionDeniedError("执行记录只给本人看，要以员工本人身份调用")
    op = _require_str(args, "op")

    if op == "list_failed":
        limit = max(1, min(int(args.get("limit") or 20), 50))
        # 按人过滤放进查询里，条数上限才是本人的条数；取回后再按人核一遍
        failed = await platform.store.transcript_store.list_failed(
            tenant, user_id=user_id, limit=limit,
        )
        return {"items": [_span_brief(r) for r in failed if r.user_id == user_id]}
    if op == "list_spans":
        trace_id = _require_str(args, "trace_id")
        spans = await _own_spans(platform, tenant, user_id, trace_id)
        return {"trace_id": trace_id, "spans": [_span_node(r) for r in spans]}
    if op == "read_transcript":
        return await _read_own_transcript(platform, tenant, user_id, args)
    if op == "summarize_root_cause":
        trace_id = _require_str(args, "trace_id")
        return await _summarize_own_root_cause(platform, tenant, user_id, trace_id)
    raise InvalidRequestError(f"不支持的自排查操作：{op}")


def _release_layer(args: dict[str, Any]) -> ReleaseLayer:
    """读取发布层级参数（缺省 ``artisan``），只接受三层之一。"""
    layer_str = str(args.get("layer") or "artisan")
    if layer_str == "artisan":
        return "artisan"
    if layer_str == "forge":
        return "forge"
    if layer_str == "kernel":
        return "kernel"
    raise InvalidRequestError(f"无效发布层级：{layer_str}")


async def _forge_create_draft(platform: Platform, who: Principal, args: dict[str, Any]) -> dict[str, Any]:
    """建一个全新的造匠草稿。"""
    rec = await platform.forge.create_draft(
        who,
        package_name=_require_str(args, "package_name"),
        description=_require_str(args, "description"),
        entry=str(args.get("entry") or "main").strip(),
        display_name=str(args["display_name"]).strip() if args.get("display_name") else None,
    )
    return rec.model_dump(mode="json")


async def _forge_checkout_draft(platform: Platform, who: Principal, args: dict[str, Any]) -> dict[str, Any]:
    """从已发布版本检出草稿。"""
    rec = await platform.forge.checkout_draft(
        who,
        package_name=_require_str(args, "package_name"),
        version=str(args["version"]).strip() if args.get("version") else None,
    )
    return rec.model_dump(mode="json")


async def _forge_control_mutate(platform: Platform, who: Principal, args: dict[str, Any]) -> dict[str, Any]:
    """L-Control：强类型代码工具改 ``xuanpu.yaml``。"""
    draft_id = _require_str(args, "draft_id")
    action = _require_str(args, "action").removeprefix("forge_")
    raw_params = args.get("params")
    params: dict[str, Any] = dict(raw_params) if isinstance(raw_params, dict) else {}
    res = await platform.forge.apply_control(who, draft_id, action, params)
    return {"summary": res.summary, "version": res.manifest.metadata.version, "diff": res.diff}


async def _forge_content_patch(platform: Platform, who: Principal, args: dict[str, Any]) -> dict[str, Any]:
    """L-Content：受控内容补丁。"""
    draft_id = _require_str(args, "draft_id")
    patches = args.get("patches")
    if not isinstance(patches, list) or not patches:
        raise InvalidRequestError("content_patch 需要非空 patches 列表")
    res = await platform.forge.apply_content_patches(who, draft_id, patches)
    return {
        "ok": res.ok, "message": res.message,
        "diffs": res.diffs, "post_checks": list(res.post_checks),
    }


async def _forge_diff(platform: Platform, who: Principal, args: dict[str, Any]) -> dict[str, Any]:
    """草稿相对基线的全部文件 diff。"""
    draft_id = _require_str(args, "draft_id")
    return {"draft_id": draft_id, "diffs": await platform.forge.list_diff(who, draft_id)}


async def _forge_run_gates(platform: Platform, who: Principal, args: dict[str, Any]) -> dict[str, Any]:
    """依次跑 L1、L2、L3，前一级不过就停。"""
    return await platform.forge.run_gates(who, _require_str(args, "draft_id"))


async def _forge_review(platform: Platform, who: Principal, args: dict[str, Any]) -> dict[str, Any]:
    """审核草稿（作者本人不能批准）。"""
    reviewed = await platform.forge.review_draft(
        who,
        _require_str(args, "draft_id"),
        summary=_require_str(args, "summary"),
        approved=bool(args.get("approved")),
    )
    return reviewed.model_dump(mode="json")


async def _forge_publish(platform: Platform, who: Principal, args: dict[str, Any]) -> dict[str, Any]:
    """发布草稿：服务层一律拒绝（造匠发布要经进化流水线）。"""
    draft, node = await platform.forge.publish_draft(who, _require_str(args, "draft_id"))
    return {"draft": draft.model_dump(mode="json"), "release": node.model_dump(mode="json")}


def _release_mode(
    args: dict[str, Any], *, default: Literal["retired", "revoked"],
) -> Literal["retired", "revoked"]:
    """读 ``mode``：没给取默认值；只认 ``retired`` 与 ``revoked``，别的值报错而不是悄悄当成默认。"""
    raw = args.get("mode")
    if raw is None or raw == "":
        return default
    if raw == "retired":
        return "retired"
    if raw == "revoked":
        return "revoked"
    raise InvalidRequestError(f"无效的发布节点模式：{raw}（只认 retired、revoked）")


async def _forge_list_releases(platform: Platform, who: Principal, args: dict[str, Any]) -> dict[str, Any]:
    """查询某层某目标的发布历史。"""
    layer = _release_layer(args)
    target = _require_str(args, "target_name")
    nodes = await platform.releases.history(who.require_tenant_admin(), layer, target)
    return {"items": [n.model_dump(mode="json") for n in nodes]}


async def _forge_rollback(platform: Platform, who: Principal, args: dict[str, Any]) -> dict[str, Any]:
    """把匠人回退到历史发布节点。"""
    pkg = _require_str(args, "package_name")
    to_release_id = _require_str(args, "to_release_id")
    mode = _release_mode(args, default="retired")
    node = await platform.forge.rollback_artisan(who, pkg, to_release_id=to_release_id, mode=mode)
    return node.model_dump(mode="json")


async def _forge_disable(platform: Platform, who: Principal, args: dict[str, Any]) -> dict[str, Any]:
    """禁用或熔断当前生效节点。"""
    layer = _release_layer(args)
    target = _require_str(args, "target_name")
    revoke = _release_mode(args, default="revoked") == "revoked"
    disabled = await platform.releases.disable(
        who.require_tenant_admin(), layer=layer, target_name=target, revoke=revoke,
    )
    return {"disabled": disabled.model_dump(mode="json")}


_FORGE_OPS: dict[str, ForgeOp] = {
    "create_draft": _forge_create_draft,
    "checkout_draft": _forge_checkout_draft,
    "control_mutate": _forge_control_mutate,
    "content_patch": _forge_content_patch,
    "diff": _forge_diff,
    "run_gates": _forge_run_gates,
    "review": _forge_review,
    "publish": _forge_publish,
    "list_releases": _forge_list_releases,
    "rollback": _forge_rollback,
    "disable": _forge_disable,
}
"""``forge_artisan`` 的操作名到处理函数。"""


async def run_forge_artisan(
    platform: Platform, turn: ButlerTurn, args: dict[str, Any],
) -> dict[str, Any]:
    """在对话内受控调用造匠工作坊（L-Control / L-Content / 门禁 / 审核）与发布节点管理。

    造匠关着（``v1.baseline.forge_enabled=false``）时先于一切检查直接回「造匠没有开放」。

    Raises:
        PermissionDeniedError: 调用者不是管理员。
        InvalidRequestError: 操作名或参数不合法。
    """
    if not platform.baseline.forge_enabled:
        return {"ok": False, "message": "造匠没有开放"}
    if not _is_admin(turn):
        raise PermissionDeniedError("造匠与发布节点管理仅限租户管理员操作")
    op = _require_str(args, "op")
    handler = _FORGE_OPS.get(op)
    if handler is None:
        raise InvalidRequestError(f"不支持的造匠操作：{op}")
    return await handler(platform, turn.who, args)
