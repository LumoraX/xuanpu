"""审批挂起详情提取、脱敏摘要与系统重试判定（R7）。

- ``system_retry`` 属于内核遇到模型网关瞬时错误时的内部重试挂起，由平台自动重试或中止，
  不作为人工审批打扰员工。
- 真实工具审批（effect gate / 表单确认）提取目标工具显示名与脱敏后的关键参数，让员工在
  小院与对话卡片里一眼看清需要确认的具体内容，并支持就地同意或拒绝。
"""

from __future__ import annotations

import json
import re
from typing import TYPE_CHECKING, Any, Literal

from server.kernel.errors import PlatformError
from server.kernel.runtime.session_history import pending_suspension
from server.kernel.telemetry.tracing.tool_summary import friendly_tool_name, summarize_mapping
from spec.localization import display_name_for

if TYPE_CHECKING:
    from collections.abc import Sequence

    from server.kernel.owner.tenancy import Principal
    from server.platform import Platform

_SECRET_KEY_RE = re.compile(
    r"(token|secret|password|passwd|api[_-]?key|authorization|cookie|credential|private[_-]?key)",
    re.IGNORECASE,
)
_INLINE_SECRET_RE = re.compile(
    r'(["\']?(?:token|secret|password|passwd|api[_-]?key|authorization|cookie|credential|private[_-]?key)'
    r'["\']?\s*[:=]\s*)(["\']?[^,\s}\]]+["\']?)',
    re.IGNORECASE,
)
_REASON_LABELS = {
    "permission": "外部操作确认",
    "tool_approval": "外部操作确认",
    "approval": "操作确认",
    "effect_gate": "敏感写操作确认",
    "form": "需要补充表单信息",
    "tool_outcome_unknown": "外部操作结果核实",
    "system_retry": "服务瞬时异常重试",
}


def is_system_retry_only(requests: Sequence[dict[str, Any]]) -> bool:
    """挂起列表非空且全部为内核内部 ``system_retry`` 时返回 True。"""
    return bool(requests) and all(
        isinstance(item, dict) and item.get("reason") == "system_retry"
        for item in requests
    )


def build_retry_resolutions(
    requests: Sequence[dict[str, Any]], *, action: Literal["retry", "abort"],
) -> dict[str, dict[str, str]]:
    """为 ``system_retry`` 挂起请求构造内核所需的 ``action`` 决议字典。"""
    out: dict[str, dict[str, str]] = {}
    for item in requests:
        req_id = item.get("request_id")
        if isinstance(req_id, str) and req_id:
            out[req_id] = {"action": action}
    return out


def build_decision_resolutions(
    requests: Sequence[dict[str, Any]], *, approved: bool, reason: str = "",
) -> dict[str, dict[str, Any]]:
    """将员工的同意/拒绝决定映射为内核 ``Resume`` 所需的决议字典。"""
    out: dict[str, dict[str, Any]] = {}
    for item in requests:
        req_id = item.get("request_id")
        if not isinstance(req_id, str) or not req_id:
            continue
        if item.get("reason") == "system_retry":
            out[req_id] = {"action": "retry" if approved else "abort"}
        else:
            payload: dict[str, Any] = {"granted": approved}
            if not approved and reason.strip():
                payload["reason"] = reason.strip()[:300]
            out[req_id] = payload
    return out


def _redact_dict(mapping: dict[str, Any], *, depth: int = 0) -> dict[str, Any]:
    """对字典键做递归脱敏并返回新字典。"""
    return {
        str(k): _redact(v, key=str(k), depth=depth + 1)
        for k, v in list(mapping.items())[:20]
    }


def _redact(value: Any, *, key: str = "", depth: int = 0) -> Any:
    """递归脱敏敏感键并裁剪超长字符串，避免把凭据或巨型正文暴露到审批卡片。"""
    if key and _SECRET_KEY_RE.search(key):
        return "***"
    if depth >= 4:
        return "…"
    if isinstance(value, dict):
        return _redact_dict(value, depth=depth)
    if isinstance(value, list):
        return [_redact(v, depth=depth + 1) for v in value[:12]]
    if isinstance(value, str):
        cleaned = value.strip()
        return cleaned if len(cleaned) <= 240 else cleaned[:239] + "…"
    return value


def _parse_arguments(raw: Any) -> dict[str, Any] | list[Any] | str | None:
    """解析工具入参（dict、list 或 JSON 字符串）并做脱敏。"""
    if raw is None:
        return None
    if isinstance(raw, dict):
        return _redact_dict(raw)
    if isinstance(raw, list):
        return [_redact(v, depth=1) for v in raw[:12]]
    if isinstance(raw, str):
        stripped = raw.strip()
        if not stripped:
            return None
        try:
            parsed = json.loads(stripped)
            if isinstance(parsed, dict):
                return _redact_dict(parsed)
            if isinstance(parsed, list):
                return [_redact(v, depth=1) for v in parsed[:12]]
        except json.JSONDecodeError:
            pass
        sanitized = _INLINE_SECRET_RE.sub(r"\1***", stripped)
        return sanitized if len(sanitized) <= 240 else sanitized[:239] + "…"
    return None


