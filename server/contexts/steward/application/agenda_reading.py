"""一轮管家里读主人的事务、跟进与关注：开轮轻量快照与 ``read_agenda`` 只读工具。

- 事务（待办、日程、提醒、事项、承诺）一律经 ``CommandBus.query("agenda.list_*")`` 读取，不跨上下文
  直接碰对方存储表；跟进与关注读管家自己的 ``StewardDocuments``。
- 严格遵守 CaMeL 隔离：只有 ``trust in ("owner", "verified")`` 且 ``sensitivity != "secret"`` 的条目
  才能把标题/正文直接展示给规划模型；``secret`` 一律过滤；``external`` 等不可信条目在开轮快照中只记条数
  不露正文，在 ``read_agenda`` 中登记为被动句柄（``state.add_passive_external``），只给安全元数据，
  既不提前染毒误杀本地待办修改（Gate R1），又保证读正文（``read_external``）或引用外部值（``$ext``）时
  立即染毒过闸。
"""

from __future__ import annotations

import logging
from collections.abc import Mapping
from datetime import datetime
from typing import TYPE_CHECKING, Any
from zoneinfo import ZoneInfo

from pydantic import ValidationError

from server.contexts.steward.application.planner import ReadAgendaArgs
from server.contexts.steward.extensions import ContextLines
from server.kernel.commands import CommandNotFound
from server.kernel.connectors.sources import Observation
from server.kernel.errors import PlatformError
from server.kernel.scope import Compartment, Label, Trust

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence

    from server.contexts.steward.adapters.documents import ConcernRecord, StewardDocuments
    from server.contexts.steward.application.planner import ToolCall
    from server.contexts.steward.application.turn_tools import TurnState
    from server.contexts.steward.domain.followups import FollowUp
    from server.kernel.commands import CommandBus
    from server.kernel.scope import Scope

_log = logging.getLogger(__name__)

SNAPSHOT_LIMIT = 15
"""开轮快照里待办与承诺各自最多展示几条可信条目。"""
_TRUSTED = frozenset({"owner", "verified"})
_VALID_TRUSTS: frozenset[str] = frozenset({"owner", "verified", "inferred", "external"})
_VALID_SENSITIVITIES: frozenset[str] = frozenset({"normal", "private", "secret"})
_LINE_MAX = 200
_TITLE_MAX = 80
_TODO_STATUSES = frozenset({"open", "done"})
_DIRECTION_ZH = {"owner_promised": "我答应", "promised_to_owner": "对方答应"}


def _short(text: str, limit: int = _TITLE_MAX) -> str:
    """过长文字截断并去掉换行，防止单行失控。"""
    cleaned = " ".join(text.split())
    return cleaned if len(cleaned) <= limit else cleaned[:limit - 1] + "…"


def _fmt_time(raw: Any, zone: ZoneInfo) -> str | None:
    """ISO 时间或 datetime 格式化为主人当地可读时间；空或非法返回 None。"""
    if isinstance(raw, datetime):
        dt = raw
    elif isinstance(raw, str) and raw:
        try:
            dt = datetime.fromisoformat(raw)
        except ValueError:
            return None
    else:
        return None
    local = dt.astimezone(zone) if dt.tzinfo is not None else dt
    return local.strftime("%Y-%m-%d %H:%M")


def _label_of(item: Mapping[str, Any], scope: Scope) -> Label:
    """从查询项 JSON 中还原标签；缺 ``label`` 时按 ``trust`` 与本隔间补全。"""
    raw_label = item.get("label")
    if isinstance(raw_label, Mapping):
        comp = raw_label.get("compartment")
        trust_v = raw_label.get("trust")
        sens_v = raw_label.get("sensitivity")
        if (isinstance(comp, Mapping) and trust_v in _VALID_TRUSTS
                and sens_v in _VALID_SENSITIVITIES):
            kind = comp.get("kind")
            if kind in ("private", "realm"):
                realm = comp.get("realm_id")
                return Label(Compartment(kind, str(realm) if realm is not None else None),
                             trust_v, sens_v)
    raw_trust = item.get("trust")
    trust: Trust = raw_trust if raw_trust in _VALID_TRUSTS else "owner"
    return Label(scope.compartment, trust, "normal")


def _item_id(item: Mapping[str, Any]) -> str:
    """条目标识：待办/日程用 ``ref``，其余用 ``id``。"""
    return str(item.get("ref") or item.get("id") or "")


def _matches_query(query: str | None, *parts: Any) -> bool:
    """大小写不敏感子串匹配；``query`` 为空时总是命中。"""
    if not query:
        return True
    needle = query.strip().casefold()
    if not needle:
        return True
    haystack = " ".join(str(p) for p in parts if p).casefold()
    return needle in haystack


