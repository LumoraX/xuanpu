"""进化流水线核心服务 ``EvolutionService``（实现 ``EvolutionApi``，E1 设计稿第 2、5 节）。

严格遵守红线与契约：
- 全部状态按 ``Scope`` 隔离存于 ``evolution.*`` 五个文档集合，绝不跨主人直读存储；
- L1 → L2 → L3 三道门任一不通过，``propose_to_owner`` 抛 ``ConflictError(GATE_NOT_PASSED)``；
- ``approve_proposal``、``reject_proposal``、``rollback_capability``、``confirm_share`` 在服务层
  强制核验 ``require_owner_actor``（与 ``seal.owner_actor(allow_org_admin=True)`` 同判据）；
- 提议阶段绝不安装插件；主人亲手批准后才调 ``OwnerPluginHost.install`` 并记入不可变版本链；
- 分享对话只经 ``ConversationApi``、``OwnerProfiles`` 与 ``MemoryApi`` 读取本主人数据，确定性脱敏后
  生成 30 分钟预览；确认分享后落库脱敏轨迹且绝不保留未脱敏原文。
"""

from __future__ import annotations

import io
import zipfile
from dataclasses import replace
from datetime import timedelta
from typing import TYPE_CHECKING, Literal

from ulid import ULID

from server.contexts.evolution import events as _events  # noqa: F401 —— 导入即登记事件类型
from server.contexts.evolution.api import (
    MAX_WHY_REPEATED,
    CapabilityKind,
    CapabilityProposal,
    DraftId,
    EvolutionGateReport,
    ProposalId,
    RedactedTurn,
    SharedTrajectoryPreview,
    require_gate_passed,
    require_owner_actor,
)
from server.contexts.evolution.v3.adapters.documents import (
    EvolutionDocuments,
    SharedTrajectoryRecord,
    StoredDraft,
    scope_label,
)
from server.contexts.evolution.v3.application.gate_runner import (
    DefaultL3EvalRunner,
    DraftGateRunner,
    L3EvalRunner,
)
from server.contexts.evolution.v3.domain.ledger import (
    ReleaseLedgerEntry,
    active_ledger_entry,
    ensure_pending_proposal,
    plan_rollback,
)
from server.contexts.evolution.v3.domain.redactor import EntityTag, TrajectoryRedactor
from server.kernel.config_sections.v3_evolution import EvolutionSection
from server.kernel.errors import ConflictError, InvalidRequestError, NotFoundError
from spec.plugin import PluginPermissions

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping, Sequence
    from datetime import datetime

    from server.contexts.memory.api import MemoryApi
    from server.contexts.steward.api import ConversationApi
    from server.kernel.owner.ports import OwnerProfiles
    from server.kernel.plugins.ports import InstalledPlugin, OwnerPluginHost, SandboxTestRunner
    from server.kernel.scope import Scope
    from server.kernel.storage.ports import Storage

_ZIP_FIXED_TIME = (2020, 1, 1, 0, 0, 0)
_HISTORY_PAGE_SIZE = 200
_ENTITY_LIMIT = 500


def build_draft_archive(files: Mapping[str, str]) -> bytes:
    """将草稿文件映射打包为确定性 zip 归档字节，供 ``OwnerPluginHost.install`` 消费。"""
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        for name in sorted(files):
            info = zipfile.ZipInfo(name, date_time=_ZIP_FIXED_TIME)
            info.compress_type = zipfile.ZIP_DEFLATED
            archive.writestr(info, files[name].encode("utf-8"))
    return buffer.getvalue()