def describe_pending_requests(
    requests: Sequence[dict[str, Any]],
    *,
    tool_labels: dict[str, Any] | None = None,
    locale: str = "zh-CN",
) -> list[dict[str, Any]]:
    """把会话或任务的原始挂起项整理为面向员工的结构化审批详情。"""
    described: list[dict[str, Any]] = []
    for item in requests:
        if not isinstance(item, dict):
            continue
        req_id = str(item.get("request_id") or "")
        reason = str(item.get("reason") or "tool_approval")
        raw_detail = item.get("detail")
        detail: dict[str, Any] = raw_detail if isinstance(raw_detail, dict) else {}
        if reason == "system_retry":
            err_kind = str(detail.get("kind") or "ServerError")
            f_class = str(detail.get("failure_class") or "provider_internal")
            described.append({
                "request_id": req_id,
                "reason": reason,
                "reason_label": _REASON_LABELS["system_retry"],
                "kind": "system_retry",
                "target": err_kind,
                "display_name": "模型服务异常重试",
                "summary": f"上游服务暂时异常（{err_kind} / {f_class}），可重试或中止",
                "arguments": _redact(detail),
            })
            continue
        target = str(detail.get("target") or detail.get("tool") or detail.get("name") or "")
        localized = (
            display_name_for(tool_labels.get(target), locale)
            if tool_labels and target
            else None
        )
        shown = (
            str(detail.get("display_name") or "").strip()
            or localized
            or (friendly_tool_name(target) if target else "待确认操作")
        )
        raw_args = detail.get("args")
        if raw_args is None:
            raw_args = detail.get("arguments")
        if raw_args is None:
            raw_args = detail.get("input") or detail.get("params")
        args = _parse_arguments(raw_args)
        summary = ""
        if isinstance(detail.get("summary"), str) and detail["summary"].strip():
            summary = detail["summary"].strip()[:160]
        elif isinstance(args, dict):
            summary = summarize_mapping(args, max_len=120)
        elif isinstance(args, str):
            summary = args[:120]
        described.append({
            "request_id": req_id,
            "reason": reason,
            "reason_label": _REASON_LABELS.get(reason, "需要你确认"),
            "kind": "form" if reason == "form" else "tool",
            "target": target,
            "display_name": shown,
            "summary": summary,
            "arguments": args,
        })
    return described


def format_approval_question(artisan_name: str, details: Sequence[dict[str, Any]]) -> str:
    """生成带具体操作名与关键参数的确认提示文案（保留「待确认」语义）。"""
    if not details:
        return f"「{artisan_name}」有一项操作需要你确认，请在待确认里处理。"
    first = details[0]
    if first.get("kind") == "system_retry":
        reason_hint = first.get("summary") or "可重试"
        return (
            f"「{artisan_name}」遇到上游模型服务暂时异常（{reason_hint}），"
            "请在待确认里选择重试或中止。"
        )
    parts: list[str] = []
    for item in details[:3]:
        label = str(item.get("display_name") or item.get("target") or "操作")
        summary = str(item.get("summary") or "").strip()
        parts.append(f"「{label}」（{summary}）" if summary else f"「{label}」")
    more = f"等 {len(details)} 项操作" if len(details) > 3 else ""
    return (
        f"「{artisan_name}」准备执行{'、'.join(parts)}{more}，"
        "需要你确认后继续（可直接点击同意/拒绝或在待确认里处理）。"
    )


async def load_pending_approval_details(
    platform: Platform,
    who: Principal,
    host: str,
    host_ref: str,
    *,
    locale: str = "zh-CN",
) -> list[dict[str, Any]]:
    """按宿主类型读取当前仍挂起的审批详情；宿主不可读或无挂起时返回空列表。"""
    tenant_id = who.require_tenant()
    if host == "session":
        suspension = await pending_suspension(platform.store, tenant_id, host_ref)
        if not suspension.requests:
            return []
        tool_labels: dict[str, Any] | None = None
        try:
            record = await platform.store.get_session(tenant_id, host_ref)
            if record is not None:
                labels = await platform.packages.labels(
                    record.tenant_id, record.package, record.version,
                )
                tool_labels = labels.tools if labels is not None else None
        except PlatformError:
            tool_labels = None
        return describe_pending_requests(
            suspension.requests, tool_labels=tool_labels, locale=locale,
        )
    if host == "task":
        try:
            task = await platform.work_tasks.store.get(who, host_ref)
        except PlatformError:
            return []
        if not task.pending:
            return []
        return describe_pending_requests(task.pending, locale=locale)
    return []
