"""工具与技能调用的可读中文名称与脱敏参数摘要（用于执行 DAG 与小院经过展示）。

只做纯函数格式化，不修改 ``xp_trace_span`` 里的脱敏元数据；供 ``/v1/traces/{id}/audit-summaries``
与审批详情卡片按本人归属即时渲染，让员工一眼看懂「调了什么能力、搜了/查了什么内容」。
"""

from __future__ import annotations

import json
import re
from typing import Any
from urllib.parse import urlparse

_SECRET_KEY_RE = re.compile(
    r"(token|secret|password|passwd|api[_-]?key|authorization|cookie|credential|private[_-]?key)",
    re.IGNORECASE,
)
_INLINE_SECRET_RE = re.compile(
    r'(["\']?(?:token|secret|password|passwd|api[_-]?key|authorization|cookie|credential|private[_-]?key)'
    r'["\']?\s*[:=]\s*)(["\']?[^,\s}\]]+["\']?)',
    re.IGNORECASE,
)
_SPACE_RE = re.compile(r"\s+")

TOOL_LABELS: dict[str, str] = {
    # 管家工具
    "read_personal": "查资料 / 读文档",
    "act_personal": "私域办理 / 归档",
    "propose": "拟定确认卡",
    "list_artisans": "查看可用匠人",
    "dispatch_artisan": "派工匠人",
    "dispatch_group": "多匠人编排",
    "check_dispatch": "检查派工进展",
    "check_group": "检查编组进展",
    "update_task_board": "更新编排任务板",
    "diagnose_trace": "执行诊断",
    "forge_artisan": "造匠工作坊",
    "answer_pending": "转交员工答复",
    "answer_artisan": "代答匠人",
    "rate_divergence": "会诊分歧比对",
    "cancel_dispatch": "取消派工",
    "cancel_group": "取消编组",
    "ask_user": "向员工提问",
    "extend_turn": "放宽处理时限",
    "raise_budget": "调整本次预算",
    # 内核与匠人通用工具
    "search_skills": "查找可用技能",
    "call_skill": "调用子技能",
    "read_skill": "读取技能指南",
    "run_script": "执行沙盒脚本",
    "await_skills": "等待子技能返回",
    "join_skill": "汇聚子技能结果",
    "wait_peer": "等待协作匠人",
    "wait_any": "等待子任务返回",
    # 常见联网 / 技能 / 匠人名
    "web_search": "联网搜索",
    "api__web__searchWeb": "联网搜索",
    "api__web__fetchWebpage": "抓取网页正文",
    "deep-research": "深度调研",
    "web-search": "网页搜索",
    "web-fetch": "网页精读",
    "web-research": "联网调研匠人",
    "doc-analyst": "文档与数据分析匠人",
    "analyze": "文档深度分析",
    "travel-planner": "出行规划匠人",
}

_PERSONAL_READ_LABELS: dict[str, str] = {
    "today": "查今日日程与待办",
    "todos": "查待办列表",
    "events": "查日程安排",
    "reminders": "查提醒列表",
    "files": "查工作台文件",
    "file_outline": "扫描文档大纲",
    "file_search": "检索文档内容",
    "file_content": "读取文档内容",
    "people_search": "查通讯录人脉",
    "person_detail": "查联系人详情",
    "orgs_search": "查关联公司",
    "matters": "查关联项目",
    "records_search": "查往来与会议记录",
    "entity_graph": "查关联知识图谱",
    "matter_people": "查项目关联人脉",
    "knowledge": "查个人知识库",
    "hybrid_recall": "跨源知识回忆",
    "dispatches": "查派工记录",
    "work_tasks": "查工作任务",
    "followups": "查待跟进事项",
}

_PERSONAL_ACT_LABELS: dict[str, str] = {
    "capture_bundle": "整理归档",
    "save_note_file": "生成并保存文档",
    "append_personal_file": "增量续写文档",
    "patch_personal_file": "局部修订文档",
    "classify_file": "归类工作台文件",
    "create_todo": "新建待办",
    "update_todo": "更新待办",
    "complete_todo": "完成待办",
    "reopen_todo": "重开待办",
    "delete_todo": "移出待办",
    "create_event": "新建日程",
    "update_event": "更新日程",
    "cancel_event": "取消日程",
    "create_reminder": "新建提醒",
    "cancel_reminder": "取消提醒",
    "create_matter": "新建项目事项",
    "update_matter": "更新项目事项",
    "act_followup": "处理业务跟进",
    "merge_people": "合并重复联系人",
}