class EvolutionService:
    """``EvolutionApi`` 的按主人隔离真实现。"""

    def __init__(
        self,
        *,
        storage: Callable[[], Storage],
        plugin_host: Callable[[], OwnerPluginHost],
        sandbox_runner: Callable[[], SandboxTestRunner],
        memory: Callable[[], MemoryApi],
        profiles: Callable[[], OwnerProfiles],
        conversation: Callable[[], ConversationApi],
        clock: Callable[[], datetime],
        section: EvolutionSection | None = None,
        l3_runner: L3EvalRunner | None = None,
        sandbox_timeout_seconds: int = 30,
    ) -> None:
        """注入所需端口与配置段（延迟取端口以兼容组合根顺序）。"""
        self._storage = storage
        self._plugin_host = plugin_host
        self._sandbox_runner = sandbox_runner
        self._memory = memory
        self._profiles = profiles
        self._conversation = conversation
        self._clock = clock
        self._section = section or EvolutionSection()
        self._l3_runner: L3EvalRunner = l3_runner or DefaultL3EvalRunner()
        self._sandbox_timeout = sandbox_timeout_seconds

    def _docs(self) -> EvolutionDocuments:
        """当前存储上的文档访问器。"""
        return EvolutionDocuments(self._storage())

    def _gate_runner(self) -> DraftGateRunner:
        """构造使用当前沙盒测试端口的三级门禁编排器。"""
        return DraftGateRunner(
            sandbox_runner=self._sandbox_runner(),
            l3_runner=self._l3_runner,
            section=self._section,
            sandbox_timeout_seconds=self._sandbox_timeout,
        )

    async def build_and_check_draft(
        self,
        scope: Scope,
        *,
        plugin_id: str,
        kind: CapabilityKind,
        files: Mapping[str, str],
    ) -> tuple[DraftId, EvolutionGateReport]:
        """构建草稿并过 L1–L3 三道真门禁，同事务落库草稿并投出 ``evolution.DraftChecked``。"""
        manifest, report = await self._gate_runner().run(
            scope, plugin_id=plugin_id, kind=kind, files=files,
        )
        draft_id = DraftId(f"drf_evo_{ULID()}")
        version = manifest.version if manifest is not None else "0.0.0"
        isolation = manifest.isolation if manifest is not None else ("data" if kind == "skill" else "process")
        permissions = manifest.permissions if manifest is not None else PluginPermissions()
        stored = StoredDraft(
            draft_id=draft_id,
            plugin_id=plugin_id,
            version=version,
            kind=kind,
            isolation=isolation,
            permissions=permissions,
            files=dict(files),
            report=report,
            created_at=self._clock(),
        )
        docs = self._docs()
        async with self._storage().unit_of_work(scope) as uow:
            await docs.save_draft(uow, scope, stored)
            uow.events.append(
                "evolution.DraftChecked",
                {
                    "draft_id": str(draft_id),
                    "plugin_id": plugin_id,
                    "version": version,
                    "all_passed": report.all_passed,
                },
                label=scope_label(scope),
            )
        return draft_id, report

    async def propose_to_owner(
        self,
        scope: Scope,
        *,
        draft_id: DraftId,
        title: str,
        why_repeated: str,
    ) -> CapabilityProposal:
        """仅对门禁全过的草稿建 ``pending_owner`` 提议（不安装插件），并投出 ``CapabilityProposed``。"""
        docs = self._docs()
        draft = await docs.get_draft(scope, draft_id)
        if draft is None:
            raise NotFoundError(f"没有草稿 {draft_id}")
        require_gate_passed(draft.report)
        if not title.strip() or len(title) > 120 or len(why_repeated) > MAX_WHY_REPEATED:
            raise InvalidRequestError("标题不能为空且 ≤ 120 字，说明原因 ≤ 200 字")

        ledger_docs = await docs.list_ledger_docs(scope, plugin_id=draft.plugin_id)
        current = active_ledger_entry([entry for entry, _ in ledger_docs])
        proposal = CapabilityProposal(
            proposal_id=ProposalId(f"prp_{ULID()}"),
            draft_id=draft_id,
            plugin_id=draft.plugin_id,
            version=draft.version,
            kind=draft.kind,
            title=title,
            why_repeated=why_repeated,
            permissions=draft.permissions,
            gate_report=draft.report,
            state="pending_owner",
            previous_version=current.version if current is not None else None,
            created_at=self._clock(),
        )
        async with self._storage().unit_of_work(scope) as uow:
            await docs.save_proposal(uow, scope, proposal, expected_version=None)
            uow.events.append(
                "evolution.CapabilityProposed",
                {
                    "proposal_id": str(proposal.proposal_id),
                    "plugin_id": proposal.plugin_id,
                    "version": proposal.version,
                    "kind": proposal.kind,
                    "title": proposal.title,
                },
                label=scope_label(scope),
            )
        return proposal

    async def list_proposals(self, scope: Scope) -> list[CapabilityProposal]:
        """按提出先后列出本主人的全部提议。"""
        return await self._docs().list_proposals(scope)

    async def list_releases(
        self, scope: Scope, *, plugin_id: str | None = None,
    ) -> list[ReleaseLedgerEntry]:
        """列出本主人的能力版本链记录。"""
        return [entry for entry, _ in await self._docs().list_ledger_docs(scope, plugin_id=plugin_id)]

    async def list_shared_trajectories(
        self, scope: Scope, *, limit: int = 50,
    ) -> list[SharedTrajectoryRecord]:
        """列出本主人已确认分享的脱敏轨迹。"""
        return await self._docs().list_shared_trajectories(scope, limit=limit)

    async def approve_proposal(self, scope: Scope, proposal_id: ProposalId) -> CapabilityProposal:
        """主人本人批准提议：经 ``OwnerPluginHost.install`` 生效并写入 ``evolution.release_ledger``。"""
        require_owner_actor(scope, "批准新本事")
        docs = self._docs()
        loaded = await docs.get_proposal_doc(scope, proposal_id)
        proposal = ensure_pending_proposal(loaded[0] if loaded else None, proposal_id)
        assert loaded is not None
        proposal_version = loaded[1]

        draft = await docs.get_draft(scope, proposal.draft_id)
        if draft is None:
            raise NotFoundError(f"提议引用的草稿 {proposal.draft_id} 不存在")

        # 先在插件宿主中安装生效（自造包经主人亲批以 risk_accepted=True 放行安装）
        archive = build_draft_archive(draft.files)
        await self._plugin_host().install(scope, archive, signature=None, risk_accepted=True)

        now = self._clock()
        ledger_docs = await docs.list_ledger_docs(scope, plugin_id=proposal.plugin_id)
        prev_pair = next(((e, v) for e, v in reversed(ledger_docs) if e.state == "active"), None)
        approved = replace(proposal, state="approved")
        new_entry = ReleaseLedgerEntry(
            release_id=f"rel_evo_{ULID()}",
            plugin_id=proposal.plugin_id,
            version=proposal.version,
            kind=proposal.kind,
            isolation=draft.isolation,
            proposal_id=proposal_id,
            previous_version=prev_pair[0].version if prev_pair else None,
            previous_release_id=prev_pair[0].release_id if prev_pair else None,
            state="active",
            permissions=proposal.permissions,
            installed_at=now,
        )
        async with self._storage().unit_of_work(scope) as uow:
            await docs.save_proposal(uow, scope, approved, expected_version=proposal_version)
            if prev_pair is not None:
                prev_entry, prev_ver = prev_pair
                retired = replace(prev_entry, state="retired", retired_at=now)
                await docs.save_ledger_entry(uow, scope, retired, expected_version=prev_ver)
            await docs.save_ledger_entry(uow, scope, new_entry, expected_version=None)
            uow.events.append(
                "evolution.CapabilityApproved",
                {
                    "proposal_id": str(proposal_id),
                    "plugin_id": proposal.plugin_id,
                    "version": proposal.version,
                },
                label=scope_label(scope),
            )
        return approved

    async def reject_proposal(self, scope: Scope, proposal_id: ProposalId) -> CapabilityProposal:
        """主人本人拒绝提议。"""
        require_owner_actor(scope, "拒绝提议")
        docs = self._docs()
        loaded = await docs.get_proposal_doc(scope, proposal_id)
        proposal = ensure_pending_proposal(loaded[0] if loaded else None, proposal_id)
        assert loaded is not None
        rejected = replace(proposal, state="rejected")
        async with self._storage().unit_of_work(scope) as uow:
            await docs.save_proposal(uow, scope, rejected, expected_version=loaded[1])
            uow.events.append(
                "evolution.CapabilityRejected",
                {
                    "proposal_id": str(proposal_id),
                    "plugin_id": proposal.plugin_id,
                    "version": proposal.version,
                },
                label=scope_label(scope),
            )
        return rejected

    async def rollback_capability(self, scope: Scope, plugin_id: str) -> InstalledPlugin:
        """主人本人一键退回上一版：切换宿主、将原活跃版本记为 ``retired``、原提议记为 ``rolled_back``。"""
        require_owner_actor(scope, "回退本事")
        docs = self._docs()
        ledger_docs = await docs.list_ledger_docs(scope, plugin_id=plugin_id)
        version_map = {entry.release_id: ver for entry, ver in ledger_docs}
        current, target = plan_rollback(plugin_id, [entry for entry, _ in ledger_docs])

        rolled_host = await self._plugin_host().rollback_plugin(scope, plugin_id)
        cur_prop_doc = await docs.get_proposal_doc(scope, current.proposal_id)
        now = self._clock()
        async with self._storage().unit_of_work(scope) as uow:
            await docs.save_ledger_entry(
                uow,
                scope,
                replace(current, state="retired", retired_at=now),
                expected_version=version_map[current.release_id],
            )
            await docs.save_ledger_entry(
                uow,
                scope,
                replace(
                    target,
                    state="active",
                    previous_version=None,
                    previous_release_id=None,
                    retired_at=None,
                ),
                expected_version=version_map[target.release_id],
            )
            if cur_prop_doc is not None:
                cur_prop, cur_prop_ver = cur_prop_doc
                await docs.save_proposal(
                    uow,
                    scope,
                    replace(cur_prop, state="rolled_back"),
                    expected_version=cur_prop_ver,
                )
            uow.events.append(
                "evolution.CapabilityRolledBack",
                {
                    "proposal_id": str(current.proposal_id),
                    "plugin_id": plugin_id,
                    "version": target.version,
                    "from_version": current.version,
                },
                label=scope_label(scope),
            )
        return replace(rolled_host, source="owner_forged")

    async def _fetch_messages(
        self, scope: Scope, message_ids: Sequence[str],
    ) -> dict[str, tuple[Literal["owner", "butler"], str]]:
        """经 ``ConversationApi.history`` 翻页取回本主人指定消息的角色与正文。"""
        wanted = set(message_ids)
        found: dict[str, tuple[Literal["owner", "butler"], str]] = {}
        cursor: str | None = None
        conv = self._conversation()
        while len(found) < len(wanted):
            page = await conv.history(scope, before=cursor, limit=_HISTORY_PAGE_SIZE)
            for msg in page.items:
                if msg.id in wanted:
                    found[msg.id] = (msg.role, msg.text)
            if page.next_before is None or page.next_before == cursor:
                break
            cursor = page.next_before
        return found

    async def _build_redactor(self, scope: Scope) -> TrajectoryRedactor:
        """从本主人资料与记忆实体构造确定性脱敏器。"""
        owner_names: list[str] = []
        owner_emails: list[str] = []
        try:
            profile = await self._profiles().profile(scope)
        except NotFoundError:
            profile = None
        if profile is not None:
            if profile.display_name:
                owner_names.append(profile.display_name)
            if profile.email:
                owner_emails.append(profile.email)

        mem = self._memory()
        entity_groups: list[tuple[EntityTag, tuple[str, ...]]] = []
        pairs: tuple[tuple[str, EntityTag], ...] = (("person", "PERSON"), ("organization", "ORG"))
        for kind, tag in pairs:
            entities = await mem.entities(scope, kind=kind, limit=_ENTITY_LIMIT)
            for entity in entities:
                names = tuple(n for n in (entity.name, *entity.aliases) if n)
                if names:
                    entity_groups.append((tag, names))
        return TrajectoryRedactor(
            owner_names=owner_names,
            owner_emails=owner_emails,
            entity_groups=entity_groups,
        )

    async def preview_share(
        self,
        scope: Scope,
        *,
        message_ids: Sequence[str],
    ) -> SharedTrajectoryPreview:
        """对本主人选定的消息区间执行确定性脱敏并生成 30 分钟有效的预览（不存原文）。"""
        if not message_ids:
            raise InvalidRequestError("至少选一条消息")
        found = await self._fetch_messages(scope, message_ids)
        missing = [mid for mid in message_ids if mid not in found]
        if missing:
            raise NotFoundError(f"没有这些消息：{', '.join(missing)}")

        redactor = await self._build_redactor(scope)
        turns: list[RedactedTurn] = []
        for mid in message_ids:
            role, text = found[mid]
            clean, count = redactor.redact(text)
            turns.append(RedactedTurn(role=role, redacted_text=clean, replacements_count=count))

        now = self._clock()
        preview = SharedTrajectoryPreview(
            preview_id=f"shr_{ULID()}",
            message_ids=tuple(message_ids),
            turns=tuple(turns),
            redacted_entities=sum(t.replacements_count for t in turns),
            expires_at=now + timedelta(minutes=self._section.share_preview_ttl_minutes),
        )
        docs = self._docs()
        async with self._storage().unit_of_work(scope) as uow:
            await docs.save_share_preview(uow, scope, preview)
        return preview

    async def confirm_share(self, scope: Scope, *, preview_id: str) -> str:
        """主人本人确认分享：校验预览存在且未过期、消费作废并落库脱敏轨迹（不存原文）。"""
        require_owner_actor(scope, "分享对话")
        docs = self._docs()
        loaded = await docs.get_share_preview_doc(scope, preview_id)
        if loaded is None:
            raise NotFoundError(f"没有预览 {preview_id}")
        preview, version = loaded

        now = self._clock()
        if now >= preview.expires_at:
            async with self._storage().unit_of_work(scope) as uow:
                await docs.delete_share_preview(uow, scope, preview_id, expected_version=version)
            raise ConflictError("预览已经过期，请重新预览")

        trajectory_id = f"trj_{ULID()}"
        record = SharedTrajectoryRecord(
            trajectory_id=trajectory_id,
            preview_id=preview_id,
            message_ids=preview.message_ids,
            turns=preview.turns,
            redacted_entities=preview.redacted_entities,
            shared_at=now,
        )
        async with self._storage().unit_of_work(scope) as uow:
            await docs.delete_share_preview(uow, scope, preview_id, expected_version=version)
            await docs.save_shared_trajectory(uow, scope, record)
            uow.events.append(
                "evolution.TrajectoryShared",
                {
                    "preview_id": preview_id,
                    "trajectory_id": trajectory_id,
                    "turns": len(preview.turns),
                    "redacted_entities": preview.redacted_entities,
                },
                label=scope_label(scope),
            )
        return trajectory_id
