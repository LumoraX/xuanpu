"""假服务的内存状态：夹具、时钟、事件日志、账号与会话、对话历史、撤回与留痕。

只给测试与验收用；状态全在内存里，每次 ``create_app`` 一份，互不相干。时钟默认从固定时刻
（2026-12-01 09:00，东八区）起按真实流逝前进，夹具里的日期因此是确定的。
"""

from __future__ import annotations

import asyncio
import copy
import itertools
import json
import time
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta, timezone
from typing import TYPE_CHECKING, Any, cast

from starlette.responses import JSONResponse

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

    from starlette.requests import Request

DEMO_PASSWORD = "xuanpu-demo-2026"
"""演示账号（``me.json`` 里的邮箱）的口令。"""

SESSION_COOKIE = "xp_session"
"""会话 cookie 的名字。"""

SETUP_TOKEN = "setup-demo"
"""假服务预置的首位主人开通令牌（真服务由 ``xuanpu up`` 打出 ``/setup#token=…``）；用一次就作废。"""

INVITE_TOKEN = "invite-demo"
"""假服务预置的邀请令牌（``/signup#token=…``）；用一次就作废。"""

DEFAULT_BASE = datetime(2026, 12, 1, 9, 0, tzinfo=timezone(timedelta(hours=8)))
"""假时钟的默认起点。"""

UNDO_TTL = timedelta(days=30)
"""撤回期限：产品目标是 30 天。"""

STAGE_ACTIONS: dict[str, tuple[str, str]] = {
    "steward.CommissionOpened": ("接下了一件委托", "Took on a commission"),
    "steward.CommissionClosed": ("办完收口", "Wrapped it up"),
    "workshop.JobStarted": ("开工", "Started work"),
    "workshop.JobAccepted": ("交了成果", "Delivered"),
    "governance.DecisionRequested": ("等你定", "Waiting for your call"),
}
"""假服务自己推的事件里能上舞台的那几种（照 ``stage/mapping.py`` 的写法）。"""


class MockError(Exception):
    """要以错误信封回给调用方的错误。"""

    def __init__(self, status: int, code: str, message: str) -> None:
        """记下状态码、错误码与一句说明。"""
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message


def error_response(status: int, code: str, message: str) -> JSONResponse:
    """错误信封 ``{"error": {"code", "message"}}``。"""
    return JSONResponse({"error": {"code": code, "message": message}}, status_code=status)


@dataclass
class MockConfig:
    """可在运行时改的节奏参数（``/__mock/config``）。"""

    ack_delay: float = 0.2
    reply_delay: float = 0.2
    keepalive: float = 15.0
    stream_idle_exit: float | None = None
    overview: str = "normal"


class MockClock:
    """从固定起点按真实流逝前进的时钟；``base`` 为 None 时就是真实时间。"""

    def __init__(self, base: datetime | None) -> None:
        """记下起点与此刻的单调时间。"""
        self._base = base
        self._started = time.monotonic()

    def now(self) -> datetime:
        """当前时刻（带时区）。"""
        if self._base is None:
            return datetime.now(UTC)
        return self._base + timedelta(seconds=time.monotonic() - self._started)

    def stamp(self, at: datetime | None = None) -> str:
        """写成带毫秒的 ISO 字符串。"""
        return (at or self.now()).isoformat(timespec="milliseconds")


def load_fixture(fixtures_dir: Path, name: str) -> Any:
    """读一份夹具 JSON。"""
    return json.loads((fixtures_dir / f"{name}.json").read_text(encoding="utf-8"))


class EventLog:
    """主人的事件日志：按 seq 递增追加，新事件到来时唤醒等待的流。"""

    def __init__(self, seed: list[dict[str, Any]]) -> None:
        """以夹具里的事件开头。"""
        self.events: list[dict[str, Any]] = copy.deepcopy(seed)
        self._changed = asyncio.Event()

    @property
    def last_seq(self) -> int:
        """最后一条的 seq；空日志为 0。"""
        return self.events[-1]["seq"] if self.events else 0

    def after(self, seq: int) -> list[dict[str, Any]]:
        """seq 大于给定值的事件。"""
        return [event for event in self.events if event["seq"] > seq]

    def waiter(self) -> asyncio.Event:
        """下一次追加时会被置位的事件；先取它再读日志，免得漏掉中间的追加。"""
        return self._changed

    def append(self, envelope: dict[str, Any]) -> dict[str, Any]:
        """追加一条（seq 由日志定）并唤醒等待者。"""
        envelope["seq"] = self.last_seq + 1
        envelope["event_id"] = f"evt-{envelope['seq']:03d}"
        if envelope.get("stage") is not None:
            envelope["stage"]["event_ref"] = envelope["event_id"]
        self.events.append(envelope)
        changed, self._changed = self._changed, asyncio.Event()
        changed.set()
        return envelope


