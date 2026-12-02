"""收下与回执：主人的话先存下，窗口内办完就回真回复，否则给「在办」回执，办完再补回复。

流程：

- ``receive`` 校验后在一个事务里写主人原话与 ``MessageReceived``（``claim_request``），把这一轮
  放进收件箱，最多等 ``ack_window_seconds``；办完交回 ``state="done"``，没办完写一条
  ``WORKING_ACK`` 的管家消息与 ``AckSent``，交回 ``state="working"``。
- 同一 ``request_id``：进程内正在办的直接共用那一轮（并发重发也只认领一次）；库里已有的按
  存着的状态交回（办完交回回复，有回执交回回执，否则等窗口）。
- ``run`` 是工作者：每位主人一条按到达顺序的队列（同一主人一次办一轮，不同主人并行），
  空闲 ``lane_idle_seconds`` 秒后这条队列的任务退出，有新的再起。
- ``recover`` 在启动时把库里没办完的请求按主人消息的序号重新排队。

``receive`` 与 ``say`` 只收主人本人的话：作用域的执行者必须是主人本人
（``actor.kind == "owner"`` 且 ``actor.id == owner_id``），否则抛 ``PermissionDeniedError``，什么都不存——
管家、匠人、系统都不能以主人的名义说话（合并评审 I3）。上传的附件标 ``inferred``：文件里的字不是主人
亲口说的（合并评审 M2）。

主人的话与 ``MessageReceived`` 用主人的作用域写；回执、回复与它们的事件用管家执行者的作用域写。
回执与回复都改写同一份请求记录，所以同一轮的这两次写由这一轮自己的锁串行，写前重读最新版本。
"""

from __future__ import annotations

import logging
import math
import time
from dataclasses import dataclass, field, replace
from typing import TYPE_CHECKING

import anyio
from ulid import ULID

from server.contexts.steward.adapters.documents import PendingEvent
from server.contexts.steward.api import ConversationReply
from server.contexts.steward.application.ports import TurnOutcome
from server.contexts.steward.butler.multimodal import sniff_image_media_type
from server.contexts.steward.domain.claims import ButlerReply
from server.contexts.steward.domain.labels import UNVERIFIED_LABEL
from server.contexts.steward.domain.messages import Attachment, Message, message_json
from server.contexts.steward.domain.wording import WORKING_ACK
from server.contexts.steward.events import AckSent, MessageReceived, ReplySent
from server.kernel.errors import InvalidRequestError, NotFoundError, PermissionDeniedError
from server.kernel.scope import OWNER_LABEL, Actor, OwnerInactive
from server.kernel.storage.ports import BlobRef

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable, Sequence
    from datetime import datetime

    from anyio.abc import TaskGroup
    from anyio.streams.memory import MemoryObjectReceiveStream, MemoryObjectSendStream

    from server.contexts.steward.adapters.documents import RequestRecord, StewardDocuments
    from server.contexts.steward.api import UploadedFile
    from server.contexts.steward.application.ports import ButlerTurnRunner
    from server.contexts.steward.domain.messages import MessagePage
    from server.kernel.scope import OwnerId, Scope, ScopeIssuer
    from server.kernel.storage.ports import Storage

logger = logging.getLogger(__name__)

BUTLER = Actor("butler", "butler")
RUNNER_ERROR_TEXT = "这件事办到一半出了错，我记下了，稍后再试或换个说法告诉我。"
UPLOAD_PREFIX = "steward/uploads"
RECOVER_ACTOR_ID = "steward.turns"
MAX_REQUEST_ID = 200
MAX_FILES = 8
MAX_FILE_BYTES = 25 * 1024 * 1024
# 声明的图片类型的常见别名，核对魔数前先归一
_IMAGE_ALIASES = {"image/jpg": "image/jpeg", "image/pjpeg": "image/jpeg"}
# 魔数表认得的图片类型：声明为这几种的必须名副其实
_SNIFFED_IMAGES = frozenset({"image/png", "image/jpeg", "image/gif", "image/webp"})


