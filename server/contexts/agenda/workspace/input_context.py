"""在用户输入后给出可确认的本地候选，并保存忽略决定。"""

from __future__ import annotations

import hashlib
import re
from datetime import date, datetime, timedelta
from typing import TYPE_CHECKING, Any
from zoneinfo import ZoneInfo

from server.contexts.agenda.workspace.rules import audit, get_item
from server.kernel.errors import ConflictError

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable

    from server.contexts.agenda.workspace.service import WorkspaceService
    from server.kernel.owner.tenancy import Principal

_DATE = re.compile(r"(?<![0-9])(?:\d{4}-\d{2}-\d{2})(?![0-9])|今天|明天|后天|下周[一二三四五六日天]?")
_WEEK = "一二三四五六日"
_UNCERTAIN = re.compile(r"不确定|好像|待核实|待确认|据说")
_IGNORED = "_workspace_context_ignored"

type MatchMemory = Callable[[Principal, str], Awaitable[list[dict[str, Any]]]]


def _date_hint(label: str, today: date) -> str:
    """以账户当地日期解释相对时间，整周提示起止而不选择某一天。"""
    if label.startswith("下周"):
        monday = today + timedelta(days=7 - today.weekday())
        if len(label) == 2:
            return f"{monday.isoformat()} 至 {(monday + timedelta(days=6)).isoformat()}"
        return (monday + timedelta(days=_WEEK.index(label[-1].replace("天", "日")))).isoformat()
    if label in ("今天", "明天", "后天"):
        return (today + timedelta(days=("今天", "明天", "后天").index(label))).isoformat()
    try:
        return date.fromisoformat(label).isoformat()
    except ValueError:
        return ""


def _literal_hints(text: str, timezone: str) -> list[dict[str, Any]]:
    """定位日期和本人明确写出的未核实信号。"""
    today = datetime.now(ZoneInfo(timezone)).date()
    hints: list[dict[str, Any]] = []
    for pattern, kind in ((_DATE, "date"), (_UNCERTAIN, "verify")):
        for match in pattern.finditer(text):
            quote = match.group()
            detail = _date_hint(quote, today) if kind == "date" else ""
            hints.append({
                "kind": kind, "start": match.start(), "end": match.end(), "text": quote,
                "detail": detail or "待核实", "candidates": [],
            })
    return hints


def _matter_hints(text: str, items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """同名事项汇总到一条候选，来源为实际的原生事项。"""
    labels: dict[str, list[dict[str, Any]]] = {}
    for item in items:
        data = item["data"]
        title = data["title"]
        if len(title) < 2:
            continue
        labels.setdefault(title, []).append({
            "id": item["id"], "label": title,
            "detail": data.get("description", "")[:140],
        })
    return [
        {"kind": "matter", "start": match.start(), "end": match.end(),
         "text": match.group(), "candidates": values[:12]}
        for label, values in labels.items()
        for match in re.finditer(re.escape(label), text, flags=re.IGNORECASE)
    ]


def _memory_hint(hint: dict[str, Any]) -> dict[str, Any]:
    """将已有记忆解析器的同名候选保留为明确的选择。"""
    if hint.get("kind") == "organization":
        return hint
    candidates = [
        {"id": row["person_id"], "label": row["name"],
         "detail": " · ".join(filter(None, (row.get("organization"), row.get("title"))))}
        for row in hint["candidates"][:12]
    ]
    return {**hint, "kind": "person", "candidates": candidates}


def _hint_view(text: str, hint: dict[str, Any]) -> dict[str, Any]:
    """返回浏览器选区位置和既定版本内稳定的忽略键。"""
    start = len(text[:hint["start"]].encode("utf-16-le")) // 2
    end = start + len(hint["text"].encode("utf-16-le")) // 2
    signature = f'{hint["kind"]}\0{hint["text"].casefold()}'
    key = hashlib.sha256(signature.encode()).hexdigest()[:32]
    return {**hint, "start": start, "end": end, "key": key}


class InputContext:
    """识别为只读候选，确认走现有正文引用，忽略按本人文件版本存放。"""

    def __init__(self, workspace: WorkspaceService, memory: MatchMemory) -> None:
        """注入个人工作台和记忆的只读候选入口。"""
        self._workspace = workspace
        self._memory = memory

    async def scan(
        self, who: Principal, text: str, file: str | None, revision: int | None,
    ) -> list[dict[str, Any]]:
        """识别已知人物、公司、事项和时间，避免在互相重叠位置提出过多候选。"""
        async with self._workspace.transaction(who) as state:
            ignored: list[str] = []
            if file is not None:
                item = get_item(state, file, kind="file", active=True)
                if revision != item["data"]["current_revision"]:
                    raise ConflictError("文件正文已更新，请刷新后继续")
                choice = state.settings.get(_IGNORED, {}).get(file, {})
                if choice.get("revision") == revision:
                    ignored = choice["keys"]
            matters = [
                item for item in state.items.values()
                if item["kind"] == "matter" and item["trashed_at"] is None
            ]
            timezone = state.settings["timezone"]
        memory = [_memory_hint(hint) for hint in await self._memory(who, text)]
        hints = [*memory, *_matter_hints(text, matters), *_literal_hints(text, timezone)]
        out = []
        occupied: dict[str, int] = {}
        for hint in sorted(hints, key=lambda row: (row["start"], -row["end"])):
            kind = hint["kind"]
            if hint["start"] < occupied.get(kind, 0):
                continue
            view = _hint_view(text, hint)
            if view["key"] not in ignored:
                out.append(view)
                occupied[kind] = hint["end"]
            if len(out) == 20:
                break
        return out

    async def ignore(
        self, who: Principal, file: str, revision: int, key: str,
    ) -> None:
        """同一正文版本内记住忽略，重复请求不制造新的留痕。"""
        async with self._workspace.transaction(who) as state:
            item = get_item(state, file, kind="file", active=True)
            if item["data"]["current_revision"] != revision:
                raise ConflictError("文件正文已更新，请刷新后继续")
            versions = state.settings.setdefault(_IGNORED, {})
            choice = versions.pop(file, {})
            keys = choice["keys"] if choice.get("revision") == revision else []
            if key not in keys:
                keys = [*keys, key][-50:]
                audit(state, who.actor, "input_context_ignored", datetime.now().timestamp(), item)
            versions[file] = {"revision": revision, "keys": keys}
            if len(versions) > 200:
                del versions[next(iter(versions))]
