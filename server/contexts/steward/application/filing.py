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
from server.contexts.steward.domain.intent import (
    SELF_SUBJECTS,
    EntityKindArg,
    fact_anchored,
    said_in,
)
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


async def subject_of(memory: MemoryApi, scope: Scope, name: str,
                     kind: EntityKindArg) -> str | SubjectRef:
    """领会里的主语（名字 + 明确种类）换成记忆认的主语，绝不以 ``person`` 兜底。

    指主人自己的写法交 ``"self"``；同种类下名字（或别名）恰好对上一个已有实体就交它的 id；
    否则按调用方明确指定的 ``kind`` 构造 ``SubjectRef(kind, name)``。
    """
    cleaned = name.strip()
    if kind == "self" or cleaned.casefold() in SELF_SUBJECTS:
        return "self"
    hits = [
        e for e in await memory.entities(scope, kind=kind, q=cleaned, limit=_SUBJECT_LOOKUP)
        if e.name == cleaned or cleaned in e.aliases
    ]
    if len(hits) == 1:
        return hits[0].id
    return SubjectRef(kind, cleaned)


def _doc_filename(name: str) -> str:
    """文档名归一成资料库文件名（缺扩展名时补 ``.md``）。"""
    cleaned = name.strip()
    return cleaned if cleaned.lower().endswith((".md", ".txt")) else f"{cleaned}.md"