def _new_message_id() -> str:
    """新消息 id：``msg_`` 加 ULID。"""
    return f"msg_{ULID()}"


def _base_type(content_type: str) -> str:
    """去掉参数、转小写、归一别名的媒体类型。"""
    base = content_type.split(";", 1)[0].strip().lower()
    return _IMAGE_ALIASES.get(base, base)


def _check_image(f: UploadedFile) -> None:
    """声明为 png/jpeg/gif/webp 的文件按魔数核对，认不出或与声明不符抛 InvalidRequestError。

    其余 ``image/*``（heic、svg+xml 等，魔数表不认识）当普通文件收下，不核对。
    """
    declared = _base_type(f.content_type)
    if declared not in _SNIFFED_IMAGES:
        return
    sniffed = sniff_image_media_type(f.data)
    if sniffed != declared:
        raise InvalidRequestError(
            f"文件 {f.name!r} 声明是 {declared}，内容却不是（识别为 {sniffed or '非图片'}）")


def validate_request(request_id: str, text: str, files: Sequence[UploadedFile]) -> None:
    """校验一次对话请求；不合格抛 InvalidRequestError。"""
    if not request_id or len(request_id) > MAX_REQUEST_ID:
        raise InvalidRequestError(f"request_id 必须非空且不超过 {MAX_REQUEST_ID} 字")
    if not text.strip() and not files:
        raise InvalidRequestError("话与文件不能都为空")
    if len(files) > MAX_FILES:
        raise InvalidRequestError(f"一次至多 {MAX_FILES} 个文件，收到 {len(files)} 个")
    for f in files:
        if len(f.data) > MAX_FILE_BYTES:
            raise InvalidRequestError(f"文件 {f.name!r} 超过 25 MiB")
        _check_image(f)


def require_owner_speaker(scope: Scope) -> None:
    """说话的必须是主人本人；不是抛 ``PermissionDeniedError``（不把别人的话存成主人的话）。"""
    actor = scope.actor
    if actor.kind != "owner" or actor.id != scope.owner_id:
        raise PermissionDeniedError("只有主人本人能在对话里说话")


def _card_kinds(m: Message) -> list[str]:
    """消息里各卡片的 kind（与对外 JSON 一致）。"""
    return [c["kind"] for c in message_json(m)["cards"]]


@dataclass(eq=False)
class _Turn:
    """进程内的一轮：认领结果、回执、回复，以及等它的人用的事件与锁。"""

    scope: Scope
    request_id: str
    claimed: anyio.Event = field(default_factory=anyio.Event)
    done: anyio.Event = field(default_factory=anyio.Event)
    lock: anyio.Lock = field(default_factory=anyio.Lock)
    owner_message: Message | None = None
    ack: Message | None = None
    reply: Message | None = None
    aborted: bool = False
    # 已放进收件箱：从此这一轮归工作者，认领方被取消也不能撤下它
    queued: bool = False
    # 这是主人的第一条消息：工作者分派时在后台调 on_first_message
    first: bool = False

    @property
    def key(self) -> tuple[OwnerId, str]:
        """进程内登记用的键：主人加 request_id。"""
        return self.scope.owner_id, self.request_id

    def message(self) -> Message:
        """已认领的主人消息；还没认领就调是编程错误。"""
        if self.owner_message is None:
            raise RuntimeError(f"请求 {self.request_id} 还没认领到主人消息")
        return self.owner_message


@dataclass(eq=False)
class _Lane:
    """一位主人的队列：按到达顺序的流，加一个「有新活」的唤醒事件。"""

    send: MemoryObjectSendStream[_Turn]
    recv: MemoryObjectReceiveStream[_Turn]
    wake: anyio.Event


