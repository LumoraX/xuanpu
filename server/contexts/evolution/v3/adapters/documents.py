"""进化流水线的通用文档存储适配器（按 ``Scope`` 隔离，零新 SQL 迁移；W4-0 契约稿第 10.3 节）。

独占五个文档集合：
- ``evolution.draft``：造匠草稿文件与三道门禁报告；
- ``evolution.proposal``：向主人发出的能力提议；
- ``evolution.release_ledger``：每项自造本事的版本链（``active`` / ``retired`` / ``revoked``）；
- ``evolution.share_preview``：30 分钟有效的脱敏分享预览（只存脱敏后文本，绝不存原文）；
- ``evolution.shared_trajectory``：主人亲手确认分享后的脱敏轨迹（绝不存原文）。

所有写入都在调用方 ``Storage.unit_of_work(scope)`` 内完成，与领域事件同事务提交。
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import TYPE_CHECKING, Any, cast

from server.contexts.evolution.api import (
    CapabilityKind,
    CapabilityProposal,
    DraftId,
    EvolutionGateReport,
    ProposalId,
    ProposalState,
    RedactedTurn,
    SharedTrajectoryPreview,
)
from server.contexts.evolution.v3.domain.ledger import LedgerState, ReleaseLedgerEntry
from server.kernel.plugins.ports import SandboxTestResult
from server.kernel.scope import Label
from spec.plugin import IsolationLevel, PluginPermissions

if TYPE_CHECKING:
    from collections.abc import Mapping

    from server.kernel.scope import Scope
    from server.kernel.storage.ports import Document, Storage, UnitOfWork

DRAFTS = "evolution.draft"
PROPOSALS = "evolution.proposal"
RELEASE_LEDGER = "evolution.release_ledger"
SHARE_PREVIEWS = "evolution.share_preview"
SHARED_TRAJECTORIES = "evolution.shared_trajectory"

_PAGE_LIMIT = 500


@dataclass(frozen=True)
class StoredDraft:
    """持久化后的造匠草稿记录。"""

    draft_id: DraftId
    plugin_id: str
    version: str
    kind: CapabilityKind
    isolation: IsolationLevel
    permissions: PluginPermissions
    files: dict[str, str]
    report: EvolutionGateReport
    created_at: datetime


@dataclass(frozen=True)
class SharedTrajectoryRecord:
    """已确认分享的脱敏对话轨迹记录（不含未脱敏原文）。"""

    trajectory_id: str
    preview_id: str
    message_ids: tuple[str, ...]
    turns: tuple[RedactedTurn, ...]
    redacted_entities: int
    shared_at: datetime


def scope_label(scope: Scope) -> Label:
    """按当前作用域隔间构造主人可信度标签（支持个人私人隔间、成员隔间与组织主人）。"""
    return Label(scope.compartment, "owner")


def _perms_to_dict(perms: PluginPermissions) -> dict[str, Any]:
    """序列化插件权限。"""
    return {
        "network": list(perms.network),
        "memory_write": list(perms.memory_write),
        "effects": list(perms.effects),
    }


def _perms_from_dict(raw: Mapping[str, Any]) -> PluginPermissions:
    """反序列化插件权限。"""
    return PluginPermissions.model_validate({
        "network": tuple(raw.get("network", ())),
        "memory.write": tuple(raw.get("memory_write", ())),
        "effects": tuple(raw.get("effects", ())),
    })


def _report_to_dict(report: EvolutionGateReport) -> dict[str, Any]:
    """序列化三道门禁报告。"""
    l2 = report.l2_sandbox_tests
    return {
        "l1_manifest_ok": report.l1_manifest_ok,
        "l2_sandbox_tests": {
            "passed": l2.passed,
            "total": l2.total,
            "failed": l2.failed,
            "duration_ms": l2.duration_ms,
            "summary": l2.summary,
        },
        "l3_eval_closure": report.l3_eval_closure,
        "l3_over_proactive": report.l3_over_proactive,
        "l3_incidents": report.l3_incidents,
        "all_passed": report.all_passed,
        "reasons": list(report.reasons),
    }


def _report_from_dict(raw: Mapping[str, Any]) -> EvolutionGateReport:
    """反序列化三道门禁报告。"""
    l2 = raw["l2_sandbox_tests"]
    return EvolutionGateReport(
        l1_manifest_ok=bool(raw["l1_manifest_ok"]),
        l2_sandbox_tests=SandboxTestResult(
            passed=bool(l2["passed"]),
            total=int(l2["total"]),
            failed=int(l2["failed"]),
            duration_ms=int(l2["duration_ms"]),
            summary=str(l2["summary"]),
        ),
        l3_eval_closure=float(raw["l3_eval_closure"]),
        l3_over_proactive=float(raw["l3_over_proactive"]),
        l3_incidents=int(raw["l3_incidents"]),
        all_passed=bool(raw["all_passed"]),
        reasons=tuple(str(r) for r in raw["reasons"]),
    )


def _draft_from_doc(doc: Document) -> StoredDraft:
    """文档转 ``StoredDraft``。"""
    b = doc.body
    return StoredDraft(
        draft_id=DraftId(str(b["draft_id"])),
        plugin_id=str(b["plugin_id"]),
        version=str(b["version"]),
        kind=cast("CapabilityKind", b["kind"]),
        isolation=cast("IsolationLevel", b["isolation"]),
        permissions=_perms_from_dict(b["permissions"]),
        files={str(k): str(v) for k, v in b["files"].items()},
        report=_report_from_dict(b["report"]),
        created_at=datetime.fromisoformat(str(b["created_at"])),
    )


def _proposal_to_body(proposal: CapabilityProposal) -> dict[str, Any]:
    """``CapabilityProposal`` 转文档正文。"""
    return {
        "proposal_id": str(proposal.proposal_id),
        "draft_id": str(proposal.draft_id),
        "plugin_id": proposal.plugin_id,
        "version": proposal.version,
        "kind": proposal.kind,
        "title": proposal.title,
        "why_repeated": proposal.why_repeated,
        "permissions": _perms_to_dict(proposal.permissions),
        "gate_report": _report_to_dict(proposal.gate_report),
        "state": proposal.state,
        "previous_version": proposal.previous_version,
        "created_at": proposal.created_at.isoformat(),
    }


def _proposal_from_doc(doc: Document) -> CapabilityProposal:
    """文档转 ``CapabilityProposal``。"""
    b = doc.body
    return CapabilityProposal(
        proposal_id=ProposalId(str(b["proposal_id"])),
        draft_id=DraftId(str(b["draft_id"])),
        plugin_id=str(b["plugin_id"]),
        version=str(b["version"]),
        kind=cast("CapabilityKind", b["kind"]),
        title=str(b["title"]),
        why_repeated=str(b["why_repeated"]),
        permissions=_perms_from_dict(b["permissions"]),
        gate_report=_report_from_dict(b["gate_report"]),
        state=cast("ProposalState", b["state"]),
        previous_version=b["previous_version"],
        created_at=datetime.fromisoformat(str(b["created_at"])),
    )


def _ledger_to_body(entry: ReleaseLedgerEntry) -> dict[str, Any]:
    """``ReleaseLedgerEntry`` 转文档正文。"""
    return {
        "release_id": entry.release_id,
        "plugin_id": entry.plugin_id,
        "version": entry.version,
        "kind": entry.kind,
        "isolation": entry.isolation,
        "proposal_id": str(entry.proposal_id),
        "previous_version": entry.previous_version,
        "previous_release_id": entry.previous_release_id,
        "state": entry.state,
        "permissions": _perms_to_dict(entry.permissions),
        "installed_at": entry.installed_at.isoformat(),
        "retired_at": entry.retired_at.isoformat() if entry.retired_at else None,
    }


def _ledger_from_doc(doc: Document) -> ReleaseLedgerEntry:
    """文档转 ``ReleaseLedgerEntry``。"""
    b = doc.body
    retired = b.get("retired_at")
    return ReleaseLedgerEntry(
        release_id=str(b["release_id"]),
        plugin_id=str(b["plugin_id"]),
        version=str(b["version"]),
        kind=cast("CapabilityKind", b["kind"]),
        isolation=cast("IsolationLevel", b["isolation"]),
        proposal_id=ProposalId(str(b["proposal_id"])),
        previous_version=b["previous_version"],
        previous_release_id=b["previous_release_id"],
        state=cast("LedgerState", b["state"]),
        permissions=_perms_from_dict(b["permissions"]),
        installed_at=datetime.fromisoformat(str(b["installed_at"])),
        retired_at=datetime.fromisoformat(str(retired)) if retired else None,
    )


def _turns_to_list(turns: tuple[RedactedTurn, ...]) -> list[dict[str, Any]]:
    """序列化脱敏轮次列表。"""
    return [
        {"role": t.role, "redacted_text": t.redacted_text, "replacements_count": t.replacements_count}
        for t in turns
    ]


def _turns_from_list(raw: list[Mapping[str, Any]]) -> tuple[RedactedTurn, ...]:
    """反序列化脱敏轮次列表。"""
    return tuple(
        RedactedTurn(
            role=cast("Any", item["role"]),
            redacted_text=str(item["redacted_text"]),
            replacements_count=int(item["replacements_count"]),
        )
        for item in raw
    )


class EvolutionDocuments:
    """进化流水线五集合的文档存取封装。"""

    def __init__(self, storage: Storage) -> None:
        """绑定通用存储底座。"""
        self._storage = storage

    async def _all_docs(
        self, scope: Scope, collection: str, *, where: Mapping[str, Any] | None = None,
        order_by: str | None = None,
    ) -> list[Document]:
        """翻页读取集合下匹配的全部文档。"""
        out: list[Document] = []
        cursor: str | None = None
        while True:
            page = await self._storage.documents.query(
                scope, collection, where=where, order_by=order_by,
                limit=_PAGE_LIMIT, after=cursor,
            )
            out.extend(page.items)
            if page.next_after is None:
                return out
            cursor = page.next_after

    async def save_draft(self, uow: UnitOfWork, scope: Scope, draft: StoredDraft) -> None:
        """在事务内写入草稿文档。"""
        body: dict[str, Any] = {
            "draft_id": str(draft.draft_id),
            "plugin_id": draft.plugin_id,
            "version": draft.version,
            "kind": draft.kind,
            "isolation": draft.isolation,
            "permissions": _perms_to_dict(draft.permissions),
            "files": dict(draft.files),
            "report": _report_to_dict(draft.report),
            "created_at": draft.created_at.isoformat(),
        }
        await uow.documents.put(
            scope, DRAFTS, str(draft.draft_id), body,
            label=scope_label(scope), expected_version=None,
        )

    async def get_draft(self, scope: Scope, draft_id: DraftId) -> StoredDraft | None:
        """读取草稿文档。"""
        doc = await self._storage.documents.get(scope, DRAFTS, str(draft_id))
        return None if doc is None else _draft_from_doc(doc)

    async def save_proposal(
        self, uow: UnitOfWork, scope: Scope, proposal: CapabilityProposal, *,
        expected_version: int | None,
    ) -> None:
        """在事务内新建或更新提议文档。"""
        await uow.documents.put(
            scope, PROPOSALS, str(proposal.proposal_id), _proposal_to_body(proposal),
            label=scope_label(scope), expected_version=expected_version,
        )

    async def get_proposal_doc(self, scope: Scope, proposal_id: ProposalId) -> tuple[CapabilityProposal, int] | None:
        """读取提议及其文档版本。"""
        doc = await self._storage.documents.get(scope, PROPOSALS, str(proposal_id))
        if doc is None:
            return None
        return _proposal_from_doc(doc), doc.version

    async def list_proposals(self, scope: Scope) -> list[CapabilityProposal]:
        """按提出先后列出本主人的全部提议。"""
        docs = await self._all_docs(scope, PROPOSALS, order_by="proposal_id")
        return [_proposal_from_doc(doc) for doc in docs]

    async def save_ledger_entry(
        self, uow: UnitOfWork, scope: Scope, entry: ReleaseLedgerEntry, *,
        expected_version: int | None,
    ) -> None:
        """在事务内写入或更新版本链记录。"""
        await uow.documents.put(
            scope, RELEASE_LEDGER, entry.release_id, _ledger_to_body(entry),
            label=scope_label(scope), expected_version=expected_version,
        )

    async def list_ledger_docs(
        self, scope: Scope, *, plugin_id: str | None = None,
    ) -> list[tuple[ReleaseLedgerEntry, int]]:
        """按发布先后列出版本链记录及各自文档版本。"""
        where = {"plugin_id": plugin_id} if plugin_id is not None else None
        docs = await self._all_docs(scope, RELEASE_LEDGER, where=where, order_by="release_id")
        return [(_ledger_from_doc(doc), doc.version) for doc in docs]

    async def save_share_preview(
        self, uow: UnitOfWork, scope: Scope, preview: SharedTrajectoryPreview,
    ) -> None:
        """在事务内保存脱敏分享预览（只存脱敏结果，不存原文）。"""
        body: dict[str, Any] = {
            "preview_id": preview.preview_id,
            "message_ids": list(preview.message_ids),
            "turns": _turns_to_list(preview.turns),
            "redacted_entities": preview.redacted_entities,
            "expires_at": preview.expires_at.isoformat(),
        }
        await uow.documents.put(
            scope, SHARE_PREVIEWS, preview.preview_id, body,
            label=scope_label(scope), expected_version=None,
        )

    async def get_share_preview_doc(
        self, scope: Scope, preview_id: str,
    ) -> tuple[SharedTrajectoryPreview, int] | None:
        """读取脱敏分享预览及其文档版本。"""
        doc = await self._storage.documents.get(scope, SHARE_PREVIEWS, preview_id)
        if doc is None:
            return None
        b = doc.body
        preview = SharedTrajectoryPreview(
            preview_id=str(b["preview_id"]),
            message_ids=tuple(str(m) for m in b["message_ids"]),
            turns=_turns_from_list(b["turns"]),
            redacted_entities=int(b["redacted_entities"]),
            expires_at=datetime.fromisoformat(str(b["expires_at"])),
        )
        return preview, doc.version

    async def delete_share_preview(
        self, uow: UnitOfWork, scope: Scope, preview_id: str, *, expected_version: int,
    ) -> None:
        """消费并删除脱敏分享预览。"""
        await uow.documents.delete(scope, SHARE_PREVIEWS, preview_id, expected_version=expected_version)

    async def save_shared_trajectory(
        self, uow: UnitOfWork, scope: Scope, record: SharedTrajectoryRecord,
    ) -> None:
        """在事务内落库脱敏分享轨迹（绝不含未脱敏原文）。"""
        body: dict[str, Any] = {
            "trajectory_id": record.trajectory_id,
            "preview_id": record.preview_id,
            "message_ids": list(record.message_ids),
            "turns": _turns_to_list(record.turns),
            "redacted_entities": record.redacted_entities,
            "shared_at": record.shared_at.isoformat(),
        }
        await uow.documents.put(
            scope, SHARED_TRAJECTORIES, record.trajectory_id, body,
            label=scope_label(scope), expected_version=None,
        )

    async def list_shared_trajectories(
        self, scope: Scope, *, limit: int = 50,
    ) -> list[SharedTrajectoryRecord]:
        """按时间倒序列出本主人已确认分享的脱敏轨迹。"""
        page = await self._storage.documents.query(
            scope, SHARED_TRAJECTORIES, order_by="-trajectory_id", limit=limit,
        )
        out: list[SharedTrajectoryRecord] = []
        for doc in page.items:
            b = doc.body
            out.append(SharedTrajectoryRecord(
                trajectory_id=str(b["trajectory_id"]),
                preview_id=str(b["preview_id"]),
                message_ids=tuple(str(m) for m in b["message_ids"]),
                turns=_turns_from_list(b["turns"]),
                redacted_entities=int(b["redacted_entities"]),
                shared_at=datetime.fromisoformat(str(b["shared_at"])),
            ))
        return out