def _clean_text(value: Any, max_len: int = 56) -> str:
    """折叠空白并截断到适合节点卡片展示的长度。"""
    text = _SPACE_RE.sub(" ", str(value or "")).strip()
    if len(text) <= max_len:
        return text
    return text[: max_len - 1] + "…"


def _short_url(url: str) -> str:
    """提取域名与精简路径，便于用户在 DAG 节点里判断抓取来源。"""
    cleaned = url.strip()
    try:
        parsed = urlparse(cleaned)
    except ValueError:
        return _clean_text(cleaned, 48)
    host = parsed.netloc or ""
    path = parsed.path.strip("/")
    if not host:
        return _clean_text(cleaned, 48)
    combined = f"{host}/{path}" if path else host
    return _clean_text(combined, 48)


def friendly_tool_name(raw_name: str) -> str:
    """把内部工具/技能名转为简洁易懂的中文名。"""
    name = raw_name.strip()
    if not name:
        return "执行步骤"
    if name in TOOL_LABELS:
        return TOOL_LABELS[name]
    if name.startswith(("api__", "mcp__")):
        parts = [p for p in name.split("__") if p]
        if len(parts) >= 3:
            service, action = parts[1], parts[2]
            if service == "web" and "search" in action.lower():
                return "联网搜索"
            if service == "web" and "fetch" in action.lower():
                return "抓取网页正文"
            return f"{service} · {action}"
    return name


def summarize_mapping(args: dict[str, Any], *, max_len: int = 64) -> str:
    """从通用参数字典提取最多两项脱敏标量摘要（自动展开常见 body/args 包装层）。"""
    unwrapped = _unwrap_payload(args)
    pairs: list[str] = []
    for key, val in unwrapped.items():
        if _SECRET_KEY_RE.search(key):
            continue
        if val is None or val == "" or isinstance(val, (dict, list)):
            continue
        pairs.append(f"{key}: {_clean_text(val, 28)}")
        if len(pairs) >= 2:
            break
    return _clean_text(" · ".join(pairs), max_len)


def _parse_json_dict(raw: str | None) -> dict[str, Any] | None:
    """尝试把工具入参解析为 JSON 对象。"""
    if not raw or not raw.strip():
        return None
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError:
        return None
    return parsed if isinstance(parsed, dict) else None


def _unwrap_payload(args: dict[str, Any] | None) -> dict[str, Any]:
    """展开 OpenAPI/子技能常见的嵌套体（如 ``body`` / ``args`` / ``params``）。"""
    if not args:
        return {}
    merged = dict(args)
    for wrapper in ("body", "args", "params", "payload"):
        nested = args.get(wrapper)
        if isinstance(nested, dict):
            for k, v in nested.items():
                merged.setdefault(k, v)
    return merged


def _summarize_web_tool(name: str, args: dict[str, Any] | None, raw: str | None) -> dict[str, str]:
    """联网搜索与网页抓取工具的参数摘要。"""
    lower = name.lower()
    data = _unwrap_payload(args)
    if "fetch" in lower:
        url = str(data.get("url") or data.get("link") or data.get("href") or "").strip()
        return {"label": "抓取网页正文", "params": f"读 {_short_url(url)}" if url else ""}
    query = str(
        data.get("query") or data.get("q") or data.get("keywords") or data.get("ori_question") or ""
    ).strip()
    if not query and raw and not raw.lstrip().startswith(("{", "[")):
        query = _INLINE_SECRET_RE.sub(r"\1***", raw.strip())
    return {"label": "联网搜索", "params": f"搜「{_clean_text(query, 44)}」" if query else ""}


_BUTLER_REF_LABELS: dict[str, str] = {
    "references/personal-ops.md": "个人空间与长文档手册",
    "references/orchestration.md": "匠人编排与编组手册",
    "references/wakeup-review.md": "唤醒复核与会诊手册",
    "references/ops-and-forge.md": "排障与造匠手册",
}


