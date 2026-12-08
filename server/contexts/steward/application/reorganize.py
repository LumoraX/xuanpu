"""模型驱动的信息重新整理服务：预览方案（plan）与可撤回执行（apply）。

不靠硬编码正则拆名字，而是把当前有效实体、断言摘要、项目事项与资料库文件交给模型语义判断，
并忠实遵循主人输入的自定义整理提示词（``instruction``）。执行阶段全部经 ``CommandBus``
派发可撤回命令，绝不自动真删数据。
"""

from __future__ import annotations

import json
import logging
import re
from typing import TYPE_CHECKING, Any, Literal

from pydantic import ValidationError

from server.contexts.steward.domain.reorganize import ReorganizeAction, ReorganizePlan
from server.kernel.errors import InvalidRequestError, NotFoundError, PlatformError
from server.kernel.gate.ports import Origin
from server.kernel.models.ports import ModelRequest, UsagePurpose
from server.kernel.scope import OWNER_LABEL

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence

    from server.contexts.memory.api import Entity, MemoryApi
    from server.contexts.vault.api import VaultApi
    from server.kernel.commands import CommandBus
    from server.kernel.models.ports import ModelGateway
    from server.kernel.scope import Label, Scope

_log = logging.getLogger(__name__)

_FENCE = re.compile(r"^```(?:json)?\s*\n(.*?)\n```\s*$", re.DOTALL)
_MAX_ENTITIES = 200
_MAX_ASSERTIONS_PER_ENTITY = 15

_SYSTEM_PROMPT = """你是主人的记忆与项目信息整理助手。请根据给定的当前实体、其断言、进行中的项目与资料库文件，结合主人的整理要求，识别分类错误、应拆成项目文档的交付物、无效/碎片实体或重复实体，并输出结构化整理方案。

严格分类标准（严禁把非自然人留在 person 中）：
- person：自然人（如客户、同事、朋友、负责人）。
- organization：公司、机构、部门、团队、供应商、政府单位。
- matter：项目、专项工作、事件主题。
- document：项目交付物、需求规格书、技术方案、合同、会议纪要、报告等文档。

整理动作种类（kind）：
1. promote_to_document：
   - 当实体是某项目下的文档/交付物（如「壁仞项目第一阶段《03-需求规格…》」），将其转为 document 实体，填干净的 document_name（去掉项目/阶段前缀与书名号）、所属项目名 matter_title（尽量复用已有项目标题）、项目下相对文件夹 folder（如「第一阶段」「合同报价」，不需要子目录则留空 ""），以及结构化 attributes（如 {"阶段": "第一阶段"}）。
   - 当实体是某项目下的局部阶段、里程碑或模块进度碎片（如「壁仞项目一阶段」「壁仞项目第一阶段交付」），**不要**用 reclassify 把它改成平级的独立 matter（项目）！而应使用 promote_to_document，归入所属主项目对应文件夹下的概况文档（例如 matter_title="壁仞项目"、folder="第一阶段"、document_name="阶段概况"、attributes={"阶段": "第一阶段"}），把原记录沉淀进该文件夹文档中。
2. reclassify：实体种类有误（如公司标成了 person、真正独立的一级项目标成了 person），指定 new_kind，可选给规范化的 new_name 与 matter_title。
3. deactivate：实体是无意义碎片、已失效或纯噪声，建议停用（软失效，可恢复）。
4. merge：两个实体指代同一真实对象，保留 keep_id，把 merge_id 合并进去。

规则：
- 只引用输入里真实存在的 entity_id / keep_id / merge_id，绝不编造 id，也不改动 ent_self。
- 分类已经准确且无须调整的实体不要输出动作。
- 如果主人给出了自定义整理提示词，请优先按主人的要求执行语义整理。
- 只输出一个符合以下 JSON Schema 的纯 JSON 对象，不要附加解释文字：

"""


