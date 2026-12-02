"""``ConversationService``：窗口内回执、同一请求只办一次、按主人排队、重启补办、出错也回话。"""

from __future__ import annotations

import time
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from typing import TYPE_CHECKING

import anyio
import pytest

from server.contexts.steward.adapters.documents import MESSAGES, StewardDocuments
from server.contexts.steward.api import UploadedFile
from server.contexts.steward.application.conversation import (
    RUNNER_ERROR_TEXT,
    ConversationService,
)
from server.contexts.steward.application.ports import TurnOutcome
from server.contexts.steward.domain.claims import ButlerReply
from server.contexts.steward.domain.wording import WORKING_ACK
from server.kernel.errors import InvalidRequestError
from server.kernel.storage.memory import MemoryStorage
from tests.fakes.scope import FakeScopeIssuer, scope_for

if TYPE_CHECKING:
    from collections.abc import AsyncIterator

    from server.contexts.steward.domain.messages import Message
    from server.kernel.scope import Scope

A = scope_for("own_a")
T0 = datetime(2026, 12, 1, 9, 0, tzinfo=UTC)
PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 16


class FakeRunner:
    """测试用跑者：记下收到的话，可设延迟、闸门或抛错。"""

    def __init__(self, *, delay: float = 0.0, gate: anyio.Event | None = None,
                 fail: bool = False) -> None:
        """``delay`` 秒后交回；有 ``gate`` 先等它；``fail`` 时抛 RuntimeError。"""
        self.delay = delay
        self.gate = gate
        self.fail = fail
        self.calls: list[str] = []
        self.scopes: list[Scope] = []

    async def run(self, scope: Scope, message: Message) -> TurnOutcome:
        """办一轮。"""
        self.calls.append(message.text)
        self.scopes.append(scope)
        if self.fail:
            raise RuntimeError("跑者坏了")
        if self.gate is not None:
            await self.gate.wait()
        await anyio.sleep(self.delay)
        return TurnOutcome(reply=ButlerReply(f"回：{message.text}"), asks_owner=True)


def make(runner: FakeRunner, storage: MemoryStorage | None = None, *,
         window: float = 0.2) -> tuple[ConversationService, MemoryStorage, StewardDocuments]:
    """造服务、它的内存存储与文档适配器。"""
    st = storage or MemoryStorage()
    docs = StewardDocuments(lambda: st, clock=lambda: T0)
    svc = ConversationService(docs, lambda: runner, blobs=lambda: st, clock=lambda: T0,
                              ack_window_seconds=window, issuer=FakeScopeIssuer,
                              lane_idle_seconds=0.5)
    return svc, st, docs


@asynccontextmanager
async def running(svc: ConversationService) -> AsyncIterator[None]:
    """在任务组里跑工作者，结束时取消。"""
    async with anyio.create_task_group() as tg:
        tg.start_soon(svc.run)
        yield
        tg.cancel_scope.cancel()


async def all_messages(st: MemoryStorage) -> list[dict[str, object]]:
    """主人名下全部消息正文。"""
    page = await st.documents.query(A, MESSAGES, order_by="n", limit=200)
    return [d.body for d in page.items]


async def wait_done(docs: StewardDocuments, request_id: str) -> None:
    """等到请求办完（至多 3 秒）。"""
    with anyio.fail_after(3):
        while True:
            rec = await docs.get_request(A, request_id)
            if rec is not None and rec.state == "done":
                return
            await anyio.sleep(0.01)


async def test_slow_turn_acks_within_window() -> None:
    """验收 1：跑者要 60 秒，3 秒窗口，5 秒内交回「在办」回执并发 AckSent。"""
    svc, st, _ = make(FakeRunner(delay=60), window=3.0)
    async with running(svc):
        with anyio.fail_after(5):
            out = await svc.receive(A, request_id="r1", text="帮我订周五的会议室")
    assert out.state == "working"
    assert out.reply.text == WORKING_ACK
    assert out.reply.reply_to == out.owner_message.id
    acks = await st.read(A, types=["steward.AckSent"])
    assert len(acks) == 1
    assert acks[0].payload["message_id"] == out.reply.id
    assert 2500 <= acks[0].payload["latency_ms"] < 5000
    assert acks[0].actor.kind == "butler"


async def test_fast_turn_returns_done() -> None:
    """跑者立即交回：state=done，回复写下，ReplySent.proactive 为 False。"""
    runner = FakeRunner()
    svc, st, docs = make(runner)
    async with running(svc):
        out = await svc.receive(A, request_id="r1", text="你好")
    assert out.state == "done"
    assert out.reply.text == "回：你好"
    assert out.asks_owner is True
    assert out.reply.reply_to == out.owner_message.id
    sent = await st.read(A, types=["steward.ReplySent"])
    assert len(sent) == 1
    assert sent[0].payload["proactive"] is False
    assert sent[0].payload["reply_to"] == out.owner_message.id
    assert sent[0].actor.kind == "butler"
    received = await st.read(A, types=["steward.MessageReceived"])
    assert received[0].actor.kind == "owner"
    rec = await docs.get_request(A, "r1")
    assert rec is not None and rec.state == "done"
    assert rec.reply_message_id == out.reply.id
    assert runner.scopes[0] == A