def _format_todo(item: Mapping[str, Any], zone: ZoneInfo) -> str:
    """一条可信待办的单行展示（含 todo_id）。"""
    tid = _item_id(item)
    title = _short(str(item.get("title") or ""))
    extras: list[str] = []
    due = _fmt_time(item.get("due"), zone)
    if due:
        extras.append(f"截止 {due}")
    status = item.get("status")
    if status and status != "open":
        extras.append(f"状态 {status}")
    if item.get("matter_id"):
        extras.append(f"事项 {item['matter_id']}")
    tail = f"（{'，'.join(extras)}）" if extras else ""
    return f"[{tid}] {title}{tail}"[:_LINE_MAX]


def _format_event(item: Mapping[str, Any], zone: ZoneInfo) -> str:
    """一条可信日程的单行展示（含 event_id）。"""
    eid = _item_id(item)
    title = _short(str(item.get("title") or ""))
    start = _fmt_time(item.get("start"), zone) or "?"
    end = _fmt_time(item.get("end"), zone) or "?"
    extras = [f"{start} ~ {end}"]
    if item.get("matter_id"):
        extras.append(f"事项 {item['matter_id']}")
    return f"[{eid}] {title}（{'，'.join(extras)}）"[:_LINE_MAX]


def _format_reminder(item: Mapping[str, Any], zone: ZoneInfo) -> str:
    """一条可信提醒的单行展示（含 reminder_id）。"""
    rid = _item_id(item)
    title = _short(str(item.get("title") or ""))
    extras: list[str] = []
    at = _fmt_time(item.get("due_at"), zone)
    if at:
        extras.append(f"时间 {at}")
    if item.get("status"):
        extras.append(f"状态 {item['status']}")
    if item.get("repeat") and item["repeat"] != "none":
        extras.append(f"重复 {item['repeat']}")
    tail = f"（{'，'.join(extras)}）" if extras else ""
    return f"[{rid}] {title}{tail}"[:_LINE_MAX]


def _format_matter(item: Mapping[str, Any], _zone: ZoneInfo) -> str:
    """一条可信事项的单行展示（含 matter_id）。"""
    mid = _item_id(item)
    title = _short(str(item.get("title") or ""))
    status = item.get("status") or "active"
    return f"[{mid}] {title}（状态 {status}）"[:_LINE_MAX]


def _format_commitment(item: Mapping[str, Any], zone: ZoneInfo) -> str:
    """一条可信承诺的单行展示（含 commitment_id）。"""
    cid = _item_id(item)
    what = _short(str(item.get("what") or item.get("title") or ""))
    extras: list[str] = []
    direction = _DIRECTION_ZH.get(str(item.get("direction") or ""))
    if direction:
        extras.append(direction)
    counterpart = str(item.get("counterpart") or "").strip()
    if counterpart:
        extras.append(f"对方 {counterpart}")
    due = _fmt_time(item.get("due_at"), zone)
    if due:
        extras.append(f"到期 {due}")
    status = item.get("status")
    if status and status != "open":
        extras.append(f"状态 {status}")
    tail = f"（{'，'.join(extras)}）" if extras else ""
    return f"[{cid}] {what}{tail}"[:_LINE_MAX]


def _format_followup(f: FollowUp, zone: ZoneInfo) -> str:
    """一条可信跟进的单行展示（含 followup_id）。"""
    at = _fmt_time(f.next_at, zone) or ""
    parts = [f"种类 {f.kind}", f"状态 {f.state}"]
    if at:
        parts.append(f"下次 {at}")
    return f"[{f.id}] {_short(f.reason)}（{'，'.join(parts)}）"[:_LINE_MAX]


def _format_concern(c: ConcernRecord) -> str:
    """一条可信关注的单行展示（含 concern_id）。"""
    state = "已忽略" if c.dismissed else ("已提过" if c.surfaced else "未提")
    return f"[{c.id}] {_short(c.summary)}（种类 {c.kind}，{state}）"[:_LINE_MAX]


def _external_obs(kind: str, item: Mapping[str, Any], label: Label,
                  now: datetime) -> Observation:
    """一条不可信事务条目转为外来观测，仅入账本，正文交给解析器。"""
    ref = _item_id(item)
    source = str(item.get("source_id") or item.get("source") or f"agenda.{kind}")
    title = str(item.get("title") or item.get("what") or "")
    desc = str(item.get("description") or "")
    summary = f"{title}：{desc}" if desc else title
    return Observation(source=source, external_id=ref, kind=kind, summary=summary,
                       ref=f"agenda.{kind}/{ref}", fetched_at=now, label=label)