def build_history(seed: dict[str, Any], total: int) -> list[dict[str, Any]]:
    """确定性地造 ``total`` 条历史：最早几条、填充句、最近几条，时间严格递增。"""
    early, recent = seed["early"], seed["recent"]
    fill = total - len(early) - len(recent)
    if fill < 0:
        raise ValueError(f"历史至少 {len(early) + len(recent)} 条，给的是 {total}")
    start = datetime.fromisoformat(early[-1]["at"])
    end = datetime.fromisoformat(recent[0]["at"])
    step = timedelta(seconds=int((end - start).total_seconds() // (fill + 1)))
    owners, butlers = seed["filler"]["owner"], seed["filler"]["butler"]
    filler: list[dict[str, Any]] = []
    for i in range(fill):
        pool = owners if i % 2 == 0 else butlers
        filler.append({"id": f"m-{i + 1:05d}", "role": "owner" if i % 2 == 0 else "butler",
                       "text": pool[(i // 2) % len(pool)],
                       "at": (start + step * (i + 1)).isoformat(),
                       "attachments": [], "commission_ids": [], "cards": []})
    history: list[dict[str, Any]] = copy.deepcopy(early) + filler + copy.deepcopy(recent)
    return history


@dataclass
class UndoEntry:
    """一个撤回句柄：到期时间、说明、撤回时要做的事。"""

    summary: str
    created_at: datetime
    expires_at: datetime
    revert: Callable[[], None] | None = None
    used: bool = False


@dataclass
class Account:
    """一个能登录的账号。"""

    password: str
    me: dict[str, Any]


@dataclass
class MockState:
    """假服务的全部内存状态。"""

    fixtures_dir: Path
    config: MockConfig
    clock: MockClock
    message_total: int
    data: dict[str, Any] = field(default_factory=dict)
    accounts: dict[str, Account] = field(default_factory=dict)
    sessions: dict[str, str] = field(default_factory=dict)
    messages: list[dict[str, Any]] = field(default_factory=list)
    receipts: dict[str, asyncio.Future[dict[str, Any]]] = field(default_factory=dict)
    undos: dict[str, UndoEntry] = field(default_factory=dict)
    files: dict[str, dict[str, Any]] = field(default_factory=dict)
    exports: dict[str, dict[str, Any]] = field(default_factory=dict)
    links: dict[str, tuple[str, str | None]] = field(default_factory=dict)
    """一次性链接令牌 → （用途，邮箱）：``setup``、``invite``、``verify_email``、``reset``。"""
    outbox: list[dict[str, str]] = field(default_factory=list)
    """假服务「发出」的邮件：``{to, purpose, link}``，链接里的令牌在 ``#token=`` 片段里。"""
    oauth: dict[str, dict[str, Any]] = field(default_factory=dict)
    """进行中的第三方登录尝试：``state`` → ``{provider, return_to, setup_token}``。"""
    tasks: set[asyncio.Task[None]] = field(default_factory=set)
    counter: itertools.count[int] = field(default_factory=lambda: itertools.count(1))
    log: EventLog = field(default_factory=lambda: EventLog([]))

    def load(self) -> None:
        """读全部夹具，摆好初始状态。"""
        names = ("me", "overview", "overview-unavailable", "queries", "usage", "provider",
                 "notifications", "connections", "memory", "soul", "profile", "artifacts",
                 "forms.zh", "forms.en")
        self.data = {name: load_fixture(self.fixtures_dir, name) for name in names}
        self.data["soul_default"] = copy.deepcopy(self.data["soul"])
        me = self.data["me"]
        self.accounts[me["email"]] = Account(DEMO_PASSWORD, me)
        self.links = {SETUP_TOKEN: ("setup", None), INVITE_TOKEN: ("invite", None)}
        self.log = EventLog(load_fixture(self.fixtures_dir, "stream"))
        self.messages = build_history(load_fixture(self.fixtures_dir, "messages-seed"),
                                      self.message_total)
        for file_id, entry in self.data["artifacts"]["files"].items():
            self.files[file_id] = {"name": entry["name"], "content_type": entry["content_type"],
                                   "versions": {k: v.encode("utf-8")
                                                for k, v in entry["versions"].items()}}
        self._seed_undos()

    def _seed_undos(self) -> None:
        """夹具里能撤的登记为有效；留痕里引用、却不在可撤列表里的按已过期登记。"""
        queries = self.data["queries"]
        live = {u["undo_id"]: u for u in queries["governance.undoables"]["undoables"]}
        for undo_id, item in live.items():
            self.undos[undo_id] = UndoEntry(item["summary"],
                                            datetime.fromisoformat(item["created_at"]),
                                            datetime.fromisoformat(item["expires_at"]))
        for record in queries["governance.records"]["records"]:
            undo_id = record["undo_id"]
            if undo_id is not None and undo_id not in live:
                at = datetime.fromisoformat(record["at"])
                self.undos[undo_id] = UndoEntry(record["summary"], at, at + UNDO_TTL)

    # ---- 小工具 ----

    def next_id(self, prefix: str) -> str:
        """生成一个新编号。"""
        return f"{prefix}-{next(self.counter):04d}"

    def me(self, request: Request) -> dict[str, Any]:
        """当前会话的主人资料；没登录抛 401。"""
        email = self.sessions.get(request.cookies.get(SESSION_COOKIE, ""))
        if email is None:
            raise MockError(401, "unauthenticated", "not signed in")
        return self.accounts[email].me

    def locale(self, request: Request) -> str:
        """当前主人的语言主码：``zh`` 或 ``en``。"""
        return "zh" if str(self.me(request)["locale"]).lower().startswith("zh") else "en"

    def open_session(self, email: str) -> str:
        """为账号开一个会话，交回 cookie 值。"""
        token = self.next_id("sess")
        self.sessions[token] = email
        return token

    def spawn(self, coro: Any) -> None:
        """起一个后台任务并留住引用（免得被回收）。"""
        task: asyncio.Task[None] = asyncio.ensure_future(coro)
        self.tasks.add(task)
        task.add_done_callback(self.tasks.discard)

    # ---- 事件 ----

    def emit(self, event_type: str, payload: dict[str, Any], *, actor: tuple[str, str],
             commission_id: str | None, locale: str, causation_id: str | None = None,
             ) -> dict[str, Any]:
        """往事件日志里推一条；在 ``STAGE_ACTIONS`` 里且是管家或匠人做的就带舞台投影。"""
        at = self.clock.stamp()
        stage = None
        if event_type in STAGE_ACTIONS and actor[0] in {"butler", "artisan"}:
            zh, en = STAGE_ACTIONS[event_type]
            stage = {"actor": {"kind": actor[0], "id": actor[1]},
                     "action": zh if locale == "zh" else en, "commission_id": commission_id,
                     "at": at, "event_ref": "", "waiting_for_owner":
                         event_type == "governance.DecisionRequested"}
        return self.log.append({
            "event_id": "", "seq": 0, "type": event_type,
            "actor": {"kind": actor[0], "id": actor[1]}, "at": at,
            "commission_id": commission_id, "causation_id": causation_id,
            "payload": payload, "trust": "owner", "stage": stage})

    # ---- 撤回与留痕 ----

    def new_undo(self, summary: str, revert: Callable[[], None] | None = None) -> dict[str, str]:
        """登记一个撤回句柄，交回 ``{undo_id, expires_at}``。"""
        undo_id = self.next_id("u")
        now = self.clock.now()
        self.undos[undo_id] = UndoEntry(summary, now, now + UNDO_TTL, revert)
        return {"undo_id": undo_id, "expires_at": self.clock.stamp(now + UNDO_TTL)}

    def run_undo(self, undo_id: str) -> dict[str, Any]:
        """撤回：没有 404，用过或过期 409。"""
        entry = self.undos.get(undo_id)
        if entry is None:
            raise MockError(404, "not_found", f"undo {undo_id} not found")
        if entry.used or entry.expires_at <= self.clock.now():
            raise MockError(409, "undo_expired", f"undo {undo_id} is no longer available")
        entry.used = True
        if entry.revert is not None:
            entry.revert()
        self.record("governance.undo", f"撤回：{entry.summary}", None)
        return command_result(True, {"undo_id": undo_id})

    def undoables(self) -> list[dict[str, Any]]:
        """还能撤的改动，新的在前。"""
        now = self.clock.now()
        rows = [(undo_id, e) for undo_id, e in self.undos.items()
                if not e.used and e.expires_at > now]
        rows.sort(key=lambda row: row[1].created_at, reverse=True)
        return [{"undo_id": undo_id, "summary": e.summary,
                 "created_at": self.clock.stamp(e.created_at),
                 "expires_at": self.clock.stamp(e.expires_at)} for undo_id, e in rows]

    def record(self, action: str, summary: str, undo_id: str | None, *,
               actor: tuple[str, str] | None = None) -> None:
        """记一条留痕（新的在前）；执行者缺省是演示主人本人。"""
        actor = actor or ("owner", self.data["me"]["owner_id"])
        records = cast("list[dict[str, Any]]",
                       self.data["queries"]["governance.records"]["records"])
        records.insert(0, {"id": self.next_id("rec"), "at": self.clock.stamp(),
                           "actor": {"kind": actor[0], "id": actor[1]}, "action": action,
                           "summary": summary, "undo_id": undo_id})


def command_result(ok: bool, data: dict[str, Any], *, undo: dict[str, str] | None = None,
                   decision_id: str | None = None, reason: str | None = None) -> dict[str, Any]:
    """``CommandResult`` 的 JSON 形状。"""
    return {"ok": ok, "data": data, "undo": undo, "decision_id": decision_id, "reason": reason}


def mock_of(request: Request) -> MockState:
    """取挂在应用上的假服务状态。"""
    return cast("MockState", request.app.state.mock)


async def json_object(request: Request) -> dict[str, Any]:
    """读 JSON 对象请求体；不是对象 400。"""
    try:
        body = await request.json()
    except ValueError as exc:
        raise MockError(400, "invalid_request", "body must be JSON") from exc
    if not isinstance(body, dict):
        raise MockError(400, "invalid_request", "body must be a JSON object")
    return body
