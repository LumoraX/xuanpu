"""归位：主人一句话里的东西由代码收进各自的地方，不问主人怎么分类（设计稿第 5 节「一轮管家」）。

- 事项：在 ``agenda.list_matters`` 里挑标题出现在提示或原话里的（取最长的），没有就以管家身份
  ``agenda.create_matter`` 新建；
- 附件：从 ``Storage.blobs`` 取字节，``VaultApi.store(..., matter_id=...)`` 收进资料库；
- 事实：主人亲口说的经 ``MemoryApi.record`` 记成 ``owner_said``；
- 约定：以管家身份经命令总线 ``agenda.record_commitment``，带出处消息与事项。

每归一样发一条 ``steward.ItemFiled``（执行者是管家；事项只在新建时发）。新建事项与记约定都是
``change="create"`` 的命令，只新建、不按 id 覆盖已有记录（协调者教训）。日志与异常里不放主人的话。
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Any

from server.contexts.memory.api import AssertionDraft
from server.contexts.steward.adapters.documents import PendingEvent
from server.contexts.steward.application.acting import BUTLER
from server.contexts.steward.events import ItemFiled
from server.kernel.errors import ConflictError
from server.kernel.scope import OWNER_LABEL
from server.kernel.storage.ports import BlobRef

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence

    from server.contexts.memory.api import MemoryApi
    from server.contexts.steward.adapters.documents import StewardDocuments
    from server.contexts.steward.application.acting import ButlerActions
    from server.contexts.steward.domain.intent import CommitmentDraft, FactDraft
    from server.contexts.steward.domain.messages import Message
    from server.contexts.vault.api import VaultApi
    from server.kernel.commands import CommandBus
    from server.kernel.scope import Scope
    from server.kernel.storage.ports import Storage

_log = logging.getLogger(__name__)

DEFAULT_MATTER_TITLE = "随手收下的"
"""没有合适的事项、也没有提示时，新建（或沿用）的事项标题。"""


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
                             owner_words: bool, source_message_id: str) -> str:
        """挑一件进行中的事项；挑不出就新建（标题用提示，没有提示用「随手收下的」）。

        ``text`` 是主人的原话（只用来比对标题）；``source_message_id`` 写进新建时的 ``ItemFiled``。

        Raises:
            MatterUnavailable: 建事项的命令没办成或没交回 id。
        """
        listed = await self._bus().query(scope, "agenda.list_matters", {"status": "active"})
        items: list[dict[str, Any]] = list(listed.get("items", []))
        found = pick_matter(items, hint=hint, text=text)
        title = hint.strip() if hint and hint.strip() else DEFAULT_MATTER_TITLE
        found = found or _same_title(items, title)
        if found is not None:
            return found
        result = await self._actions.run(scope, "agenda.create_matter", {"title": title},
                                         labels=(OWNER_LABEL,), owner_words=owner_words)
        matter_id = result.data.get("id") if result.ok else None
        if not isinstance(matter_id, str) or not matter_id:
            _log.warning("新建事项没办成（判定 %s）", result.decision_id)
            raise MatterUnavailable(f"新建事项没办成：{result.reason or '没交回事项 id'}")
        await self._filed(scope, source_message_id, "matter", matter_id, matter_id)
        return matter_id

    async def file_attachments(self, scope: Scope, message: Message,
                               matter_id: str | None) -> list[str]:
        """每个附件从存储取出收进资料库（标签随消息），交回资料库里的文件 id。"""
        ids: list[str] = []
        for a in message.attachments:
            data = await self._storage().blobs.get(scope, BlobRef(a.id, a.size, a.content_type))
            ref = await self._vault().store(scope, a.name, data, a.content_type,
                                            label=message.label, matter_id=matter_id)
            await self._filed(scope, message.id, "file", ref.id, matter_id)
            ids.append(ref.id)
        return ids

    async def file_facts(self, scope: Scope, message: Message,
                         facts: Sequence[FactDraft]) -> list[str]:
        """主人亲口说的事实记成 ``owner_said``，交回断言 id。

        Raises:
            ValueError: 消息不是主人的（只有主人的话能记成 ``owner_said``）。
        """
        if message.role != "owner" or message.label.trust != "owner":
            raise ValueError("只有主人的话能记成 owner_said")
        ids: list[str] = []
        for fact in facts:
            recorded = await self._memory().record(scope, AssertionDraft(
                subject=fact.subject, predicate=fact.predicate, value=fact.value,
                provenance="owner_said", source_kind="conversation", source_ref=message.id,
                label=OWNER_LABEL))
            await self._filed(scope, message.id, "assertion", recorded.id, None)
            ids.append(recorded.id)
        return ids

    async def file_commitments(self, scope: Scope, message: Message,
                               items: Sequence[CommitmentDraft],
                               matter_id: str | None) -> list[str]:
        """主人说的约定逐条 ``agenda.record_commitment``，交回记下的 id。

        被拒的记 WARNING、不计入（调用方比条数，照实告诉主人）。
        """
        ids: list[str] = []
        for item in items:
            payload = {"title": item.title, "due_at": item.due_at.isoformat(),
                       "counterparty": item.counterparty, "direction": item.direction,
                       "source_message_id": message.id, "matter_id": matter_id}
            result = await self._actions.run(scope, "agenda.record_commitment", payload,
                                             labels=(OWNER_LABEL,), owner_words=True)
            ref = result.data.get("id") if result.ok else None
            if not isinstance(ref, str) or not ref:
                _log.warning("约定没记下（判定 %s）", result.decision_id)
                continue
            await self._filed(scope, message.id, "commitment", ref, matter_id)
            ids.append(ref)
        return ids