async def test_same_request_id_ten_times() -> None:
    """验收 2：同一 request_id 重发 10 次，一条主人消息、一条回执，跑者只调一次。"""
    gate = anyio.Event()
    runner = FakeRunner(gate=gate)
    svc, st, _ = make(runner)
    async with running(svc):
        outs = [await svc.receive(A, request_id="r1", text="查一下") for _ in range(10)]
        gate.set()
    bodies = await all_messages(st)
    assert sum(1 for b in bodies if b["role"] == "owner") == 1
    assert sum(1 for b in bodies if b["text"] == WORKING_ACK) == 1
    assert runner.calls == ["查一下"]
    assert {o.reply.id for o in outs} == {outs[0].reply.id}
    assert len(await st.read(A, types=["steward.AckSent"])) == 1


async def test_concurrent_same_request_id_runs_once() -> None:
    """并发 10 次同一 request_id：同样只有一条主人消息、一条回执，跑者只调一次。"""
    gate = anyio.Event()
    runner = FakeRunner(gate=gate)
    svc, st, _ = make(runner)
    outs = []

    async def send() -> None:
        """发一次。"""
        outs.append(await svc.receive(A, request_id="r1", text="查一下"))

    async with running(svc):
        async with anyio.create_task_group() as tg:
            for _ in range(10):
                tg.start_soon(send)
        gate.set()
    bodies = await all_messages(st)
    assert sum(1 for b in bodies if b["role"] == "owner") == 1
    assert sum(1 for b in bodies if b["text"] == WORKING_ACK) == 1
    assert runner.calls == ["查一下"]
    assert len(outs) == 10
    assert {o.state for o in outs} == {"working"}
    assert len({o.owner_message.id for o in outs}) == 1


async def test_done_request_replays_reply() -> None:
    """办完的请求再发一次：交回存着的回复，不再跑。"""
    runner = FakeRunner()
    svc, _, _ = make(runner)
    async with running(svc):
        first = await svc.receive(A, request_id="r1", text="你好")
        again = await svc.receive(A, request_id="r1", text="你好")
    assert again.state == "done"
    assert again.reply.id == first.reply.id
    assert runner.calls == ["你好"]


async def test_turns_queue_in_arrival_order_without_blocking_ack() -> None:
    """同一主人连发 3 条：按 1、2、3 办，每条回执都在窗口内交回，不等前一条办完。"""
    runner = FakeRunner(delay=0.5)
    svc, st, docs = make(runner)
    async with running(svc):
        for i in (1, 2, 3):
            start = time.monotonic()
            out = await svc.receive(A, request_id=f"r{i}", text=str(i))
            assert out.state == "working"
            assert time.monotonic() - start < 0.45
        await wait_done(docs, "r3")
    assert runner.calls == ["1", "2", "3"]
    replies = [b for b in await all_messages(st) if str(b["text"]).startswith("回：")]
    assert [b["text"] for b in replies] == ["回：1", "回：2", "回：3"]


async def test_say_waits_for_done() -> None:
    """say 等到这一轮办完，即使超过回执窗口。"""
    svc, _, _ = make(FakeRunner(delay=0.4))
    async with running(svc):
        out = await svc.say(A, "慢一点", request_id="r1")
    assert out.state == "done"
    assert out.reply.text == "回：慢一点"


async def test_recover_requeues_unfinished_turns() -> None:
    """重启补办：旧服务留下 working 的请求，新服务 recover 后写出回复、请求转 done。"""
    st = MemoryStorage()
    old, _, docs = make(FakeRunner(), st)
    # 旧服务的工作者没跑：窗口过了只能给回执
    out = await old.receive(A, request_id="r1", text="记一下")
    assert out.state == "working"
    rec = await docs.get_request(A, "r1")
    assert rec is not None and rec.state == "working"

    runner = FakeRunner()
    new, _, _ = make(runner, st)
    async with running(new):
        await new.recover()
        await wait_done(docs, "r1")
    assert runner.calls == ["记一下"]
    assert runner.scopes[0].actor.kind == "owner"
    rec = await docs.get_request(A, "r1")
    assert rec is not None and rec.reply_message_id is not None
    assert rec.ack_message_id == out.reply.id
    reply = await docs.get_message(A, rec.reply_message_id)
    assert reply is not None and reply.text == "回：记一下"


async def test_runner_error_still_replies() -> None:
    """跑者抛错：仍写一条出错的回复、发 ReplySent，请求转 done。"""
    svc, st, docs = make(FakeRunner(fail=True))
    async with running(svc):
        out = await svc.receive(A, request_id="r1", text="办件事")
    assert out.state == "done"
    assert out.reply.text == RUNNER_ERROR_TEXT
    assert len(await st.read(A, types=["steward.ReplySent"])) == 1
    rec = await docs.get_request(A, "r1")
    assert rec is not None and rec.state == "done"