def _external_meta(kind: str, item: Mapping[str, Any], handle: str) -> str:
    """外部条目的安全元数据行：不含标题与描述正文。"""
    source = str(item.get("source_id") or item.get("source") or "external")
    extras = [f"来源 {source}"]
    if item.get("status"):
        extras.append(f"状态 {item['status']}")
    if kind == "todos" and item.get("assigned_to_owner_only") is False:
        extras.append("多人分派只读")
    return f"- 外部条目 {handle}（{'，'.join(extras)}；要看内容调 read_external）"


def _errors(exc: ValidationError) -> str:
    """参数校验错误简述（不回显入参）。"""
    return "；".join(f"{'.'.join(str(p) for p in e['loc']) or '(根)'}：{e['msg']}"
                    for e in exc.errors(include_input=False))


_FORMATTERS: dict[str, Callable[[Mapping[str, Any], ZoneInfo], str]] = {
    "todos": _format_todo,
    "events": _format_event,
    "reminders": _format_reminder,
    "matters": _format_matter,
    "commitments": _format_commitment,
}
_BUS_QUERIES: dict[str, str] = {
    "todos": "agenda.list_todos",
    "events": "agenda.list_events",
    "reminders": "agenda.list_reminders",
    "matters": "agenda.list_matters",
    "commitments": "agenda.list_commitments",
}
_KIND_TITLE: dict[str, str] = {
    "todos": "待办",
    "events": "日程",
    "reminders": "提醒",
    "matters": "事项",
    "commitments": "承诺",
    "followups": "跟进",
    "concerns": "关注",
}


