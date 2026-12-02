"""归位：主人一句话里的东西由代码收进各自的地方，不问主人怎么分类（设计稿第 5 节「一轮管家」）。

- 事项：在 ``agenda.list_matters`` 里挑标题出现在提示或原话里的（取最长的），没有就以管家身份
  ``agenda.create_matter`` 新建；
- 附件：从 ``Storage.blobs`` 取字节，``VaultApi.store(..., matter_id=...)`` 收进资料库，标
  ``UNVERIFIED_LABEL``（文件内容不是主人亲口说的，合并评审 M2）；
- 事实：整条锚在主人原话里（``fact_anchored``：值逐字在、主语站得住、不是转述）、且本轮没碰过
  外来内容的，经 ``MemoryApi.record`` 记成 ``owner_said``、标主人；锚不住的是模型推的，记
  ``inferred``、标 ``UNVERIFIED_LABEL``；本轮碰过外来内容的记 ``pending``、标外部——都不当主人的话；
- 约定：以管家身份经命令总线 ``agenda.record_commitment``，带出处消息与事项。

新建事项与记约定的来源按 ``acting.origin_for``：标题等逐字出自主人原话才 ``owner_said``，事项标题
取自模型的提示、缺省的「随手收下的」、模型整理的约定都是 ``butler_drafted``；本轮碰过外来内容时
标签加上外部、来源 ``external_derived``。

每归一样发一条 ``steward.ItemFiled``（执行者是管家；事项只在新建时发）。新建事项与记约定都是
``change="create"`` 的命令，只新建、不按 id 覆盖已有记录（协调者教训）。日志与异常里不放主人的话。

同一条话重跑一轮（``TurnProgress``）：已办成的事项、文件、事实、约定直接沿用，不再办、不再发
``ItemFiled``；派命令时带按主人消息 id 算的幂等键。
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Any

from server.contexts.memory.api import AssertionDraft, SubjectRef
from server.contexts.steward.adapters.documents import PendingEvent
from server.contexts.steward.application.acting import BUTLER
from server.contexts.steward.domain.intent import SELF_SUBJECTS, fact_anchored
from server.contexts.steward.domain.labels import UNVERIFIED_LABEL
from server.contexts.steward.events import ItemFiled
from server.contexts.steward.proactive.rules import stable_id
from server.kernel.errors import ConflictError
from server.kernel.scope import EXTERNAL_LABEL, OWNER_LABEL
from server.kernel.storage.ports import BlobRef

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence

    from server.contexts.memory.api import MemoryApi, Provenance
    from server.contexts.steward.adapters.documents import StewardDocuments
    from server.contexts.steward.application.acting import ButlerActions
    from server.contexts.steward.application.progress import TurnProgress
    from server.contexts.steward.domain.intent import CommitmentDraft, FactDraft
    from server.contexts.steward.domain.messages import Message
    from server.contexts.vault.api import VaultApi
    from server.kernel.commands import CommandBus
    from server.kernel.scope import Label, Scope
    from server.kernel.storage.ports import Storage

_log = logging.getLogger(__name__)

DEFAULT_MATTER_TITLE = "随手收下的"
"""没有合适的事项、也没有提示时，新建（或沿用）的事项标题。"""


_SUBJECT_LOOKUP = 20
"""按名字找已有实体时最多看几个。"""


async def subject_of(memory: MemoryApi, scope: Scope, name: str) -> str | SubjectRef:
    """领会里的主语（主人原话里的称呼）换成记忆认的主语。

    记忆的字符串主语只认实体 id（``self`` 是主人自己），所以：指主人自己的写法（「主人」「我」……）
    交 ``"self"``；名字（或别名）恰好对上一个已有实体就交它的 id；否则按名字引用一个人
    （``SubjectRef("person", name)``，记忆没有就新建）。
    """
    if name.strip().casefold() in SELF_SUBJECTS:
        return "self"
    hits = [e for e in await memory.entities(scope, q=name, limit=_SUBJECT_LOOKUP)
            if e.name == name or name in e.aliases]
    if len(hits) == 1:
        return hits[0].id
    return SubjectRef("person", name)


class MatterUnavailable(ConflictError):  # noqa: N818 —— 与平台错误同一族的命名
    """事项既挑不出、也建不成（建事项的命令被拒或没交回 id）。"""

    code = "matter_unavailable"


def pick_matter(items: Sequence[dict[str, Any]], *, hint: str | None,
                text: str) -> str | None:
    """标题等于提示、或包含在提示或原话里的事项，取标题最长的那件的 id；都不沾边为 None。"""
    best: tuple[int, str] | None = None
    for item in items:
        title = str(item.get("title") or "")
        if not title:
            continue
        hit = (hint is not None and title in hint) or title in text
        if hit and (best is None or len(title) > best[0]):
            best = (len(title), str(item["id"]))
    return None if best is None else best[1]


def _same_title(items: Sequence[dict[str, Any]], title: str) -> str | None:
    """标题恰好相同的事项 id（沿用「随手收下的」这类缺省事项，不每次新建）。"""
    for item in items:
        if item.get("title") == title:
            return str(item["id"])
    return None


class Filing:
    """归位：事项、附件、事实、约定。"""

    def __init__(self, *, actions: ButlerActions, bus: Callable[[], CommandBus],
                 vault: Callable[[], VaultApi], memory: Callable[[], MemoryApi],
                 storage: Callable[[], Storage], docs: StewardDocuments) -> None:
        """注入管家派命令的入口、总线（查事项）、资料库、记忆、存储（取附件）与文档读写。"""
        self._actions = actions
        self._bus = bus
        self._vault = vault
        self._memory = memory
        self._storage = storage
        self._docs = docs

    async def _filed(self, scope: Scope, message_id: str, ref_kind: str, ref_id: str,
                     matter_id: str | None) -> None:
        """以管家的身份发一条 ``ItemFiled``。"""
        payload = ItemFiled.model_validate({
            "source_message_id": message_id, "ref_kind": ref_kind, "ref_id": ref_id,
            "matter_id": matter_id}).model_dump()
        await self._docs.record_events(scope.as_actor(BUTLER),
                                       [PendingEvent("steward.ItemFiled", payload)])

    async def resolve_matter(self, scope: Scope, *, hint: str | None, text: str,
                             tainted: bool, progress: TurnProgress) -> str:
        """挑一件进行中的事项；挑不出就新建（标题用提示，没有提示用「随手收下的」）。

        ``text`` 是主人的原话（比对标题，也是新建时定来源的依据）；``tainted`` 为真表示本轮碰过
        外来内容。这一轮已挑过的直接沿用。

        Raises:
            MatterUnavailable: 建事项的命令没办成或没交回 id。
        """
        done = progress.get("matter")
        if done is not None:
            return done
        listed = await self._bus().query(scope, "agenda.list_matters", {"status": "active"})
        items: list[dict[str, Any]] = list(listed.get("items", []))
        title = hint.strip() if hint and hint.strip() else DEFAULT_MATTER_TITLE
        found = pick_matter(items, hint=hint, text=text) or _same_title(items, title)
        if found is None:
            found = await self._create_matter(scope, title, text, tainted, progress)
        await progress.put("matter", found)
        return found

    async def _create_matter(self, scope: Scope, title: str, text: str, tainted: bool,
                             progress: TurnProgress) -> str:
        """以管家身份新建事项并发 ``ItemFiled``；没办成抛 ``MatterUnavailable``。"""
        result = await self._actions.run(scope, "agenda.create_matter", {"title": title},
                                         labels=_labels(tainted=tainted), owner_text=text,
                                         idempotency_key=progress.idempotency_key("matter"))
        matter_id = result.data.get("id") if result.ok else None
        if not isinstance(matter_id, str) or not matter_id:
            _log.warning("新建事项没办成（判定 %s）", result.decision_id)
            raise MatterUnavailable(f"新建事项没办成：{result.reason or '没交回事项 id'}")
        await self._filed(scope, progress.message_id, "matter", matter_id, matter_id)
        return matter_id

    async def file_attachments(self, scope: Scope, message: Message, matter_id: str | None,
                               progress: TurnProgress) -> list[str]:
        """每个附件从存储取出收进资料库（标 ``UNVERIFIED_LABEL``），交回资料库里的文件 id；已收的沿用。"""
        ids: list[str] = []
        for a in message.attachments:
            done = progress.get("file", a.id)
            if done is None:
                data = await self._storage().blobs.get(scope, BlobRef(a.id, a.size,
                                                                      a.content_type))
                ref = await self._vault().store(scope, a.name, data, a.content_type,
                                                label=UNVERIFIED_LABEL, matter_id=matter_id)
                await progress.put("file", ref.id, a.id)
                await self._filed(scope, message.id, "file", ref.id, matter_id)
                done = ref.id
            ids.append(done)
        return ids

    async def file_facts(self, scope: Scope, message: Message, facts: Sequence[FactDraft], *,
                         tainted: bool, progress: TurnProgress) -> list[str]:
        """记下领会出的事实，交回其中记成 ``owner_said`` 的断言 id（出处核对只认这些）。

        出处与标签见模块文档；``tainted`` 为真表示本轮碰过外来内容。已记过的沿用。

        Raises:
            ValueError: 消息不是主人的（只有主人的话能记成 ``owner_said``）。
        """
        if message.role != "owner" or message.label.trust != "owner":
            raise ValueError("只有主人的话能记成 owner_said")
        owner_ids: list[str] = []
        for fact in facts:
            key = stable_id("", fact.subject, fact.predicate, fact.value)
            provenance, label = _fact_provenance(fact, message.text, tainted=tainted)
            done = progress.get("fact", key)
            if done is None:
                memory = self._memory()
                recorded = await memory.record(scope, AssertionDraft(
                    subject=await subject_of(memory, scope, fact.subject),
                    predicate=fact.predicate, value=fact.value,
                    provenance=provenance, source_kind="conversation",
                    source_ref=message.id, label=label))
                done = recorded.id
                await progress.put("fact", done, key)
                await self._filed(scope, message.id, "assertion", done, None)
            if provenance == "owner_said":
                owner_ids.append(done)
        return owner_ids

    async def file_commitments(self, scope: Scope, message: Message,
                               items: Sequence[CommitmentDraft],
                               matter_id: str | None, progress: TurnProgress, *,
                               tainted: bool = False) -> list[str]:
        """主人说的约定逐条 ``agenda.record_commitment``，交回记下的 id；已记过的沿用。

        被拒的记 WARNING、不计入（调用方比条数，照实告诉主人）。
        """
        ids: list[str] = []
        for item in items:
            key = stable_id("", item.title, item.due_at.isoformat(), item.counterparty,
                            item.direction)
            ref = progress.get("commitment", key)
            if ref is None:
                ref = await self._record_commitment(scope, message, item, matter_id,
                                                    progress.idempotency_key("commitment", key),
                                                    tainted=tainted)
                if ref is None:
                    continue
                await progress.put("commitment", ref, key)
                await self._filed(scope, message.id, "commitment", ref, matter_id)
            ids.append(ref)
        return ids

    async def _record_commitment(self, scope: Scope, message: Message, item: CommitmentDraft,
                                 matter_id: str | None, key: str, *,
                                 tainted: bool) -> str | None:
        """派一条 ``agenda.record_commitment``；没办成记 WARNING 交回 None。"""
        payload = {"title": item.title, "due_at": item.due_at.isoformat(),
                   "counterparty": item.counterparty, "direction": item.direction,
                   "source_message_id": message.id, "matter_id": matter_id}
        result = await self._actions.run(scope, "agenda.record_commitment", payload,
                                         labels=_labels(tainted=tainted),
                                         owner_text=message.text,
                                         idempotency_key=key)
        ref = result.data.get("id") if result.ok else None
        if not isinstance(ref, str) or not ref:
            _log.warning("约定没记下（判定 %s）", result.decision_id)
            return None
        return ref


def _labels(*, tainted: bool) -> tuple[Label, ...]:
    """归位派命令的标签：主人原话，本轮碰过外来内容时加上外部。"""
    return (OWNER_LABEL, EXTERNAL_LABEL) if tainted else (OWNER_LABEL,)


def _fact_provenance(fact: FactDraft, text: str, *,
                     tainted: bool) -> tuple[Provenance, Label]:
    """一条事实的出处与标签：碰过外来内容 → pending/外部；没整条锚在原话里 → inferred；否则主人说的。"""
    if tainted:
        return "pending", EXTERNAL_LABEL
    if not fact_anchored(fact, text):
        return "inferred", UNVERIFIED_LABEL
    return "owner_said", OWNER_LABEL