def _render_reorganized_markdown(doc_name: str, *, matter_title: str, folder: str,
                                 attributes: dict[str, str],
                                 notes: Sequence[tuple[str, str]]) -> str:
    """把整理升级出的项目文档渲染为初始 Markdown 正文。"""
    lines = [f"# {doc_name.strip()}", "", f"- 所属项目：{matter_title.strip()}"]
    if folder.strip():
        lines.append(f"- 所属文件夹：{folder.strip()}")
    for raw_k, raw_v in attributes.items():
        k, v = raw_k.strip(), raw_v.strip()
        if k and v:
            lines.append(f"- {k}：{v}")
    if notes:
        lines.extend(["", "## 已有记录", ""])
        for pred, val in notes:
            lines.append(f"- {pred}：{val}")
    lines.append("")
    return "\n".join(lines)


def _doc_filename(name: str) -> str:
    """文档名补齐 ``.md`` 后缀。"""
    cleaned = name.strip()
    return cleaned if cleaned.lower().endswith((".md", ".txt")) else f"{cleaned}.md"


class ReorganizeService:
    """模型驱动的实体与项目文档整理服务（实现 ``ReorganizeApi``）。"""

    def __init__(self, *, model: Callable[[], ModelGateway],
                 memory: Callable[[], MemoryApi], bus: Callable[[], CommandBus],
                 vault: Callable[[], VaultApi],
                 tier: Literal["fast", "balanced", "deep"] = "balanced") -> None:
        """注入模型网关、记忆、命令总线、资料库与模型档位。"""
        self._model = model
        self._memory = memory
        self._bus = bus
        self._vault = vault
        self._tier = tier

    async def plan(self, scope: Scope, *, instruction: str = "",
                   entity_id: str | None = None) -> ReorganizePlan:
        """调用模型分析当前活跃实体与项目，返回校验过的整理方案；给 ``entity_id`` 时聚焦该条目。"""
        entities, snapshot_text, labels = await self._build_snapshot(scope, focus_id=entity_id)
        if not entities:
            return ReorganizePlan(summary="当前没有可整理的有效实体。", actions=[])
        if entity_id is not None and not any(e.id == entity_id for e in entities):
            raise NotFoundError("要整理的实体不存在或已停用")
        schema = json.dumps(ReorganizePlan.model_json_schema(), ensure_ascii=False)
        user_lines = []
        if entity_id is not None:
            user_lines.append(
                f"本次重点整理的目标实体 id：{entity_id}。"
                "请仅输出与该目标实体相关的整理动作（不要改动其他无关实体）。\n"
            )
        if instruction.strip():
            user_lines.append(f"主人的自定义整理要求：\n{instruction.strip()}\n")
        else:
            user_lines.append("请全面检查以下实体的分类、项目文档归属与冗余情况，给出整理方案。\n")
        user_lines.append(snapshot_text)
        request = ModelRequest(
            tier=self._tier,
            messages=(
                {"role": "system", "content": _SYSTEM_PROMPT + schema},
                {"role": "user", "content": "\n".join(user_lines)},
            ),
            tools=(),
            input_labels=labels,
        )
        resp = await self._model().complete(scope, request, purpose=UsagePurpose.OWNER_TASK)
        raw = resp.text.strip()
        fenced = _FENCE.match(raw)
        try:
            parsed = ReorganizePlan.model_validate_json(fenced.group(1) if fenced else raw)
        except ValidationError as exc:
            _log.warning("信息整理模型输出不合 ReorganizePlan（%d 处错）", exc.error_count())
            raise InvalidRequestError("模型未能输出合法的整理方案，请调整提示词后重试") from exc
        valid_ids = {e.id for e in entities}
        kept = [
            a for a in parsed.actions
            if self._action_ids_valid(a, valid_ids)
            and (entity_id is None or self._touches_entity(a, entity_id))
        ]
        return ReorganizePlan(summary=parsed.summary, actions=kept)

    async def plan_view(self, scope: Scope, *, instruction: str = "",
                        entity_id: str | None = None) -> dict[str, Any]:
        """生成附带实体当前名称/种类的预览结果，便于前端与管家直接展示。"""
        entities = await self._active_entities(scope)
        by_id = {e.id: e for e in entities}
        plan = await self.plan(scope, instruction=instruction, entity_id=entity_id)
        enriched: list[dict[str, Any]] = []
        for action in plan.actions:
            item = action.model_dump(mode="json")
            if action.entity_id and action.entity_id in by_id:
                cur = by_id[action.entity_id]
                item["current_name"] = cur.name
                item["current_kind"] = cur.kind
            if action.keep_id and action.keep_id in by_id:
                item["keep_name"] = by_id[action.keep_id].name
            if action.merge_id and action.merge_id in by_id:
                item["merge_name"] = by_id[action.merge_id].name
            enriched.append(item)
        return {"summary": plan.summary, "actions": enriched}

    async def apply(self, scope: Scope,
                    actions: Sequence[ReorganizeAction]) -> dict[str, Any]:
        """逐条执行已确认的整理动作（全部经命令总线，支持撤回）。"""
        applied: list[dict[str, Any]] = []
        failed: list[dict[str, Any]] = []
        undo_ids: list[str] = []
        for idx, action in enumerate(actions):
            try:
                detail, handles = await self._execute_one(scope, action)
                applied.append({"index": idx, "kind": action.kind, **detail})
                undo_ids.extend(handles)
            except PlatformError as exc:
                _log.warning("整理动作 %s 失败（%s）", action.kind, exc.code)
                failed.append({"index": idx, "kind": action.kind, "reason": str(exc)})
        return {"applied": applied, "failed": failed, "undo_ids": undo_ids}

    async def _active_entities(self, scope: Scope) -> list[Entity]:
        """读取当前有效且非 secret 的非自身实体。"""
        all_ents = await self._memory().entities(scope, limit=_MAX_ENTITIES, include_inactive=False)
        return [
            e for e in all_ents
            if e.kind != "self" and e.id != "ent_self" and e.label.sensitivity != "secret"
        ]

    async def _build_snapshot(self, scope: Scope, *,
                              focus_id: str | None = None
                              ) -> tuple[list[Entity], str, tuple[Label, ...]]:
        """组装发给模型的当前实体、断言、项目与文件快照，并如实汇总标签。"""
        entities = await self._active_entities(scope)
        labels: list[Label] = [OWNER_LABEL]
        lines: list[str] = ["当前有效实体："]
        mem = self._memory()
        for e in entities:
            labels.append(e.label)
            if focus_id is not None and e.id != focus_id:
                lines.append(f"- {e.id} | kind={e.kind} | name={e.name}")
                continue
            assertions = await mem.find(scope, subject=e.id, limit=_MAX_ASSERTIONS_PER_ENTITY)
            visible = [a for a in assertions if a.label.sensitivity != "secret"]
            for a in visible:
                labels.append(a.label)
            facts_str = "；".join(f"{a.predicate}={a.value}" for a in visible) or "（无断言）"
            extra_refs = []
            if e.matter_ref:
                extra_refs.append(f"matter_ref={e.matter_ref}")
            if e.file_ref:
                extra_refs.append(f"file_ref={e.file_ref}")
            ref_part = f" [{', '.join(extra_refs)}]" if extra_refs else ""
            prefix = "★目标 " if focus_id == e.id else ""
            lines.append(
                f"- {prefix}{e.id} | kind={e.kind} | name={e.name}{ref_part} | 断言：{facts_str}"
            )
        matters_res = await self._bus().query(scope, "agenda.list_matters", {"status": "active"})
        matters = list(matters_res.get("items", []))
        lines.append("\n当前进行中的项目（matters）：")
        if matters:
            for m in matters:
                lines.append(f"- {m.get('id')} | {m.get('title')}")
        else:
            lines.append("- （暂无）")
        files_res = await self._bus().query(scope, "vault.files", {})
        files = list(files_res.get("files", []))
        lines.append("\n当前资料库文件：")
        if files:
            for f in files:
                folder_prefix = f"{f.get('folder')}/" if f.get("folder") else ""
                lines.append(
                    f"- {f.get('id')} | {folder_prefix}{f.get('name')} "
                    f"| matter_id={f.get('matter_id')}"
                )
        else:
            lines.append("- （暂无）")
        return entities, "\n".join(lines), tuple(dict.fromkeys(labels))

    @staticmethod
    def _action_ids_valid(action: ReorganizeAction, valid_ids: set[str]) -> bool:
        """校验动作引用的实体 id 均真实存在且非自身。"""
        if action.kind == "merge":
            return action.keep_id in valid_ids and action.merge_id in valid_ids
        return action.entity_id in valid_ids

    @staticmethod
    def _touches_entity(action: ReorganizeAction, entity_id: str) -> bool:
        """校验动作是否针对指定的目标实体。"""
        if action.kind == "merge":
            return entity_id in (action.keep_id, action.merge_id)
        return action.entity_id == entity_id

    async def _execute_one(self, scope: Scope,
                           action: ReorganizeAction) -> tuple[dict[str, Any], list[str]]:
        """执行单条动作并返回摘要与撤回句柄列表。"""
        if action.kind == "promote_to_document":
            return await self._promote_to_document(scope, action)
        if action.kind == "reclassify":
            return await self._reclassify(scope, action)
        if action.kind == "deactivate":
            assert action.entity_id is not None
            res = await self._dispatch_ok(
                scope, "memory.deactivate_entity", {"entity_id": action.entity_id})
            handles = [res.undo.undo_id] if res.undo else []
            return {"entity_id": action.entity_id, "state": "inactive"}, handles
        assert action.keep_id is not None and action.merge_id is not None
        if scope.actor.kind != "owner":
            raise InvalidRequestError("合并实体需要主人在页面上确认执行")
        res = await self._dispatch_ok(
            scope, "memory.merge_entities",
            {"keep_id": action.keep_id, "merge_id": action.merge_id})
        handles = [res.undo.undo_id] if res.undo else []
        return {"keep_id": action.keep_id, "merge_id": action.merge_id}, handles

    async def _promote_to_document(self, scope: Scope,
                                   action: ReorganizeAction) -> tuple[dict[str, Any], list[str]]:
        """把实体升级为项目文档：定位/新建项目 → 创建/复用资料库文件 → 改类绑定 → 落属性断言。"""
        assert action.entity_id and action.document_name and action.matter_title
        handles: list[str] = []
        matter_id, matter_undo = await self._ensure_matter(scope, action.matter_title)
        if matter_undo:
            handles.append(matter_undo)
        existing_assertions = await self._memory().find(scope, subject=action.entity_id, limit=30)
        notes = [(a.predicate, a.value) for a in existing_assertions
                 if a.label.sensitivity != "secret"]
        file_id, file_undo = await self._ensure_document_file(
            scope, action.document_name, matter_id=matter_id, matter_title=action.matter_title,
            folder=action.folder, attributes=action.attributes, notes=notes)
        if file_undo:
            handles.append(file_undo)
        reclass = await self._dispatch_ok(scope, "memory.reclassify_entity", {
            "entity_id": action.entity_id,
            "kind": "document",
            "name": action.document_name.strip(),
            "matter_ref": matter_id,
            "file_ref": file_id,
        })
        if reclass.undo:
            handles.append(reclass.undo.undo_id)
        prov = "owner_said" if scope.actor.kind == "owner" else "inferred"
        for raw_k, raw_v in action.attributes.items():
            k, v = raw_k.strip(), raw_v.strip()
            if not k or not v:
                continue
            rec = await self._dispatch_ok(scope, "memory.record", {
                "subject": action.entity_id,
                "predicate": k,
                "value": v,
                "provenance": prov,
                "source_kind": "form",
            })
            if rec.undo:
                handles.append(rec.undo.undo_id)
        return {
            "entity_id": action.entity_id,
            "matter_id": matter_id,
            "file_id": file_id,
            "folder": action.folder.strip().strip("/"),
            "document_name": action.document_name.strip(),
        }, handles

    async def _reclassify(self, scope: Scope,
                          action: ReorganizeAction) -> tuple[dict[str, Any], list[str]]:
        """重新分类实体（可选同步改名与绑定项目）。"""
        assert action.entity_id and action.new_kind
        handles: list[str] = []
        payload: dict[str, Any] = {"entity_id": action.entity_id, "kind": action.new_kind}
        if action.new_name and action.new_name.strip():
            payload["name"] = action.new_name.strip()
        if action.matter_title and action.new_kind in ("matter", "document"):
            matter_id, matter_undo = await self._ensure_matter(scope, action.matter_title)
            if matter_undo:
                handles.append(matter_undo)
            payload["matter_ref"] = matter_id
        res = await self._dispatch_ok(scope, "memory.reclassify_entity", payload)
        if res.undo:
            handles.append(res.undo.undo_id)
        return {"entity_id": action.entity_id, "kind": action.new_kind}, handles

    async def _ensure_matter(self, scope: Scope, title: str) -> tuple[str, str | None]:
        """按标题寻找或新建项目事项。"""
        cleaned = title.strip()
        listed = await self._bus().query(scope, "agenda.list_matters", {"status": "active"})
        for item in listed.get("items", []):
            if str(item.get("title") or "").strip() == cleaned:
                return str(item["id"]), None
        res = await self._dispatch_ok(scope, "agenda.create_matter", {"title": cleaned})
        return str(res.data["id"]), (res.undo.undo_id if res.undo else None)

    async def _ensure_document_file(self, scope: Scope, doc_name: str, *, matter_id: str,
                                    matter_title: str, folder: str,
                                    attributes: dict[str, str],
                                    notes: Sequence[tuple[str, str]]
                                    ) -> tuple[str, str | None]:
        """按名称与文件夹寻找项目下同名文件；不存在则调用 ``vault.create_document`` 动态建档。"""
        cleaned = doc_name.strip()
        clean_folder = folder.strip().strip("/")
        filename = _doc_filename(cleaned)
        listed = await self._bus().query(scope, "vault.files", {"matter_id": matter_id})
        for f in listed.get("files", []):
            fname = str(f.get("name") or "")
            ffolder = str(f.get("folder") or "")
            if ffolder.casefold() == clean_folder.casefold() \
                    and fname.casefold() in (cleaned.casefold(), filename.casefold()):
                return str(f["id"]), None
        content = _render_reorganized_markdown(
            cleaned, matter_title=matter_title, folder=clean_folder,
            attributes=attributes, notes=notes)
        res = await self._dispatch_ok(scope, "vault.create_document", {
            "name": cleaned, "content": content, "matter_id": matter_id, "folder": clean_folder,
        })
        return str(res.data["file_id"]), (res.undo.undo_id if res.undo else None)

    async def _dispatch_ok(self, scope: Scope, command: str, payload: dict[str, Any]) -> Any:
        """派发命令并确保成功，否则抛 ``InvalidRequestError``。"""
        origin = None if scope.actor.kind == "owner" else Origin.BUTLER_DRAFTED
        res = await self._bus().dispatch(
            scope, command, payload, origin=origin, labels=(OWNER_LABEL,))
        if not res.ok:
            raise InvalidRequestError(res.reason or f"{command} 执行被拒绝")
        return res


__all__ = ["ReorganizeService"]
