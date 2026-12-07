"""退出组织清缓存、保留个人笔记与个人导出对账测试（O3 验收 #5）。

验证：
1. 组织 A 隔间内同时有 ``org_cache``（资料库文件+成果 blob、记忆外部/缓存断言与笔记）与
   ``personal_note``（资料库本人笔记、本人亲口记的断言与笔记），私人隔间也有私人文件与断言；
2. 退出组织 A（``purge_cache=True``）：
   - 组织 A 的 ``org_cache`` 文档数与二进制对象数全部归 0；
   - 组织 A 的 ``personal_note`` 保留，主人本人可只读查看，不可再写，管家/系统均读不到；
   - 在组织 A 隔间做 ``MemoryApi.find / semantic / related`` 全部返回空（管家拿不到任何组织 A 断言）；
3. 个人导出（``VaultExportable`` + ``MemoryExportable`` 写入 ``ZipSink``）：
   - 导出 zip 含全部私人数据与组织 A 的 ``personal_note``；
   - 导出 zip 含 **0** 条组织 A 的 ``org_cache`` 文件、成果、断言或笔记（哪怕退出前直接导出，也不导出
     ``org_cache``！）。
"""

from __future__ import annotations

import io
import json
import zipfile
from datetime import UTC, datetime

import pytest

from server.contexts.governance.compartments.application.cleaners import (
    MemoryCompartmentCleaner,
    VaultCompartmentCleaner,
)
from server.contexts.governance.compartments.application.service import CompartmentsService
from server.contexts.governance.compartments.domain.model import NOTE_MARK_COLLECTION
from server.contexts.memory.adapters.documents import NOTES, Note
from server.contexts.memory.adapters.export import MemoryExportable
from server.contexts.memory.api import AssertionDraft, SubjectRef
from server.contexts.memory.application.service import MemoryService
from server.contexts.vault.application.export import VaultExportable
from server.contexts.vault.application.service import VaultService
from server.kernel.errors import NotFoundError
from server.kernel.export_runner import ZipSink
from server.kernel.scope import (
    OWNER_LABEL,
    Actor,
    Compartment,
    CompartmentClosedError,
    Label,
    OwnerId,
)
from server.kernel.storage.memory import MemoryStorage
from server.kernel.storage.ports import BlobRef, NotFound
from tests.fakes.owner import FakeOwnerProfiles
from tests.fakes.scope import FakeScopeIssuer

T0 = datetime(2026, 12, 7, 11, tzinfo=UTC)


def _read_jsonl(zf: zipfile.ZipFile, name: str) -> list[dict[str, object]]:
    """从导出 zip 读取指定 JSONL 文件。"""
    raw = zf.read(name).decode("utf-8").strip()
    if not raw:
        return []
    return [json.loads(line) for line in raw.splitlines()]