def _summarize_skill_tool(name: str, args: dict[str, Any] | None) -> dict[str, str]:
    """内核技能调度类工具（call_skill / search_skills / read_skill / run_script）。"""
    raw = args or {}
    data = _unwrap_payload(args)
    if name == "call_skill":
        skill = str(raw.get("skill_id") or raw.get("skill") or raw.get("name") or "").strip()
        label = f"调用 · {friendly_tool_name(skill)}" if skill else "调用子技能"
        prompt = str(
            data.get("query") or data.get("input") or data.get("message")
            or data.get("instruction") or data.get("prompt") or raw.get("reason") or ""
        ).strip()
        return {"label": label, "params": f"「{_clean_text(prompt, 44)}」" if prompt else ""}
    if name == "search_skills":
        query = str(data.get("query") or data.get("keyword") or data.get("q") or "").strip()
        return {"label": "查找可用技能", "params": f"搜「{_clean_text(query, 44)}」" if query else ""}
    if name == "read_skill":
        path = str(data.get("path") or "").strip()
        if path in _BUTLER_REF_LABELS:
            return {"label": "查阅专项手册", "params": _BUTLER_REF_LABELS[path]}
        skill = str(data.get("skill_id") or data.get("skill") or data.get("name") or "").strip()
        if skill == "butler":
            return {"label": "查阅专项手册", "params": "管家操作指南"}
        return {"label": "读取技能指南", "params": friendly_tool_name(skill) if skill else ""}
    script = str(data.get("script") or data.get("path") or data.get("command") or "").strip()
    return {"label": "执行沙盒脚本", "params": _clean_text(script, 48) if script else ""}


def _summarize_personal_tool(name: str, args: dict[str, Any] | None) -> dict[str, str]:
    """管家私域读写与派工工具的参数摘要。"""
    data = args or {}
    if name == "read_personal":
        kind = str(data.get("kind") or "").strip()
        label = _PERSONAL_READ_LABELS.get(kind, "查资料 / 读文档")
        detail = str(data.get("query") or data.get("name") or data.get("item_id") or "").strip()
        if kind == "file_content" and data.get("start_line"):
            end = data.get("end_line") or "末"
            detail = f"第 {data['start_line']}-{end} 行" + (f" · {detail}" if detail else "")
        return {"label": label, "params": _clean_text(detail, 48) if detail else ""}
    if name == "act_personal":
        action = str(data.get("action") or "").strip()
        label = _PERSONAL_ACT_LABELS.get(action, "私域办理 / 归档")
        detail = str(data.get("title") or data.get("name") or data.get("category") or "").strip()
        if not detail and isinstance(data.get("bundle"), dict):
            rec = data["bundle"].get("record")
            if isinstance(rec, dict):
                detail = str(rec.get("title") or "").strip()
        return {"label": label, "params": _clean_text(detail, 48) if detail else ""}
    if name == "dispatch_artisan":
        pkg = str(data.get("package") or "").strip()
        instr = str(data.get("instruction") or "").strip()
        label = f"派工 · {friendly_tool_name(pkg)}" if pkg else "派工匠人"
        return {"label": label, "params": _clean_text(instr, 46) if instr else ""}
    if name == "update_task_board":
        focus = str(data.get("focus") or data.get("title") or "").strip()
        return {"label": "更新编排任务板", "params": _clean_text(focus, 46) if focus else ""}
    return {"label": friendly_tool_name(name), "params": summarize_mapping(data)}


def summarize_tool_call(name: str, raw_arguments: str | None) -> dict[str, str]:
    """按工具名与原始入参生成中文显示名与脱敏关键参数摘要。"""
    args = _parse_json_dict(raw_arguments)
    lower = name.lower()
    if name in ("web_search", "api__web__searchWeb", "api__web__fetchWebpage") or (
        "web" in lower and ("search" in lower or "fetch" in lower)
    ):
        return _summarize_web_tool(name, args, raw_arguments)
    if name in ("call_skill", "search_skills", "read_skill", "run_script"):
        return _summarize_skill_tool(name, args)
    if name in ("read_personal", "act_personal", "dispatch_artisan", "update_task_board"):
        return _summarize_personal_tool(name, args)
    if args:
        params = summarize_mapping(args)
    elif raw_arguments and not raw_arguments.lstrip().startswith(("{", "[")):
        params = _clean_text(_INLINE_SECRET_RE.sub(r"\1***", raw_arguments), 48)
    else:
        params = ""
    return {"label": friendly_tool_name(name), "params": params}