class AgendaReading:
    """一轮管家里读事务、跟进与关注的统一入口。"""

    def __init__(self, *, bus: Callable[[], CommandBus], docs: StewardDocuments,
                 clock: Callable[[], datetime]) -> None:
        """注入命令总线工厂、管家文档与时钟。"""
        self._bus = bus
        self._docs = docs
        self._clock = clock

    async def snapshot(self, scope: Scope, timezone: str) -> list[ContextLines]:
        """开轮轻量快照：当前可信的未完成待办与未关闭承诺（各上限 15 条，不含外部正文）。"""
        zone = ZoneInfo(timezone)
        blocks: list[ContextLines] = []
        todo_block = await self._snapshot_block(
            scope, query_name="agenda.list_todos", params={"status": "open"},
            title="未完成的待办（要完成或修改用括号里的 todo_id）",
            kind_label="未完成待办", external_label="外部来源待办",
            fmt=lambda item: _format_todo(item, zone))
        if todo_block is not None:
            blocks.append(todo_block)
        commit_block = await self._snapshot_block(
            scope, query_name="agenda.list_commitments", params={"status": "open"},
            title="未关闭的承诺（要关闭或修改用括号里的 commitment_id）",
            kind_label="未关闭承诺", external_label="外部来源承诺",
            fmt=lambda item: _format_commitment(item, zone))
        if commit_block is not None:
            blocks.append(commit_block)
        return blocks

    async def _snapshot_block(self, scope: Scope, *, query_name: str,
                              params: Mapping[str, Any], title: str, kind_label: str,
                              external_label: str,
                              fmt: Callable[[Mapping[str, Any]], str]) -> ContextLines | None:
        """查询一类未完成条目并拼成可信上下文块；查询未登记时跳过。"""
        try:
            raw = await self._bus().query(scope, query_name, params)
        except CommandNotFound:
            return None
        except PlatformError as exc:
            _log.warning("开轮快照查询 %s 失败（%s），跳过该块", query_name, exc.code)
            return None
        items: Sequence[Mapping[str, Any]] = raw.get("items", ())
        lines: list[str] = []
        labels: list[Label] = []
        overflow = 0
        external_count = 0
        for item in items:
            label = _label_of(item, scope)
            if label.sensitivity == "secret":
                continue
            if label.trust not in _TRUSTED:
                external_count += 1
                continue
            if len(lines) < SNAPSHOT_LIMIT:
                lines.append(fmt(item))
                labels.append(label)
            else:
                overflow += 1
        if overflow:
            lines.append(f"另有 {overflow} 条{kind_label}，需要查看请调 read_agenda")
        if external_count:
            lines.append(f"另有 {external_count} 条{external_label}，需要查看请调 read_agenda")
        if not lines:
            return None
        dedup = tuple(dict.fromkeys(labels)) or (Label(scope.compartment, "owner", "normal"),)
        return ContextLines(title, tuple(lines), dedup)

    async def read(self, state: TurnState, call: ToolCall, *, timezone: str) -> str:
        """执行 ``read_agenda`` 工具调用。"""
        try:
            args = ReadAgendaArgs.model_validate(call.arguments or {})
        except ValidationError as exc:
            return f"{call.name} 的参数不合模式：{_errors(exc)}。"
        zone = ZoneInfo(timezone)
        if args.kind == "followups":
            return await self._read_followups(state, args, zone)
        if args.kind == "concerns":
            return await self._read_concerns(state, args)
        return await self._read_bus(state, args, zone)

    async def _read_bus(self, state: TurnState, args: ReadAgendaArgs, zone: ZoneInfo) -> str:
        """经命令总线查待办、日程、提醒、事项或承诺。"""
        query_name = _BUS_QUERIES[args.kind]
        params = _bus_params(args)
        try:
            raw = await self._bus().query(state.scope, query_name, params)
        except CommandNotFound:
            return f"当前环境不支持查询{_KIND_TITLE[args.kind]}。"
        except PlatformError as exc:
            _log.warning("read_agenda 查询 %s 出错（%s）", query_name, exc.code)
            return f"查询{_KIND_TITLE[args.kind]}没查成（{exc.code}）。"
        items: Sequence[Mapping[str, Any]] = raw.get("items", ())
        unavailable: Sequence[str] = raw.get("unavailable_sources", ())
        fmt = _FORMATTERS[args.kind]
        lines: list[str] = []
        now = self._clock()
        for item in items:
            if len(lines) >= args.limit:
                break
            label = _label_of(item, state.scope)
            if label.sensitivity == "secret":
                continue
            if label.trust in _TRUSTED:
                if not _matches_query(args.query, item.get("title"), item.get("what"),
                                      item.get("description"), item.get("counterpart")):
                    continue
                lines.append(f"- {fmt(item, zone)}")
            else:
                handle = state.add_passive_external(_external_obs(args.kind, item, label, now))
                lines.append(_external_meta(args.kind, item, handle))
        return _render_result(_KIND_TITLE[args.kind], lines, unavailable)

    async def _read_followups(self, state: TurnState, args: ReadAgendaArgs,
                              zone: ZoneInfo) -> str:
        """读管家的跟进列表（按状态、关键词过滤，遵守 CaMeL）。"""
        items = await self._docs.followups(state.scope, state=args.status)
        lines: list[str] = []
        now = self._clock()
        for f in items:
            if len(lines) >= args.limit:
                break
            if f.label.sensitivity == "secret":
                continue
            if f.label.trust in _TRUSTED:
                if not _matches_query(args.query, f.reason, f.ref, f.kind):
                    continue
                lines.append(f"- {_format_followup(f, zone)}")
            else:
                obs = Observation(source="steward.followup", external_id=f.id, kind="followup",
                                  summary=f.reason, ref=f"steward.followup/{f.id}",
                                  fetched_at=now, label=f.label)
                handle = state.add_passive_external(obs)
                lines.append(f"- 外部跟进 {handle}（状态 {f.state}；要看内容调 read_external）")
        return _render_result("跟进", lines, ())

    async def _read_concerns(self, state: TurnState, args: ReadAgendaArgs) -> str:
        """读管家的关注列表（缺省不含已打发的，遵守 CaMeL）。"""
        include_dismissed = args.status == "all" or args.status == "dismissed"
        items = await self._docs.concerns(state.scope, include_dismissed=include_dismissed)
        lines: list[str] = []
        now = self._clock()
        for c in items:
            if len(lines) >= args.limit:
                break
            if args.status == "dismissed" and not c.dismissed:
                continue
            if c.label.sensitivity == "secret":
                continue
            if c.label.trust in _TRUSTED:
                if not _matches_query(args.query, c.summary, c.ref, c.kind):
                    continue
                lines.append(f"- {_format_concern(c)}")
            else:
                obs = Observation(source="steward.concern", external_id=c.id, kind="concern",
                                  summary=c.summary, ref=f"steward.concern/{c.id}",
                                  fetched_at=now, label=c.label)
                handle = state.add_passive_external(obs)
                lines.append(f"- 外部关注 {handle}（种类 {c.kind}；要看内容调 read_external）")
        return _render_result("关注", lines, ())


def _bus_params(args: ReadAgendaArgs) -> dict[str, Any]:
    """把 ``ReadAgendaArgs`` 转成对应 ``agenda.list_*`` 的查询参数。"""
    if args.kind == "todos":
        status = args.status if args.status in _TODO_STATUSES else None
        return {} if status is None else {"status": status}
    if args.kind == "events":
        out: dict[str, Any] = {}
        if args.start is not None:
            out["start"] = args.start.isoformat()
        if args.end is not None:
            out["end"] = args.end.isoformat()
        return out
    return {} if args.status is None else {"status": args.status}


def _render_result(label: str, lines: list[str], unavailable: Sequence[str]) -> str:
    """拼成给规划看的工具结果文本。"""
    missing = f"\n（这些外部来源这次没读到：{'、'.join(unavailable)}）" if unavailable else ""
    if not lines:
        return f"没有符合条件的{label}。{missing}"
    return f"查到 {len(lines)} 条{label}：\n" + "\n".join(lines) + missing


__all__ = ["SNAPSHOT_LIMIT", "AgendaReading"]