async def test_exit_purges_org_cache_keeps_personal_note_and_export_reconciles() -> None:
    """验收 #5：退出清零组织缓存与 blob、保留个人笔记且管家不可读、个人导出零组织缓存。"""
    storage = MemoryStorage(clock=lambda: T0)
    profiles = FakeOwnerProfiles()
    issuer = FakeScopeIssuer()
    mem_cleaner = MemoryCompartmentCleaner(lambda: storage)
    vault_cleaner = VaultCompartmentCleaner(lambda: storage)
    comp_svc = CompartmentsService(
        storage=lambda: storage,
        profiles=lambda: profiles,
        issuer=lambda: issuer,
        clock=lambda: T0,
        cleaners=lambda: (mem_cleaner, vault_cleaner),
    )
    mem = MemoryService(storage=lambda: storage, clock=lambda: T0, relation_map=True)
    vault = VaultService(storage, clock=lambda: T0)

    priv = await issuer.owner(OwnerId("own_a"))
    comp_a = Compartment("realm", "org_a")
    scope_a = await issuer.owner(OwnerId("own_a"), compartment=comp_a)
    butler_a = scope_a.as_actor(Actor("butler", "butler"))
    label_a_owner = Label(comp_a, "owner")
    label_a_ext = Label(comp_a, "external")

    await comp_svc.open_compartment(
        priv, realm_id="org_a", display_name="甲公司", kind="organization"
    )

    # 1. 写入私人隔间数据
    priv_file = await vault.store(
        priv, "diary.md", b"my private diary", "text/markdown", label=OWNER_LABEL
    )
    await mem.record(
        priv,
        AssertionDraft(
            subject=SubjectRef("person", "林老师"),
            predicate="note.偏好",
            value="喜欢乌龙茶",
            provenance="owner_said",
            source_kind="conversation",
            source_ref=None,
            label=OWNER_LABEL,
        ),
    )

    # 2. 写入组织 A 隔间的 org_cache（文件、成果、外部/缓存记忆断言与笔记）
    cache_file = await vault.store(
        scope_a,
        "org_a_cache.pdf",
        b"%PDF org cache bytes",
        "application/pdf",
        label=label_a_owner,
        origin_kind="org_cache",
    )
    art = await vault.store_artifact(
        scope_a,
        "org_a_deliverable.md",
        b"# Org Deliverable",
        "text/markdown",
        label=label_a_owner,
        job_id="job_1",
        artisan_id="doc",
        commission_id="com_1",
    )
    cache_doc = await storage.documents.get(scope_a, "vault.file", cache_file.id)
    assert cache_doc is not None
    cache_blob_key = str(cache_doc.body["versions"][0]["blob_key"])
    art_doc = await storage.documents.get(scope_a, "vault.file", art.file_id)
    assert art_doc is not None
    art_blob_key = str(art_doc.body["versions"][0]["blob_key"])

    cache_asr = await mem.record(
        scope_a,
        AssertionDraft(
            subject=SubjectRef("person", "甲公司项目经理"),
            predicate="note.工单",
            value="甲公司内部工单缓存内容",
            provenance="pending",
            source_kind="observation",
            source_ref="org://ticket/1",
            label=label_a_ext,
        ),
    )
    async with storage.unit_of_work(scope_a) as uow:
        await uow.documents.put(
            scope_a,
            NOTES,
            "note_org_cache",
            Note("note_org_cache", cache_file.id, "org_a_cache.pdf", 0, "组织缓存摘录", "bat_1", T0).to_body(),
            label=label_a_ext,
            expected_version=None,
        )
        await uow.documents.put(
            scope_a,
            NOTE_MARK_COLLECTION,
            "memory_note:note_org_cache",
            {"kind": "memory_note", "target_id": "note_org_cache", "realm_id": "org_a",
             "origin_kind": "org_cache", "created_at": T0.isoformat()},
            label=OWNER_LABEL,
            expected_version=None,
        )

    # 3. 写入组织 A 隔间里的本人笔记（文件 + 亲口记的断言 + 本人笔记块）
    personal_file = await vault.store(
        scope_a,
        "my_work_notes.md",
        b"my own personal reflections",
        "text/markdown",
        label=label_a_owner,
        origin_kind="personal_note",
    )
    personal_asr = await mem.record(
        scope_a,
        AssertionDraft(
            subject=SubjectRef("person", "我自己"),
            predicate="note.个人复盘",
            value="在甲公司学到的项目管理方法",
            provenance="owner_said",
            source_kind="conversation",
            source_ref=None,
            label=label_a_owner,
        ),
    )
    async with storage.unit_of_work(scope_a) as uow:
        await uow.documents.put(
            scope_a,
            NOTES,
            "note_personal",
            Note("note_personal", personal_file.id, "my_work_notes.md", 0, "我自己的复盘笔记", "bat_2", T0).to_body(),
            label=label_a_owner,
            expected_version=None,
        )

    # 退出前先测一次个人导出：就算没退出，个人导出也必须跳过 org_cache！
    pre_sink = ZipSink()
    await VaultExportable(storage, vault).export(priv, pre_sink)
    await MemoryExportable(storage=lambda: storage, relation_map=True).export(priv, pre_sink)
    with zipfile.ZipFile(io.BytesIO(pre_sink.finish({"format": "test"}))) as zf:
        exported_file_ids = {r["id"] for r in _read_jsonl(zf, "vault/files.jsonl")}
        assert priv_file.id in exported_file_ids
        assert personal_file.id in exported_file_ids
        assert cache_file.id not in exported_file_ids
        assert art.file_id not in exported_file_ids
        exported_asr_ids = {r["id"] for r in _read_jsonl(zf, "memory/assertions.jsonl")}
        assert cache_asr.id not in exported_asr_ids
        assert personal_asr.id in exported_asr_ids

    # 4. 退出组织 A 并清理工作缓存
    exited = await comp_svc.exit_compartment(priv, "org_a", purge_cache=True)
    assert exited.state == "exited" and exited.cache_purged_at is not None

    # 核对 org_cache 文档与二进制对象数全部为 0
    assert await storage.documents.get(priv, "vault.file", cache_file.id) is None
    assert await storage.documents.get(priv, "vault.file", art.file_id) is None
    assert await storage.documents.get(priv, "memory.assertion", cache_asr.id) is None
    assert await storage.documents.get(priv, NOTES, "note_org_cache") is None
    for blob_key in (cache_blob_key, art_blob_key):
        with pytest.raises(NotFound):
            await storage.blobs.get(priv, BlobRef(blob_key, 0, "application/octet-stream"))

    # 个人笔记仍在：主人本人只读可见、不可写；管家读不到
    got_personal = await vault.get(scope_a, personal_file.id)
    assert got_personal.data == b"my own personal reflections"
    with pytest.raises(CompartmentClosedError):
        await vault.store(scope_a, "new.md", b"x", "text/markdown", label=label_a_owner)
    with pytest.raises(NotFoundError):
        await vault.get(butler_a, personal_file.id)
    assert await vault.list(butler_a) == []

    # 退出后组织 A 的记忆在 find / semantic / related 中均返回空（管家拿不到任何组织 A 断言）
    assert await mem.find(scope_a, text="项目管理") == []
    assert await mem.find(butler_a, text="项目管理") == []
    assert await mem.semantic(butler_a, "项目管理") == []
    assert await mem.find(priv, text="项目管理") == []

    # 5. 退出后执行个人整份导出：含私人数据与该隔间个人笔记，0 条组织 A 缓存与成果
    post_sink = ZipSink()
    export_scope = await issuer.system(OwnerId("own_a"), actor_id="owner.export")
    await VaultExportable(storage, vault).export(export_scope, post_sink)
    await MemoryExportable(storage=lambda: storage, relation_map=True).export(export_scope, post_sink)
    with zipfile.ZipFile(io.BytesIO(post_sink.finish({"format": "test"}))) as zf:
        files_rows = _read_jsonl(zf, "vault/files.jsonl")
        art_rows = _read_jsonl(zf, "vault/artifacts.jsonl")
        asr_rows = _read_jsonl(zf, "memory/assertions.jsonl")
        note_rows = _read_jsonl(zf, "memory/notes.jsonl")

        assert {r["id"] for r in files_rows} == {priv_file.id, personal_file.id}
        assert art_rows == []
        assert cache_asr.id not in {r["id"] for r in asr_rows}
        assert personal_asr.id in {r["id"] for r in asr_rows}
        assert {r["id"] for r in note_rows} == {"note_personal"}