async def test_fake_image_rejected() -> None:
    """声明 image/png 而数据是文本或 JPEG、9 个文件、空话、空 request_id：都抛 InvalidRequestError。"""
    svc, _, _ = make(FakeRunner())
    fake = UploadedFile("a.png", "image/png", b"this is plain text, not png")
    with pytest.raises(InvalidRequestError):
        await svc.receive(A, request_id="r1", text="看图", files=[fake])
    jpeg_as_png = UploadedFile("b.png", "image/png", b"\xff\xd8\xff" + b"\x00" * 16)
    with pytest.raises(InvalidRequestError):
        await svc.receive(A, request_id="r1b", text="看图", files=[jpeg_as_png])
    nine = [UploadedFile(f"{i}.txt", "text/plain", b"x") for i in range(9)]
    with pytest.raises(InvalidRequestError):
        await svc.receive(A, request_id="r2", text="", files=nine)
    with pytest.raises(InvalidRequestError):
        await svc.receive(A, request_id="r3", text="")
    with pytest.raises(InvalidRequestError):
        await svc.receive(A, request_id="", text="你好")


async def test_attachments_stored_and_first_message_hook() -> None:
    """附件存进 blobs 并挂在主人消息上；第一条消息写下后调一次 on_first_message。"""
    st = MemoryStorage()
    docs = StewardDocuments(lambda: st, clock=lambda: T0)
    seen: list[Scope] = []

    async def first(scope: Scope) -> None:
        """记下被调。"""
        seen.append(scope)

    svc = ConversationService(docs, FakeRunner, blobs=lambda: st, clock=lambda: T0,
                              ack_window_seconds=0.2, issuer=FakeScopeIssuer,
                              on_first_message=first)
    async with running(svc):
        out = await svc.receive(A, request_id="r1", text="",
                                files=[UploadedFile("a.png", "image/png", PNG)])
        await svc.receive(A, request_id="r2", text="第二条")
    att = out.owner_message.attachments
    assert len(att) == 1
    assert att[0].id == f"steward/uploads/{out.owner_message.id}/0"
    assert att[0].size == len(PNG)
    assert seen == [A]
    history = await svc.history(A, before=None, limit=10)
    assert [m.role for m in history.items] == ["owner", "butler", "owner", "butler"]


async def test_heic_accepted_without_sniffing() -> None:
    """image/heic 这类魔数表不认识的图片当普通文件收下。"""
    svc, _, _ = make(FakeRunner())
    heic = UploadedFile("IMG_0001.HEIC", "image/heic", b"\x00\x00\x00\x18ftypheic" + b"\x00" * 8)
    async with running(svc):
        out = await svc.receive(A, request_id="r1", text="", files=[heic])
    assert out.state == "done"
    assert out.owner_message.attachments[0].content_type == "image/heic"


async def test_cancelled_receive_then_resend_runs_once() -> None:
    """第一条消息的钩子永远不返回、receive 半路被取消，再重发同一 request_id：只办一次。

    钩子在工作者后台跑，回执照样在窗口内交回；被取消的那一轮已排队，不会被撤下重排。
    """
    st = MemoryStorage()
    docs = StewardDocuments(lambda: st, clock=lambda: T0)
    hook_entered = anyio.Event()

    async def stuck_hook(scope: Scope) -> None:
        """进来就挂住。"""
        hook_entered.set()
        await anyio.Event().wait()

    gate = anyio.Event()
    runner = FakeRunner(gate=gate)
    svc = ConversationService(docs, lambda: runner, blobs=lambda: st, clock=lambda: T0,
                              ack_window_seconds=0.2, issuer=FakeScopeIssuer,
                              on_first_message=stuck_hook)
    async with running(svc):
        with anyio.move_on_after(0.05):
            await svc.receive(A, request_id="r1", text="记一下")
        with anyio.fail_after(1):
            await hook_entered.wait()
        start = time.monotonic()
        again = await svc.receive(A, request_id="r1", text="记一下")
        assert time.monotonic() - start < 0.45
        assert again.state == "working"
        gate.set()
        await wait_done(docs, "r1")
    bodies = await all_messages(st)
    assert runner.calls == ["记一下"]
    assert sum(1 for b in bodies if b["role"] == "owner") == 1
    assert sum(1 for b in bodies if b["text"] == WORKING_ACK) == 1
    assert sum(1 for b in bodies if b["text"] == "回：记一下") == 1


async def test_run_restarts_on_same_instance() -> None:
    """run 被取消后在同一实例上再跑，照常办新的一轮。"""
    svc, _, _ = make(FakeRunner())
    async with running(svc):
        assert (await svc.receive(A, request_id="r1", text="一")).state == "done"
    async with running(svc):
        assert (await svc.receive(A, request_id="r2", text="二")).state == "done"