def _render_doc_markdown(name: str, *, matter_name: str | None, folder: str,
                         attributes: dict[str, str], predicate: str, value: str) -> str:
    """动态建档时生成的 Markdown 正文（标题、项目与文件夹、属性、首条记录）。"""
    lines = [f"# {name.strip()}", ""]
    if matter_name and matter_name.strip():
        lines.append(f"- 所属项目：{matter_name.strip()}")
    if folder.strip():
        lines.append(f"- 所属文件夹：{folder.strip()}")
    for attr_key, attr_val in attributes.items():
        k, v = attr_key.strip(), attr_val.strip()
        if k and v:
            lines.append(f"- {k}：{v}")
    lines.extend(["", "## 记录", "", f"- {predicate}：{value}", ""])
    return "\n".join(lines)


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
                         tainted: bool, progress: TurnProgress,
                         matter_id: str | None = None) -> list[str]:
        """记下领会出的事实，交回其中记成 ``owner_said`` 的断言 id（出处核对只认这些）。

        当 ``fact.subject_kind == "document"`` 时，自动定位或新建所属项目、在资料库动态建立
        对应 Markdown 文档并创建/关联 ``document`` 实体，再把主事实与 ``attributes`` 逐条记到该文档实体上。

        Raises:
            ValueError: 消息不是主人的（只有主人的话能记成 ``owner_said``）。
        """
        if message.role != "owner" or message.label.trust != "owner":
            raise ValueError("只有主人的话能记成 owner_said")
        owner_ids: list[str] = []
        for fact in facts:
            key = stable_id("", fact.subject_kind, fact.subject, fact.predicate, fact.value)
            provenance, label = _fact_provenance(fact, message.text, tainted=tainted)
            done = progress.get("fact", key)
            if done is None:
                subject = await self._resolve_fact_subject(
                    scope, message, fact, matter_id=matter_id, label=label,
                    tainted=tainted, progress=progress)
                recorded = await self._memory().record(scope, AssertionDraft(
                    subject=subject, predicate=fact.predicate, value=fact.value,
                    provenance=provenance, source_kind="conversation",
                    source_ref=message.id, label=label))
                done = recorded.id
                await progress.put("fact", done, key)
                await self._filed(scope, message.id, "assertion", done, matter_id)
                await self._file_attributes(
                    scope, message, subject, fact, tainted=tainted, progress=progress)
            if provenance == "owner_said":
                owner_ids.append(done)
        return owner_ids

    async def _resolve_fact_subject(self, scope: Scope, message: Message, fact: FactDraft, *,
                                    matter_id: str | None, label: Label, tainted: bool,
                                    progress: TurnProgress) -> str | SubjectRef:
        """解析事实的主语；文档类自动建档/绑定项目与资料库文件，其余按严格种类匹配或引用。"""
        memory = self._memory()
        if fact.subject_kind != "document":
            return await subject_of(memory, scope, fact.subject, fact.subject_kind)
        doc_matter_id = await self._resolve_doc_matter(
            scope, fact.matter_name, fallback=matter_id, text=message.text,
            tainted=tainted, progress=progress)
        file_id = await self._ensure_doc_file(
            scope, message, fact, doc_matter_id=doc_matter_id, label=label, progress=progress)
        return await self._ensure_doc_entity(
            scope, message, fact.subject, doc_matter_id=doc_matter_id,
            file_id=file_id, tainted=tainted)

    async def _resolve_doc_matter(self, scope: Scope, matter_name: str | None, *,
                                  fallback: str | None, text: str, tainted: bool,
                                  progress: TurnProgress) -> str | None:
        """为文档寻找或新建所属项目事项。"""
        title = matter_name.strip() if matter_name and matter_name.strip() else None
        if title is None:
            return fallback
        listed = await self._bus().query(scope, "agenda.list_matters", {"status": "active"})
        items: list[dict[str, Any]] = list(listed.get("items", []))
        found = _same_title(items, title) or pick_matter(items, hint=title, text=title)
        if found is not None:
            return found
        res = await self._actions.run(
            scope, "agenda.create_matter", {"title": title},
            labels=_labels(tainted=tainted), owner_text=text,
            idempotency_key=progress.idempotency_key("doc_matter", stable_id("", title)))
        mid = res.data.get("id") if res.ok else None
        if isinstance(mid, str) and mid:
            await self._filed(scope, progress.message_id, "matter", mid, mid)
            return mid
        return fallback

    async def _ensure_doc_file(self, scope: Scope, message: Message, fact: FactDraft, *,
                               doc_matter_id: str | None, label: Label,
                               progress: TurnProgress) -> str:
        """确保资料库里存在该项目文档文件；不存在则动态创建 Markdown 文件（支持相对文件夹）。"""
        cleaned = fact.subject.strip()
        clean_folder = fact.folder.strip().strip("/")
        filename = _doc_filename(cleaned)
        key = stable_id("", doc_matter_id or "", clean_folder.casefold(), filename.casefold())
        done = progress.get("doc_file", key)
        if done is not None:
            return done
        existing = await self._vault().list(scope, matter_id=doc_matter_id)
        for ref in existing:
            if ref.folder.casefold() == clean_folder.casefold() \
                    and ref.name.casefold() in (cleaned.casefold(), filename.casefold()):
                await progress.put("doc_file", ref.id, key)
                return ref.id
        body = _render_doc_markdown(
            cleaned, matter_name=fact.matter_name, folder=clean_folder,
            attributes=fact.attributes, predicate=fact.predicate, value=fact.value)
        ref = await self._vault().store(
            scope, filename, body.encode("utf-8"), "text/markdown",
            label=label, matter_id=doc_matter_id, folder=clean_folder)
        await progress.put("doc_file", ref.id, key)
        await self._filed(scope, message.id, "file", ref.id, doc_matter_id)
        return ref.id

    async def _ensure_doc_entity(self, scope: Scope, message: Message, name: str, *,
                                 doc_matter_id: str | None, file_id: str,
                                 tainted: bool) -> str | SubjectRef:
        """确保记忆里存在 ``document`` 实体并绑定 ``matter_ref`` 与 ``file_ref``。"""
        cleaned = name.strip()
        memory = self._memory()
        hits = [
            e for e in await memory.entities(scope, kind="document", q=cleaned,
                                             limit=_SUBJECT_LOOKUP)
            if e.name == cleaned or cleaned in e.aliases
        ]
        commands = {f.command for f in self._bus().forms("zh")}
        if len(hits) == 1:
            ent = hits[0]
            if (ent.matter_ref != doc_matter_id or ent.file_ref != file_id) \
                    and "memory.reclassify_entity" in commands:
                await self._actions.run(
                    scope, "memory.reclassify_entity", {
                        "entity_id": ent.id, "kind": "document",
                        "matter_ref": doc_matter_id, "file_ref": file_id,
                    }, labels=_labels(tainted=tainted), owner_text=message.text)
            return ent.id
        if "memory.create_entity" in commands:
            res = await self._actions.run(
                scope, "memory.create_entity", {
                    "kind": "document", "name": cleaned,
                    "matter_ref": doc_matter_id, "file_ref": file_id,
                }, labels=_labels(tainted=tainted), owner_text=message.text)
            eid = res.data.get("id") if res.ok else None
            if isinstance(eid, str) and eid:
                return eid
        return SubjectRef("document", cleaned)

    async def _file_attributes(self, scope: Scope, message: Message, subject: str | SubjectRef,
                               fact: FactDraft, *, tainted: bool,
                               progress: TurnProgress) -> None:
        """把文档等实体的结构化属性（如阶段=第一阶段）逐条落入记忆断言。"""
        if not fact.attributes:
            return
        memory = self._memory()
        for raw_key, raw_val in fact.attributes.items():
            pred, val = raw_key.strip(), raw_val.strip()
            if not pred or not val:
                continue
            attr_key = stable_id("attr", fact.subject, pred, val)
            if progress.get("fact", attr_key) is not None:
                continue
            if tainted:
                prov: Provenance = "pending"
                attr_label: Label = EXTERNAL_LABEL
            elif said_in(val, message.text) and fact_anchored(fact, message.text):
                prov, attr_label = "owner_said", OWNER_LABEL
            else:
                prov, attr_label = "inferred", UNVERIFIED_LABEL
            recorded = await memory.record(scope, AssertionDraft(
                subject=subject, predicate=pred, value=val, provenance=prov,
                source_kind="conversation", source_ref=message.id, label=attr_label))
            await progress.put("fact", recorded.id, attr_key)

    async def matter_title(self, scope: Scope, matter_id: str | None) -> str | None:
        """按事项 id 取当前标题（找不到交回 None）。"""
        if not matter_id:
            return None
        listed = await self._bus().query(scope, "agenda.list_matters", {"status": "active"})
        for item in listed.get("items", []):
            if item.get("id") == matter_id and item.get("title"):
                return str(item["title"])
        return None

    async def file_organizations(
        self,
        scope: Scope,
        message: Message,
        organizations: Sequence[str],
        *,
        matter_id: str | None,
        tainted: bool,
        progress: TurnProgress,
    ) -> tuple[list[str], list[str]]:
        """为领会出的组织自动建档（或复用），并在存在关联项目时建立项目归属记录。"""
        names = [n for n in dict.fromkeys(o.strip() for o in organizations)
                 if n and n.casefold() not in SELF_SUBJECTS]
        if not names:
            return [], []
        commands = {f.command for f in self._bus().forms("zh")}
        title = await self.matter_title(scope, matter_id) if matter_id else None
        recorded_names: list[str] = []
        owner_ids: list[str] = []
        for name in names:
            org_ref = await self._ensure_org_entity(
                scope, message, name, commands=commands, tainted=tainted, progress=progress)
            recorded_names.append(name)
            if matter_id and title:
                aid = await self._link_org_matter(
                    scope, message, org_ref=org_ref, org_name=name, matter_id=matter_id,
                    matter_title=title, commands=commands, tainted=tainted, progress=progress)
                if aid is not None:
                    owner_ids.append(aid)
        return recorded_names, owner_ids

    async def _ensure_org_entity(
        self,
        scope: Scope,
        message: Message,
        name: str,
        *,
        commands: set[str],
        tainted: bool,
        progress: TurnProgress,
    ) -> str | SubjectRef:
        """确保记忆里存在对应的 ``organization`` 实体，返回实体 id 或 ``SubjectRef``。"""
        key = stable_id("org", name.casefold())
        done = progress.get("org", key)
        if done is not None:
            return done
        memory = self._memory()
        hits = [
            e for e in await memory.entities(scope, kind="organization", q=name,
                                             limit=_SUBJECT_LOOKUP)
            if e.name == name or name in e.aliases
        ]
        if len(hits) == 1:
            await progress.put("org", hits[0].id, key)
            return hits[0].id
        if "memory.create_entity" in commands:
            res = await self._actions.run(
                scope, "memory.create_entity", {"kind": "organization", "name": name},
                labels=_labels(tainted=tainted), owner_text=message.text,
                idempotency_key=progress.idempotency_key("org", key))
            eid = res.data.get("id") if res.ok else None
            if isinstance(eid, str) and eid:
                await progress.put("org", eid, key)
                return eid
        return SubjectRef("organization", name)

    async def _link_org_matter(
        self,
        scope: Scope,
        message: Message,
        *,
        org_ref: str | SubjectRef,
        org_name: str,
        matter_id: str,
        matter_title: str,
        commands: set[str],
        tainted: bool,
        progress: TurnProgress,
    ) -> str | None:
        """把组织与当前项目关联起来（记「相关项目」断言；存在事项实体时同步建关系边）。"""
        key = stable_id("org_matter", org_name.casefold(), matter_id)
        if progress.get("org_link", key) is not None:
            return None
        memory = self._memory()
        if isinstance(org_ref, str):
            existing = await memory.find(scope, subject=org_ref, limit=_SUBJECT_LOOKUP)
            if any(a.state == "active" and a.predicate in ("相关项目", "note.相关项目")
                   and a.value == matter_title for a in existing):
                await progress.put("org_link", "existing", key)
                return None
        if tainted:
            prov: Provenance = "pending"
            label: Label = EXTERNAL_LABEL
        elif said_in(org_name, message.text):
            prov, label = "owner_said", OWNER_LABEL
        else:
            prov, label = "inferred", UNVERIFIED_LABEL
        recorded = await memory.record(scope, AssertionDraft(
            subject=org_ref, predicate="相关项目", value=matter_title, provenance=prov,
            source_kind="conversation", source_ref=message.id, label=label))
        await progress.put("org_link", recorded.id, key)
        await self._filed(scope, message.id, "assertion", recorded.id, matter_id)
        if isinstance(org_ref, str) and "memory.link" in commands and not tainted:
            matters = await memory.entities(scope, kind="matter", limit=_SUBJECT_LOOKUP)
            matched = [e for e in matters if e.matter_ref == matter_id]
            if matched:
                await self._actions.run(
                    scope, "memory.link", {
                        "subject_id": org_ref, "predicate": "rel.项目",
                        "object_id": matched[0].id,
                    }, labels=_labels(tainted=False), owner_text=message.text,
                    idempotency_key=progress.idempotency_key("org_rel", key))
        return recorded.id if prov == "owner_said" else None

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