class ConversationService:
    """对话入口：收下、回执、排队、补办；实现 ``ConversationApi``。"""

    def __init__(self, docs: StewardDocuments, runner: Callable[[], ButlerTurnRunner], *,
                 blobs: Callable[[], Storage], clock: Callable[[], datetime],
                 ack_window_seconds: float, issuer: Callable[[], ScopeIssuer],
                 monotonic: Callable[[], float] = time.monotonic,
                 on_first_message: Callable[[Scope], Awaitable[None]] | None = None,
                 lane_idle_seconds: float = 60.0) -> None:
        """依赖都延迟取（组合时还没装好）。

        ``blobs`` 返回存储（存附件、列主人用）；``issuer`` 返回签发器（``recover`` 用它为每位
        主人签系统作用域读库、签主人作用域重跑这一轮）；``monotonic`` 量回执延迟；
        ``on_first_message`` 在某位主人第一条消息写下后调一次（由 ``run`` 在后台调，不占回执窗口）；``lane_idle_seconds`` 是每位主人
        的队列任务空闲多久退出。
        """
        self._docs = docs
        self._runner = runner
        self._storage = blobs
        self._clock = clock
        self._window = ack_window_seconds
        self._issuer = issuer
        self._monotonic = monotonic
        self._on_first_message = on_first_message
        self._idle = lane_idle_seconds
        self._inflight: dict[tuple[OwnerId, str], _Turn] = {}
        self._lanes: dict[OwnerId, _Lane] = {}
        self._inbox_send, self._inbox_recv = anyio.create_memory_object_stream[_Turn](math.inf)

    # ---- 对外 ----

    async def receive(self, scope: Scope, *, request_id: str, text: str,
                      files: Sequence[UploadedFile] = ()) -> ConversationReply:
        """收下主人一条话，至多等回执窗口；办完交回回复，没办完交回「在办」回执。"""
        started = self._monotonic()
        require_owner_speaker(scope)
        validate_request(request_id, text, files)
        turn = await self._obtain(scope, request_id, text, files)
        if turn.reply is not None:
            return self._finished(turn)
        if turn.ack is not None:
            return self._working(turn)
        remaining = self._window - (self._monotonic() - started)
        with anyio.move_on_after(max(remaining, 0.0)):
            await turn.done.wait()
        if turn.reply is not None:
            return self._finished(turn)
        await self._ensure_ack(turn, started)
        return self._finished(turn) if turn.reply is not None else self._working(turn)

    async def say(self, scope: Scope, text: str, *, request_id: str,
                  files: Sequence[UploadedFile] = ()) -> ConversationReply:
        """同 ``receive``，但一直等到这一轮办完（给评测）；要有 ``run`` 在跑。"""
        require_owner_speaker(scope)
        validate_request(request_id, text, files)
        turn = await self._obtain(scope, request_id, text, files)
        await turn.done.wait()
        if turn.reply is None:
            raise RuntimeError(f"请求 {request_id} 这一轮没能写下回复（已记日志，重启后补办）")
        return self._finished(turn)

    async def soul_is_default(self, scope: Scope) -> bool:
        """魂是否还是缺省（主人没改过）。"""
        return await self._docs.get_soul(scope) is None

    async def history(self, scope: Scope, *, before: str | None, limit: int) -> MessagePage:
        """翻以前的对话（正序的一页）。"""
        return await self._docs.page(scope, before=before, limit=limit)

    async def search(self, scope: Scope, q: str) -> list[Message]:
        """全文检索以前的对话。"""
        return await self._docs.search(scope, q)

    # ---- 认领 ----

    async def _obtain(self, scope: Scope, request_id: str, text: str,
                      files: Sequence[UploadedFile]) -> _Turn:
        """拿到这次请求的那一轮：进程内已有就共用，否则自己认领（认领前先登记，挡住并发重发）。"""
        key = (scope.owner_id, request_id)
        while (existing := self._inflight.get(key)) is not None:
            await existing.claimed.wait()
            if not existing.aborted:
                return existing
            # 那一次认领失败已撤下登记，重来一遍（可能轮到自己认领）
        turn = _Turn(scope, request_id)
        self._inflight[key] = turn
        try:
            await self._claim(turn, text, files)
        except BaseException:
            # 已排队的一轮归工作者，不撤；没排队的才撤下，让等着的人或重发重来
            if not turn.queued:
                self._forget(turn)
                turn.aborted = True
            raise
        finally:
            turn.claimed.set()
        if turn.done.is_set():
            self._forget(turn)
        return turn

    async def _claim(self, turn: _Turn, text: str, files: Sequence[UploadedFile]) -> None:
        """认领：库里没有就写主人消息并排队；库里有就按存着的状态接手。"""
        scope = turn.scope
        record = await self._docs.get_request(scope, turn.request_id)
        if record is not None:
            await self._adopt(turn, record)
            return
        message_id = _new_message_id()
        attachments = await self._store_files(scope, message_id, files)
        message = Message(id=message_id, role="owner", text=text, at=self._clock(),
                          attachments=attachments, commission_ids=(), cards=(),
                          label=OWNER_LABEL, n=0)
        received = MessageReceived(message_id=message_id, attachment_count=len(attachments))
        record, stored, is_new = await self._docs.claim_request(
            scope, turn.request_id, message,
            events=[PendingEvent("steward.MessageReceived", received.model_dump())])
        if not is_new:
            # 别处抢先认领了：这次存的附件用不上
            await self._drop_files(scope, attachments)
            await self._adopt(turn, record)
            return
        turn.owner_message = stored
        turn.first = stored.n == 1
        self._enqueue(turn)

    async def _adopt(self, turn: _Turn, record: RequestRecord) -> None:
        """接手库里已有的请求：办完的取回复；没办完的取回执（若有）并重新排队。"""
        turn.owner_message = await self._load(turn.scope, record.owner_message_id)
        if record.state == "done" and record.reply_message_id is not None:
            turn.reply = await self._load(turn.scope, record.reply_message_id)
            turn.done.set()
            return
        if record.ack_message_id is not None:
            turn.ack = await self._load(turn.scope, record.ack_message_id)
        # 进程内没人在办它（否则 _obtain 会共用那一轮），所以由这里排队
        self._enqueue(turn)

    async def _load(self, scope: Scope, message_id: str) -> Message:
        """读一条请求记录指向的消息；丢了抛 NotFoundError。"""
        m = await self._docs.get_message(scope, message_id)
        if m is None:
            raise NotFoundError(f"请求记录指向的消息 {message_id} 不存在")
        return m

    async def _store_files(self, scope: Scope, message_id: str,
                           files: Sequence[UploadedFile]) -> tuple[Attachment, ...]:
        """附件存进 ``steward/uploads/<消息 id>/<序号>``（标 ``inferred``），交回引用。"""
        out: list[Attachment] = []
        for i, f in enumerate(files):
            ref = await self._storage().blobs.put(
                scope, f"{UPLOAD_PREFIX}/{message_id}/{i}", f.data,
                content_type=f.content_type, label=UNVERIFIED_LABEL)
            out.append(Attachment(ref.key, f.name, f.content_type, ref.size))
        return tuple(out)

    async def _drop_files(self, scope: Scope, attachments: Sequence[Attachment]) -> None:
        """删掉用不上的附件；删不掉记日志（留下的是无主的副本，不影响对话）。"""
        for a in attachments:
            try:
                await self._storage().blobs.delete(scope, BlobRef(a.id, a.size, a.content_type))
            except Exception:
                logger.exception("删不掉用不上的附件 %s，留作孤儿副本", a.id)

    async def _first_message(self, scope: Scope) -> None:
        """主人第一条消息写下后调钩子（工作者在后台调，不占回执窗口）；出错记日志。"""
        if self._on_first_message is None:
            return
        try:
            await self._on_first_message(scope)
        except Exception:
            logger.exception("主人 %s 第一条消息的钩子出错", scope.owner_id)

    def _forget(self, turn: _Turn) -> None:
        """从进程内登记里撤下这一轮（只撤它自己）。"""
        if self._inflight.get(turn.key) is turn:
            del self._inflight[turn.key]

    # ---- 回执与交回 ----

    async def _ensure_ack(self, turn: _Turn, started: float) -> None:
        """窗口过了还没办完：写一条「在办」回执（同一轮只写一次），请求转 working。"""
        async with turn.lock:
            if turn.reply is not None or turn.ack is not None:
                return
            record = await self._docs.get_request(turn.scope, turn.request_id)
            if record is None:
                raise NotFoundError(f"请求 {turn.request_id} 的记录不见了")
            owner_message = turn.message()
            ack = Message(id=_new_message_id(), role="butler", text=WORKING_ACK,
                          at=self._clock(), attachments=(), commission_ids=(), cards=(),
                          label=OWNER_LABEL, n=0, reply_to=owner_message.id)
            latency = int((self._monotonic() - started) * 1000)
            sent = AckSent(message_id=ack.id, latency_ms=latency)
            turn.ack = await self._docs.append_message(
                turn.scope.as_actor(BUTLER), ack,
                events=[PendingEvent("steward.AckSent", sent.model_dump())],
                request=replace(record, ack_message_id=ack.id, state="working"))

    @staticmethod
    def _finished(turn: _Turn) -> ConversationReply:
        """办完的交回：主人的话与回复。"""
        reply = turn.reply
        if reply is None:
            raise RuntimeError(f"请求 {turn.request_id} 还没有回复")
        return ConversationReply(turn.message(), reply, "done", reply.claims, reply.asks_owner)

    @staticmethod
    def _working(turn: _Turn) -> ConversationReply:
        """在办的交回：主人的话与回执。"""
        ack = turn.ack
        if ack is None:
            raise RuntimeError(f"请求 {turn.request_id} 还没有回执")
        return ConversationReply(turn.message(), ack, "working", (), False)

    # ---- 工作者 ----

    def _enqueue(self, turn: _Turn) -> None:
        """放进收件箱，由 ``run`` 分到这位主人的队列；放进去之后这一轮就归工作者。"""
        self._inbox_send.send_nowait(turn)
        turn.queued = True

    async def run(self) -> None:
        """工作者主循环：从收件箱取一轮，分到这位主人的队列；取消即停。只能有一个在跑。

        停下时清掉各主人的队列登记（队列里没办的轮次已由各队列放回收件箱），同一实例可以再跑。
        """
        try:
            async with anyio.create_task_group() as tg:
                async for turn in self._inbox_recv:
                    self._dispatch(tg, turn)
        finally:
            self._lanes.clear()

    def _dispatch(self, tg: TaskGroup, turn: _Turn) -> None:
        """交给这位主人的队列；没有就起一条。"""
        owner = turn.scope.owner_id
        lane = self._lanes.get(owner)
        if lane is None:
            send, recv = anyio.create_memory_object_stream[_Turn](math.inf)
            lane = _Lane(send, recv, anyio.Event())
            self._lanes[owner] = lane
            tg.start_soon(self._lane, owner, lane, name=f"steward-lane-{owner}")
        lane.send.send_nowait(turn)
        lane.wake.set()
        if turn.first:
            # 第一条消息的钩子放到后台，慢了也不拖回执与这一轮
            turn.first = False
            tg.start_soon(self._first_message, turn.scope, name="steward-first-message")

    async def _lane(self, owner: OwnerId, lane: _Lane) -> None:
        """一位主人的队列：按到达顺序一轮一轮办，空闲够久就退出。

        只在 ``receive_nowait`` 落空后等唤醒事件（取消等事件不会丢活）；分派方先放活再唤醒，
        都是同步的，所以超时后唤醒事件没被置位就说明队列确实空着，可以同步撤下退出。
        """
        with lane.send, lane.recv:
            try:
                while True:
                    try:
                        turn = lane.recv.receive_nowait()
                    except anyio.WouldBlock:
                        lane.wake = anyio.Event()
                        with anyio.move_on_after(self._idle):
                            await lane.wake.wait()
                        if lane.wake.is_set():
                            continue
                        del self._lanes[owner]
                        return
                    await self._process(turn)
            finally:
                self._requeue_leftovers(lane)

    def _requeue_leftovers(self, lane: _Lane) -> None:
        """队列被取消时，把还没办的轮次按原顺序放回收件箱，等下次 ``run`` 再分。"""
        while True:
            try:
                self._inbox_send.send_nowait(lane.recv.receive_nowait())
            except anyio.WouldBlock:
                return

    async def _process(self, turn: _Turn) -> None:
        """办一轮并写回复；写不下记日志（请求留着没办完，下次重发或重启补办）。"""
        try:
            outcome = await self._run_turn(turn)
            await self._write_reply(turn, outcome)
        except Exception:
            logger.exception("请求 %s 的回复没能写下，留待补办", turn.request_id)
        finally:
            turn.done.set()
            self._forget(turn)

    async def _run_turn(self, turn: _Turn) -> TurnOutcome:
        """调跑者；出错记日志（不含原话），换成一句出错的回复。"""
        owner_message = turn.message()
        try:
            return await self._runner().run(turn.scope, owner_message)
        except Exception:
            logger.exception("管家这一轮出错（请求 %s，消息 %s）", turn.request_id,
                             owner_message.id)
            return TurnOutcome(reply=ButlerReply(RUNNER_ERROR_TEXT))

    async def _write_reply(self, turn: _Turn, outcome: TurnOutcome) -> None:
        """写回复消息与 ``ReplySent``，请求转 done（与回执同锁，写前重读最新版本）。"""
        owner_message = turn.message()
        reply = Message(id=_new_message_id(), role="butler", text=outcome.reply.text,
                        at=self._clock(), attachments=(),
                        commission_ids=outcome.commission_ids, cards=outcome.cards,
                        label=outcome.label, n=0, claims=outcome.reply.claims,
                        asks_owner=outcome.asks_owner, proactive=False,
                        reply_to=owner_message.id)
        sent = ReplySent(message_id=reply.id, reply_to=owner_message.id,
                         card_kinds=_card_kinds(reply), asks_owner=outcome.asks_owner,
                         proactive=False)
        async with turn.lock:
            record = await self._docs.get_request(turn.scope, turn.request_id)
            if record is None:
                raise NotFoundError(f"请求 {turn.request_id} 的记录不见了")
            turn.reply = await self._docs.append_message(
                turn.scope.as_actor(BUTLER), reply,
                events=[PendingEvent("steward.ReplySent", sent.model_dump())],
                request=replace(record, reply_message_id=reply.id, state="done"))

    # ---- 重启补办 ----

    async def recover(self) -> None:
        """把库里没办完的请求按主人消息的序号重新排队（启动时调一次）。"""
        owners = [o async for o in self._storage().owners()]
        for owner_id in owners:
            await self._recover_owner(owner_id)

    async def _recover_owner(self, owner_id: OwnerId) -> None:
        """补办一位主人：系统作用域读库，主人作用域重跑；主人不是 active 就跳过并记日志。"""
        issuer = self._issuer()
        try:
            system = await issuer.system(owner_id, actor_id=RECOVER_ACTOR_ID)
            owner_scope = await issuer.owner(owner_id)
        except OwnerInactive:
            logger.warning("主人 %s 不是 active，跳过补办没办完的对话", owner_id)
            return
        found: list[_Turn] = []
        for record in await self._docs.unfinished_requests(system):
            if (owner_id, record.request_id) in self._inflight:
                continue
            turn = _Turn(owner_scope, record.request_id)
            try:
                turn.owner_message = await self._load(system, record.owner_message_id)
                if record.ack_message_id is not None:
                    turn.ack = await self._load(system, record.ack_message_id)
            except NotFoundError:
                logger.exception("请求 %s 的消息丢了，没法补办", record.request_id)
                continue
            found.append(turn)
        for turn in sorted(found, key=lambda t: t.message().n):
            # 读库期间可能已有重发把它认领进来，再查一次
            if turn.key in self._inflight:
                continue
            self._inflight[turn.key] = turn
            turn.claimed.set()
            self._enqueue(turn)
