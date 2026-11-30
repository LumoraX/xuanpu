"""引擎事件的分发：一个引擎一条全量订阅，同时喂给审计与各轮对话的事件流。

为什么不按 submission 各自订阅内核：订阅要等拿到 submission 标识之后才能建立，而内核在
提交之后随时可能开始发事件，先发出的那几条就丢了。这里在引擎创建时就建立全量订阅，
提交返回后**同步**登记该轮对话的接收队列——提交与登记之间没有让出点，内核来不及发事件。

送回审批的结论（核销了哪些待办、或被内核整次拒绝）也在这里对到在等它的那次送回上
（``resolutions`` 模块）：先交给等待方处理，再把事件推给调用方。
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import secrets
from typing import TYPE_CHECKING, Any, NamedTuple

from server.kernel.audit import SENSITIVE_KINDS, STREAMING_KINDS, sanitize
from server.kernel.gate.resolutions import RESOLUTION_KINDS, ResolutionLedger
from server.kernel.quota import usage_day
from server.kernel.runtime.operation_status import operation_outcome
from server.kernel.storage.controlplane.models import AuditRecord

if TYPE_CHECKING:
    from collections.abc import AsyncIterator, Awaitable, Callable

    import taifeng

    from server.kernel.audit import AuditLog
    from server.kernel.gate.resolutions import ResolutionWatch
    from server.kernel.owner.identity.store import IdentityStore
    from server.kernel.storage.controlplane.store import ControlPlaneStore
    from server.kernel.telemetry.metrics import PlatformMetrics
    from server.kernel.telemetry.tracing.config import TraceWiring
    from server.kernel.telemetry.tracing.models import SpanState
    from server.kernel.telemetry.transcripts.models import TranscriptKind
    from server.kernel.telemetry.transcripts.recorder import (
        SessionTranscriptRecorder,
        TranscriptSinkConfig,
    )

logger = logging.getLogger(__name__)

TERMINAL_KINDS: frozenset[str] = frozenset({"turn_completed", "turn_failed", "turn_suspended"})
# 送回审批的那一次到此为止、没有续跑：被拒（没有活跃挂起、答复不合格等），或只核销了一部分
# 待办。内核此后不再为这个 submission 发任何事件，不当作结束的话事件流挂死、在途永不归零
RESUME_ENDING_KINDS: frozenset[str] = frozenset(
    {"suspension_resolve_rejected", "suspension_partially_resolved"}
)

_FLUSH_SIZE = 64
_FLUSH_INTERVAL_SECONDS = 0.5
# 单轮对话事件流在消费方读取之前最多缓冲多少条；超出即判定消费方已失联
_STREAM_BUFFER = 8192


class SessionRef(NamedTuple):
    """过闸记录要归到的会话与会话主人；查不到时两项都为 None。"""

    session_id: str | None
    user_id: str | None


_UNKNOWN = SessionRef(None, None)


class SubmissionIndex:
    """submission / 线程标识 → 会话标识与会话主人（``user_id``）。

    闸门在工具上下文里拿不到会话标识，只拿得到 submission 标识与线程标识；要把过闸记录
    归到会话与会话主人名下，得靠这张表。先按 submission 查：审批通过后内核重跑工具时，带的是
    触发重跑的那次送回的 submission 标识。线程标识只作兜底：内核自己发起的重跑（如到期裁决）
    不带 submission 标识。

    主人与会话一并登记，而不是写过闸记录时再按会话标识去控制面查：会话的主人建会话时就定了、
    之后不变，登记时手里就有会话记录；闸门每次调用工具都要写记录，同步再查一次库既多一次往返，
    库慢的时候还拖住工具调用。

    表有上限，超出时淘汰最早登记的：一轮对话结束很久之后不会再有工具调用找它。
    """

    def __init__(self, capacity: int = 100_000) -> None:
        """``capacity`` 是每种标识最多记多少条。"""
        self._capacity = capacity
        self._by_submission: dict[str, SessionRef] = {}
        self._by_thread: dict[str, SessionRef] = {}

    def _put(self, table: dict[str, SessionRef], key: str, ref: SessionRef) -> None:
        """登记一条，超出上限时淘汰最早的。"""
        table.pop(key, None)
        table[key] = ref
        while len(table) > self._capacity:
            # 字典保持插入顺序，第一个键就是最早登记的
            del table[next(iter(table))]

    def register(self, submission_id: str, session_id: str, user_id: str | None) -> None:
        """登记一轮对话属于哪个会话；``user_id`` 是会话主人（没有主人为 None）。"""
        self._put(self._by_submission, submission_id, SessionRef(session_id, user_id))

    def register_thread(self, thread_id: str, session_id: str, user_id: str | None) -> None:
        """登记一个线程属于哪个会话；``user_id`` 是会话主人（没有主人为 None）。"""
        self._put(self._by_thread, thread_id, SessionRef(session_id, user_id))

    def session_of(self, submission_id: object, thread_id: object = None) -> SessionRef:
        """查属于哪个会话、主人是谁：先按 submission，再按线程；都查不到两项都为 None。"""
        if isinstance(submission_id, str) and submission_id in self._by_submission:
            return self._by_submission[submission_id]
        if isinstance(thread_id, str):
            return self._by_thread.get(thread_id, _UNKNOWN)
        return _UNKNOWN


def is_terminal(event: taifeng.EventMsg, suspension_threads: frozenset[str] | None = None) -> bool:
    """这条事件是否结束了它所属的那一轮对话。

    子 skill 的完成 / 失败事件也带着同一个 submission 标识，但它们发生在根 turn 的执行
    窗口之内，不算结束；挂起按操作的可信目标线程判定。送回审批被拒或只核销了一部分
    （``RESUME_ENDING_KINDS``，带的是那次送回的 submission）同样出现即结束。
    """
    kind = event.msg.kind
    if kind == "turn_suspended":
        return suspension_threads is None or event.msg.data.get('thread_id') in suspension_threads
    if (kind in RESUME_ENDING_KINDS
            or (kind == "suspension_resolved" and event.msg.data.get("aborted") is True)):
        return True
    return kind in TERMINAL_KINDS and bool(event.msg.data.get("is_root", False))


def turn_outcome(event: taifeng.EventMsg) -> str:
    """结束一轮（或送回审批的那一次）的事件 → 指标 ``xuanpu_turns_total`` 的 ``outcome``。

    ``turn_suspended`` 是 suspended；``turn_completed`` 的 ``end_reason`` 为 cancelled（停止生成）
    是 cancelled，否则是 completed；``turn_failed`` 的 ``kind`` 为 cancelled（排队中被停）是
    cancelled，否则是 failed。送回审批没有续跑的那一次单列：被拒是 resume_rejected，只核销了
    一部分是 resume_partial——它们不是一轮对话，用量里也不计一轮。
    """
    return operation_outcome(event.msg.kind, event.msg.data)


class TurnStream:
    """一轮对话的事件流。"""

    def __init__(self, submission_id: str, suspension_threads: frozenset[str] | None = None) -> None:
        """绑定操作及其可信的挂起终结线程。"""
        self.submission_id = submission_id
        self.suspension_threads = suspension_threads
        self._queue: asyncio.Queue[taifeng.EventMsg | None] = asyncio.Queue(_STREAM_BUFFER)
        self._closed = False
        self.overflowed = False

    def push(self, event: taifeng.EventMsg) -> None:
        """放入一条事件。缓冲满了就放弃这条流：不能因为一个不读的消费方拖住引擎。"""
        if self._closed:
            return
        try:
            self._queue.put_nowait(event)
        except asyncio.QueueFull:
            self.overflowed = True
            self._closed = True

    def close(self) -> None:
        """结束这条流。"""
        if self._closed:
            return
        self._closed = True
        with contextlib.suppress(asyncio.QueueFull):
            self._queue.put_nowait(None)

    async def events(self) -> AsyncIterator[taifeng.EventMsg]:
        """逐条取事件，直到这一轮对话结束。"""
        while True:
            if self._closed and self._queue.empty():
                return
            event = await self._queue.get()
            if event is None:
                return
            yield event
            if is_terminal(event, self.suspension_threads):
                return


class EngineEventHub:
    """一个引擎的事件枢纽。"""

    def __init__(
        self,
        engine: taifeng.AgentEngine,
        *,
        tenant_id: str,
        session_id: str,
        audit: AuditLog,
        store: ControlPlaneStore,
        metrics: PlatformMetrics,
        capture_requests: bool = False,
        on_turn_end: Callable[[str], None] | None = None,
        user_id: str | None = None,
        users: IdentityStore | None = None,
        tracing: TraceWiring | None = None,
        transcript_sink: TranscriptSinkConfig | None = None,
        transcript_kind: TranscriptKind = "artisan",
    ) -> None:
        """
        Args:
            engine: 要订阅的引擎。
            tenant_id: 所属租户。
            session_id: 所属会话。
            audit: 审计写入口。
            store: 控制面存储，用量入账用。
            metrics: 平台指标：一轮结束记结局，按估算入账记一次，用量入账失败记一次。
            capture_requests: 是否把含完整提示词的事件写进审计。
            on_turn_end: 一轮对话结束时的回调，参数是 submission 标识。
            user_id: 会话主人（``SessionRecord.user_id``）：写进每条引擎事件审计的 ``user_id``，
                一轮结束时同时记进按员工的用量。没有主人为 None。
            users: 身份存储，按员工的用量记在这里；会话有主人时必须给。
            tracing: 执行追踪装配（R5-B）。租户开启且会话有主人时，事件同时折成 span；
                配了 OTel 导出时也交给该租户的内核 OTel sink。

        Raises:
            ValueError: 有主人却没给身份存储（按员工的用量无处可记，不悄悄跳过）。
        """
        if user_id is not None and users is None:
            raise ValueError("会话有主人时要给身份存储，按员工的用量记在那里")
        from server.contexts.workshop.work_tasks.execution_context import current_execution

        self._task_accounted = current_execution.get() is not None
        self._on_turn_end = on_turn_end
        self._metrics = metrics
        self._engine = engine
        self._tenant_id = tenant_id
        self._session_id = session_id
        self._user_id = user_id
        self._users = users
        self._audit = audit
        self._store = store
        self._capture_requests = capture_requests
        # 运行时内导入：tracing 依赖 runtime 包，顶层导入会成环
        from server.kernel.telemetry.tracing.collector import tracer_for

        self._tracer = tracer_for(store, tracing, tenant_id, session_id, user_id)
        self._transcript: SessionTranscriptRecorder | None = None
        if transcript_sink is not None:
            from server.kernel.telemetry.transcripts.recorder import SessionTranscriptRecorder

            self._transcript = SessionTranscriptRecorder(
                sink=transcript_sink,
                store=store,
                tenant_id=tenant_id,
                session_id=session_id,
                user_id=user_id,
                kind="work_task" if self._task_accounted else transcript_kind,
                tracing=tracing,
            )
        export = None if tracing is None else tracing.otel_for(tenant_id)
        self._otel = None if export is None else export.sink_for(tenant_id)
        # 引擎每次被创建是一条新的事件流，序号从头计
        self._stream_id = "st_" + secrets.token_hex(8)
        self._streams: dict[str, TurnStream] = {}
        self._suspension_targets: dict[str, frozenset[str]] = {}
        self._finished: set[str] = set()
        self._operation_usage: dict[str, dict[str, dict[str, Any]]] = {}
        self._resolutions = ResolutionLedger(session_id)
        # 每轮对话的流式文本：增量本身不进审计，结束时落一条拼好的全文供回放
        self._texts: dict[str, list[str]] = {}
        self._buffer: list[AuditRecord] = []
        self._expected_delivery = 0
        self._task: asyncio.Task[None] | None = None
        self._flusher: asyncio.Task[None] | None = None
        self._flush_lock = asyncio.Lock()

    async def start(self) -> None:
        """建立全量订阅。返回时订阅已经登记到引擎上，之后发出的事件不会漏。"""
        source = self._engine.subscribe_all_envelopes()
        first = asyncio.ensure_future(anext(source))
        # 让出一次：上面的任务跑到它的第一个等待点，订阅登记在那之前完成
        await asyncio.sleep(0)
        self._task = asyncio.ensure_future(self._consume(source, first))
        self._flusher = asyncio.ensure_future(self._flush_periodically())
        if self._tracer is not None:
            self._tracer.start()

    def open_stream(self, submission_id: str, *, suspension_threads: frozenset[str] | None = None) -> TurnStream:
        """登记一轮对话的事件流。必须在提交返回之后、任何让出点之前调用。"""
        targets = suspension_threads or frozenset({self._engine.thread_id})
        self._suspension_targets[submission_id] = targets
        stream = TurnStream(submission_id, targets)
        self._streams[submission_id] = stream
        return stream

    def watch_resolution(self, submission_id: str, watch: ResolutionWatch) -> None:
        """登记一次送回审批在等内核的结论。与 ``open_stream`` 一样，必须在提交返回之后、
        任何让出点之前调用。"""
        self._resolutions.watch(submission_id, watch)

    async def _consume(
        self,
        source: AsyncIterator[taifeng.DeliveredEvent],
        first: asyncio.Future[taifeng.DeliveredEvent],
    ) -> None:
        """消费全量事件，直到引擎关闭。"""
        try:
            try:
                envelope = await first
            except StopAsyncIteration:
                return
            await self._handle(envelope)
            async for envelope in source:
                await self._handle(envelope)
        finally:
            self._resolutions.close()
            for stream in self._streams.values():
                stream.close()
            self._streams.clear()
            await self._flush()

    async def _handle(self, envelope: taifeng.DeliveredEvent) -> None:
        """处理一条事件：查漏、分发、记审计、入账。"""
        event = envelope.event
        if envelope.delivery_seq != self._expected_delivery:
            # 投递序号跳号 = 内核因队列满丢了事件。审计不完整必须留痕
            self._buffer.append(
                self._record(
                    "audit_gap",
                    event,
                    {"expected": self._expected_delivery, "received": envelope.delivery_seq},
                    seq=None,
                )
            )
        self._expected_delivery = envelope.delivery_seq + 1

        kind = event.msg.kind
        if self._tracer is not None:
            self._tracer.handle(event)
        if self._transcript is not None:
            await self._transcript.on_event(event)
        if self._otel is not None:
            # 内核 sink 自己吞掉导出异常，不会打断审计与对话
            await self._otel.handle(event)
        if kind in RESOLUTION_KINDS:
            # 先让等这次送回结论的一方做完（例如补过闸记录），调用方看到结论时审计已经齐了
            await self._resolutions.settle(event)
        targets = self._suspension_targets.get(event.submission_id)
        terminal = is_terminal(event, targets) and event.submission_id not in self._finished
        if kind in TERMINAL_KINDS and isinstance(event.msg.data.get('usage'), dict):
            thread = str(event.msg.data.get('thread_id', self._engine.thread_id))
            self._operation_usage.setdefault(event.submission_id, {})[thread] = event.msg.data['usage']
        if kind == "assistant_text":
            self._texts.setdefault(event.submission_id, []).append(str(event.msg.data.get("delta", "")))
        if kind not in STREAMING_KINDS and (kind not in SENSITIVE_KINDS or self._capture_requests):
            self._buffer.append(self._record(kind, event, dict(event.msg.data), seq=event.seq))
        if terminal:
            # 确认终态的审计/用量先完成，客户端紧接着读pending不会看到旧快照。
            await self._finish(event)
            self._finished.add(event.submission_id)
            self._suspension_targets.pop(event.submission_id, None)
        elif len(self._buffer) >= _FLUSH_SIZE:
            await self._flush()
        stream = self._streams.get(event.submission_id)
        if stream is not None:
            stream.push(event)
            if terminal or stream.overflowed:
                self._streams.pop(event.submission_id, None)

    async def _finish(self, event: taifeng.EventMsg) -> None:
        """一轮（或送回审批的那一次）结束：移出在途、落回复全文、入账，并写出审计。"""
        outcome = turn_outcome(event)
        # 以取消结束、又没有结论的送回（排队中被停）内核没处理，不算等不到结论
        # 只有排队时的 turn_failed(cancelled) 证明根本没有开始应用决定。
        await self._resolutions.ended(event.submission_id,
            cancelled=event.msg.kind == "turn_failed" and outcome == "cancelled")
        text = "".join(self._texts.pop(event.submission_id, []))
        # 送回审批被拒或只核销了一部分：没有采样，不落回复全文、不计一轮
        if event.msg.kind not in RESUME_ENDING_KINDS and outcome != "aborted":
            self._buffer.append(self._record("turn_text", event, {"text": text}, seq=None))
            await self._account(event)
            if self._transcript is not None:
                err_code = str(event.msg.data.get("kind") or "") or None if outcome == "failed" else None
                await self._transcript.finish_turn(
                    event.submission_id, text=text, outcome=outcome, error_code=err_code,
                )
        await self._flush()
        if self._buffer:
            raise RuntimeError('终态审计尚未落盘，不发布成功终态')
        if self._on_turn_end is not None:
            self._on_turn_end(event.submission_id)
        self._metrics.turn_ended(outcome)

    def _record(
        self, kind: str, event: taifeng.EventMsg, data: dict[str, Any], *, seq: int | None
    ) -> AuditRecord:
        """事件 → 审计记录。"""
        return AuditRecord(
            tenant_id=self._tenant_id,
            source="engine",
            kind=kind,
            at=event.timestamp.timestamp(),
            actor="engine",
            session_id=self._session_id,
            stream=self._stream_id if seq is not None else None,
            seq=seq,
            data={"submission_id": event.submission_id, **sanitize(data),
                  'operation_terminal': is_terminal(event, self._suspension_targets.get(event.submission_id))
                  and event.submission_id not in self._finished},
            user_id=self._user_id,
        )

    async def _account(self, event: taifeng.EventMsg) -> None:
        """一轮对话结束时把用量入账：租户总量，会话有主人的再记一笔按员工的（数额相同，含被停下
        的一轮的估算）。优先用含子 skill 在内的整棵树的用量。

        先记租户总量，记成了才记按员工的：租户那笔失败时员工那笔也不记，保证各员工之和不大于
        租户总量（员工那笔失败只让按员工的少算）。"""
        if self._task_accounted:
            return
        data = event.msg.data
        usage = data.get("subtree_usage") or data.get("usage") or {}
        collected = self._operation_usage.pop(event.submission_id, {})
        if collected:
            # 子链Resume的根subtree_usage可能只含根续跑；每线程终态usage是不重叠的实测下限。
            usage = {key: max(int(usage.get(key) or 0),
                     sum(int(part.get(key) or 0) for part in collected.values()))
                     for key in ('input_tokens', 'output_tokens', 'total_tokens')}
        if not isinstance(usage, dict):
            return
        input_tokens = int(usage.get("input_tokens") or 0)
        output_tokens = int(usage.get("output_tokens") or 0)
        total = int(usage.get("total_tokens") or 0) or input_tokens + output_tokens
        estimated = self._interrupted_input_estimate(event)
        amounts = {
            "input_tokens": input_tokens + estimated,
            "output_tokens": output_tokens,
            "total_tokens": total + estimated,
            "turns": 1,
        }
        day = usage_day(event.timestamp.timestamp())
        charged = await self._charge(
            "", lambda: self._store.add_usage(self._tenant_id, day, **amounts)
        )
        user_id, users = self._user_id, self._users
        if charged and user_id is not None:
            assert users is not None  # 构造时已校验
            await self._charge(
                "按员工的", lambda: users.add_user_usage(self._tenant_id, day, user_id, **amounts)
            )

    async def _charge(self, what: str, write: Callable[[], Awaitable[object]]) -> bool:
        """入一笔账，返回是否记成了。

        不让一轮对话因为入账失败而失败；这一笔不再补记，记错误日志并计入指标
        ``xuanpu_usage_write_failures_total``。
        """
        try:
            await write()
        except Exception:
            self._metrics.usage_write_failed()
            logger.exception("会话 %s 的%s用量入账失败", self._session_id, what)
            return False
        return True

    def _interrupted_input_estimate(self, event: taifeng.EventMsg) -> int:
        """被停下的那一轮里被打断的那次采样，估算它的输入 token；不是被停下的一轮返回 0。

        被打断的采样没有收尾，内核报不出它的用量，但 provider 照样按 prompt 收费；计 0 的话，
        长上下文 + 收到第一个增量就停，可以绕过当天的 token 配额。这里取内核按上次实测用量
        校准过的上下文估算（``introspect()["context_tokens"]``）顶上，宁可多算。停在工具执行
        而不是采样中时同样按此计入。拿不到估算就记警告、按 0 入账，审计里留一条带 ``error``
        的 ``usage_estimated``。
        """
        data = event.msg.data
        if event.msg.kind != "turn_completed" or data.get("end_reason") != "cancelled":
            return 0
        record: dict[str, Any] = {"estimated_input_tokens": 0, "reason": "cancelled"}
        try:
            record["estimated_input_tokens"] = int(self._engine.introspect()["context_tokens"])
        except Exception as exc:
            logger.warning(
                "会话 %s 被停下的一轮拿不到上下文估算，按 0 入账",
                self._session_id,
                exc_info=True,
            )
            record["error"] = type(exc).__name__
        self._buffer.append(self._record("usage_estimated", event, record, seq=None))
        self._metrics.usage_estimated()
        return int(record["estimated_input_tokens"])

    async def _flush(self) -> None:
        """把缓冲里的审计记录写出去。写失败时放回缓冲，等下一次重试。"""
        async with self._flush_lock:
            if not self._buffer:
                return
            batch, self._buffer = self._buffer, []
            try:
                await self._audit.engine(batch)
            except Exception:
                logger.exception("会话 %s 的 %d 条审计记录写入失败，稍后重试", self._session_id, len(batch))
                self._buffer = batch + self._buffer

    async def _flush_periodically(self) -> None:
        """定时把攒着的审计记录写出去。"""
        while True:
            await asyncio.sleep(_FLUSH_INTERVAL_SECONDS)
            await self._flush()

    async def close(
        self,
        *,
        unfinished_state: SpanState | None = None,
        unfinished_reason: str | None = None,
    ) -> None:
        """停止分发并写完缓冲。引擎关闭后调用。"""
        if self._flusher is not None:
            self._flusher.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._flusher
        if self._task is not None:
            if not self._task.done():
                self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._task
        await self._flush()
        if self._tracer is not None:
            await self._tracer.close(
                unfinished_state=unfinished_state, unfinished_reason=unfinished_reason,
            )


__all__ = [
    "RESUME_ENDING_KINDS",
    "TERMINAL_KINDS",
    "EngineEventHub",
    "SessionRef",
    "SubmissionIndex",
    "TurnStream",
    "is_terminal",
    "turn_outcome",
]
