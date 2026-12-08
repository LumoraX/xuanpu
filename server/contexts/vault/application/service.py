"""资料库服务：文件的版本链、改名挪动删除恢复、成果幂等，事件与文档同事务。

存法：先把内容写进 blob，再在一个事务里写文档与事件；事务失败就把刚写的 blob 删掉。
"""

from __future__ import annotations

import hashlib
from typing import TYPE_CHECKING, Literal

import anyio
from ulid import ULID

from server.contexts.vault import events
from server.contexts.vault.adapters.documents import ArtifactDoc, VaultDocuments
from server.contexts.vault.api import ArtifactInfo, FileContent, FileRef, VaultFileInfo
from server.contexts.vault.domain.files import (
    By,
    FileDoc,
    VersionEntry,
    normalize_folder,
    strictest,
)
from server.kernel.errors import ConflictError, InvalidRequestError, NotFoundError
from server.kernel.scope import OWNER_LABEL, Compartment, CompartmentClosedError
from server.kernel.storage.ports import BlobRef, VersionConflict

if TYPE_CHECKING:
    from collections.abc import Callable
    from datetime import datetime

    from server.contexts.vault.events import Change
    from server.kernel.scope import Label, Scope
    from server.kernel.storage.ports import Document, Storage

_RETRIES = 3
_Infos = list[VaultFileInfo]  # 类里有个 list 方法，类内的注解不能直接写 list[...]
_DOCS = VaultDocuments()
_BY: dict[str, By] = {"owner": "owner", "butler": "butler", "artisan": "artisan",
                      "system": "system"}
_COMPARTMENTS = "governance.compartment"
_NOTE_MARKS = "governance.compartment_note_mark"
OriginKind = Literal["personal_note", "org_cache"]
"""组织隔间里文件的归属分类：本人笔记（保留并导出）或组织工作缓存（退出清理、不随个人导出）。"""


class _ArtifactExists(Exception):  # noqa: N818 —— 内部信号，不是错误
    """并发里别人先存了同一 ``(job_id, name)`` 的成果；本次的 blob 与文档已回滚。"""


def artifact_id_for(job_id: str, name: str) -> str:
    """成果 id 由 ``(job_id, name)`` 决定：并发存同一份时，后到的撞上主键而不是各建一份。"""
    digest = hashlib.sha256(f"{job_id}\x00{name}".encode()).hexdigest()
    return f"art_{digest[:32]}"


def _by(scope: Scope) -> By:
    """事件里的 ``by``：取执行者种类；连接不能直接写资料库。"""
    by = _BY.get(scope.actor.kind)
    if by is None:
        raise InvalidRequestError(f"{scope.actor.kind} 不能直接写资料库")
    return by


def _ref(f: FileDoc, n: int | None = None) -> FileRef:
    """文件某一版的 ``FileRef``（名字、类型、时间与操作者取该版的）。"""
    v = f.version(n)
    return FileRef(f.id, v.name, v.n, v.content_type, v.size, folder=f.folder,
                   created_at=v.at, by=v.by)


class VaultService:
    """真资料库：实现 ``VaultApi`` 与 ``VaultArtifacts``，外加文件管理动作。"""

    def __init__(self, storage: Storage, *, clock: Callable[[], datetime]) -> None:
        """注入存储与时钟。"""
        self._storage = storage
        self._clock = clock

    # ---- 隔间与归类辅助 ----

    async def _is_exited(self, scope: Scope, compartment: Compartment) -> bool:
        """组织隔间是否已退出；私人隔间恒为假（不额外查库）。"""
        if compartment.kind != "realm" or compartment.realm_id is None:
            return False
        doc = await self._storage.documents.get(scope, _COMPARTMENTS, compartment.realm_id)
        return doc is not None and doc.body.get("state") == "exited"

    async def _ensure_writable(self, scope: Scope) -> None:
        """已退出的组织隔间拒绝一切写入与修改。"""
        if await self._is_exited(scope, scope.compartment):
            raise CompartmentClosedError("该组织隔间已退出，不能再写入或修改")

    async def origin_kind(self, scope: Scope, file_id: str) -> OriginKind | None:
        """查询一份组织隔间文件的归属分类；私人隔间文件返回 ``None``。"""
        f, doc = await self._load(scope, file_id)
        return await self._file_origin_kind(scope, f, doc)

    async def _file_origin_kind(self, scope: Scope, f: FileDoc,
                                doc: Document) -> OriginKind | None:
        """组织隔间文件的归属：优先读显式标记，未标时按来源与执行者判默认。"""
        if doc.label.compartment.kind != "realm":
            return None
        mark = await self._storage.documents.get(scope, _NOTE_MARKS, f"vault:{f.id}")
        if mark is not None:
            raw = mark.body.get("origin_kind")
            if raw == "personal_note":
                return "personal_note"
            if raw == "org_cache":
                return "org_cache"
        if doc.label.trust != "owner" or any(
                v.artifact_id is not None or v.by != "owner" for v in f.versions):
            return "org_cache"
        return "personal_note"

    async def _can_read_doc(self, scope: Scope, f: FileDoc, doc: Document) -> bool:
        """同隔间可读；已退出组织隔间里 ``org_cache`` 一律不可读，管家/系统不可读，仅主人本人可读个人笔记。"""
        if doc.label.compartment != scope.compartment:
            return False
        if doc.label.compartment.kind != "realm":
            return True
        if not await self._is_exited(scope, doc.label.compartment):
            return True
        if scope.actor.kind != "owner":
            return False
        return (await self._file_origin_kind(scope, f, doc)) == "personal_note"

    # ---- 读 ----

    async def _load(self, scope: Scope, file_id: str) -> tuple[FileDoc, Document]:
        """读文件（含已删的）；没有抛 ``NotFoundError``。"""
        found = await _DOCS.file(self._storage.documents, scope, file_id)
        if found is None:
            raise NotFoundError(f"没有文件 {file_id}")
        return found

    async def _load_live(self, scope: Scope, file_id: str) -> FileDoc:
        """读文件；已删或按隔间不可读的当作不存在。"""
        f, doc = await self._load(scope, file_id)
        if f.deleted_at is not None or not await self._can_read_doc(scope, f, doc):
            raise NotFoundError(f"没有文件 {file_id}")
        return f

    async def get(self, scope: Scope, file_id: str, *,
                  version: int | None = None) -> FileContent:
        """取文件内容；不给版本就取最新。标签是文件文档上存着的（各版本合并后最严的）。"""
        f, doc = await self._load(scope, file_id)
        if f.deleted_at is not None or not await self._can_read_doc(scope, f, doc):
            raise NotFoundError(f"没有文件 {file_id}")
        entry = f.version(version)
        data = await self._storage.blobs.get(
            scope, BlobRef(entry.blob_key, entry.size, entry.content_type))
        return FileContent(_ref(f, entry.n), data, label=doc.label)

    async def versions(self, scope: Scope, file_id: str) -> list[FileRef]:
        """一个文件的全部版本，旧到新。"""
        f = await self._load_live(scope, file_id)
        return [_ref(f, v.n) for v in f.versions]

    async def list(self, scope: Scope, matter_id: str | None = None) -> list[FileRef]:
        """列文件（各取最新版，不含已删的，按隔间与退出状态过滤）。"""
        found = await _DOCS.files(self._storage.documents, scope, matter_id=matter_id)
        return [_ref(f) for f, d in found if await self._can_read_doc(scope, f, d)]

    async def list_all(self, scope: Scope, *, matter_id: str | None = None,
                       include_deleted: bool = False) -> _Infos:
        """列文件概况（含标签）；个人导出（私人隔间 ``include_deleted=True``）跳过全部 ``org_cache``
        而保留私人文件与各组织隔间里的个人笔记；账号注销（``owner.erasure``）返回全部以便删净。"""
        found = await _DOCS.files(self._storage.documents, scope, matter_id=matter_id,
                                  include_deleted=include_deleted)
        if include_deleted and matter_id is None and scope.compartment.kind == "private":
            if scope.actor.kind == "system" and scope.actor.id == "owner.erasure":
                return [self._info(f, d) for f, d in found]
            out: _Infos = []
            for f, d in found:
                if d.label.compartment.kind == "realm" and (
                        await self._file_origin_kind(scope, f, d)) == "org_cache":
                    continue
                out.append(self._info(f, d))
            return out
        return [self._info(f, d) for f, d in found if await self._can_read_doc(scope, f, d)]

    async def info(self, scope: Scope, file_id: str) -> VaultFileInfo:
        """取一个文件的概况；已删的也给，按隔间不可读抛 ``NotFoundError``。"""
        f, doc = await self._load(scope, file_id)
        if not await self._can_read_doc(scope, f, doc):
            raise NotFoundError(f"没有文件 {file_id}")
        return self._info(f, doc)

    @staticmethod
    def _info(f: FileDoc, doc: Document) -> VaultFileInfo:
        """由文件与它的文档拼概况（含相对文件夹、首个版本的创建时间与当前版本的更新时间）。"""
        first = f.versions[0]
        current = f.version()
        return VaultFileInfo(
            _ref(f), f.matter_id, doc.label, f.deleted_at, folder=f.folder,
            created_at=first.at, updated_at=current.at,
            created_by=first.by, updated_by=current.by)

    async def artifact(self, scope: Scope, artifact_id: str) -> ArtifactInfo:
        """取一份成果；没有抛 ``NotFoundError``。"""
        a = await _DOCS.artifact(self._storage.documents, scope, artifact_id)
        if a is None:
            raise NotFoundError(f"没有成果 {artifact_id}")
        return await self._artifact_info(scope, a)

    async def _artifact_info(self, scope: Scope, a: ArtifactDoc) -> ArtifactInfo:
        """成果记录加上文件的全部版本。"""
        f, _ = await self._load(scope, a.file_id)
        v = f.version(a.version)
        return ArtifactInfo(a.id, a.file_id, a.version, v.name, v.content_type, a.job_id,
                            a.commission_id, a.artisan_id, a.created_at,
                            tuple(_ref(f, e.n) for e in f.versions))

    # ---- 存 ----

    async def store(self, scope: Scope, name: str, data: bytes, content_type: str, *,
                    label: Label, matter_id: str | None = None,
                    file_id: str | None = None, folder: str | None = None,
                    origin_kind: OriginKind | None = None) -> FileRef:
        """存一个文件；给了 ``file_id`` 就为它加一个新版本，否则新建。

        组织隔间里可显式指定 ``origin_kind``（``personal_note`` 或 ``org_cache``）；私人隔间不受影响。
        """
        await self._ensure_writable(scope)
        f = await self._add_version(scope, name, data, content_type, label=label,
                                    matter_id=matter_id, file_id=file_id, folder=folder,
                                    origin_kind=origin_kind)
        return _ref(f)

    async def store_artifact(self, scope: Scope, name: str, data: bytes, content_type: str, *,
                             label: Label, job_id: str, artisan_id: str,
                             commission_id: str | None,
                             matter_id: str | None = None) -> ArtifactInfo:
        """存一份成果；同一 ``(job_id, name)`` 已存过就原样交回，不加版本。"""
        await self._ensure_writable(scope)
        old = await _DOCS.artifact_of_job(self._storage.documents, scope, job_id, name)
        if old is not None:
            return await self._artifact_info(scope, old)
        artifact = ArtifactDoc(artifact_id_for(job_id, name), f"file_{ULID()}", 1, job_id, name,
                               commission_id, artisan_id, self._clock())
        try:
            await self._add_version(scope, name, data, content_type, label=label,
                                    matter_id=matter_id, file_id=None, job_id=job_id,
                                    artifact=artifact, origin_kind="org_cache")
        except _ArtifactExists:
            winner = await _DOCS.artifact(self._storage.documents, scope, artifact.id)
            if winner is None:
                raise
            return await self._artifact_info(scope, winner)
        return await self._artifact_info(scope, artifact)

    async def restore_version(self, scope: Scope, file_id: str, version: int) -> FileRef:
        """把旧版本的内容复制成一个新版本追加到末尾。"""
        await self._ensure_writable(scope)
        f, doc = await self._load(scope, file_id)
        f.ensure_live()
        content = await self.get(scope, file_id, version=version)
        f = await self._add_version(
            scope, content.ref.name, content.data, content.ref.content_type,
            label=doc.label, matter_id=None, file_id=file_id)
        return _ref(f)

    async def _add_version(self, scope: Scope, name: str, data: bytes, content_type: str, *,
                           label: Label, matter_id: str | None, file_id: str | None,
                           folder: str | None = None,
                           job_id: str | None = None,
                           artifact: ArtifactDoc | None = None,
                           origin_kind: OriginKind | None = None) -> FileDoc:
        """加版本：并发改了同一文件就重读重试，至多 ``_RETRIES`` 次。"""
        for attempt in range(_RETRIES):
            try:
                return await self._attempt(scope, name, data, content_type, label=label,
                                           matter_id=matter_id, file_id=file_id, folder=folder,
                                           job_id=job_id, artifact=artifact,
                                           origin_kind=origin_kind)
            except VersionConflict:
                if artifact is not None and await _DOCS.artifact(
                        self._storage.documents, scope, artifact.id) is not None:
                    raise _ArtifactExists from None  # 别人先存了：不重试，交回他那份
                if attempt == _RETRIES - 1:
                    raise ConflictError(f"文件 {file_id} 被并发修改，请重试") from None
        raise AssertionError("unreachable")  # pragma: no cover

    async def _attempt(self, scope: Scope, name: str, data: bytes, content_type: str, *,
                       label: Label, matter_id: str | None, file_id: str | None,
                       folder: str | None, job_id: str | None,
                       artifact: ArtifactDoc | None,
                       origin_kind: OriginKind | None = None) -> FileDoc:
        """一次尝试：读链、写 blob、开事务写文档与事件；事务失败就删 blob。"""
        normalized_folder = None if folder is None else normalize_folder(folder)
        old: tuple[FileDoc, Document] | None = None
        if artifact is not None:
            fid = artifact.file_id
        elif file_id is None:
            fid = f"file_{ULID()}"
        else:
            fid = file_id
            old = await self._load(scope, file_id)
            old[0].ensure_live()
        n = 1 if old is None else old[0].next_number
        by = _by(scope)
        entry = VersionEntry(
            n, f"vault/{fid}/{n}-{ULID()}", len(data), hashlib.sha256(data).hexdigest(), content_type,
            name, by, self._clock(), job_id, None if artifact is None else artifact.id)
        merged = label if old is None else strictest([old[1].label, label])
        ref = await self._storage.blobs.put(scope, entry.blob_key, data,
                                            content_type=content_type, label=merged)
        try:
            doc = FileDoc.first(fid, entry, matter_id, folder=normalized_folder or "") if old is None \
                else old[0].with_version(entry, matter_id, folder=normalized_folder)
            async with self._storage.unit_of_work(scope) as uow:
                await _DOCS.put_file(uow, scope, doc, label=merged,
                                     expected_version=None if old is None else old[1].version)
                if artifact is not None:
                    await _DOCS.put_artifact(uow, scope, artifact, label=merged)
                if merged.compartment.kind == "realm" and merged.compartment.realm_id is not None:
                    resolved_origin: OriginKind = (
                        origin_kind
                        if origin_kind is not None
                        else ("org_cache" if (artifact is not None or merged.trust != "owner"
                                              or by != "owner") else "personal_note")
                    )
                    existing_mark = await uow.documents.get(scope, _NOTE_MARKS, f"vault:{fid}")
                    await uow.documents.put(
                        scope, _NOTE_MARKS, f"vault:{fid}",
                        {"kind": "vault_file", "target_id": fid,
                         "realm_id": merged.compartment.realm_id,
                         "origin_kind": resolved_origin,
                         "created_at": self._clock().isoformat()},
                        label=OWNER_LABEL,
                        expected_version=None if existing_mark is None else existing_mark.version,
                    )
                uow.events.append("vault.FileVersioned", events.FileVersioned(
                    file_id=fid, version=n, matter_id=doc.matter_id, by=by,
                    job_id=job_id).model_dump(mode="json"), label=merged,
                    commission_id=None if artifact is None else artifact.commission_id)
        except BaseException as exc:
            await self._drop_blob(scope, ref, exc)
            raise
        return doc

    async def _drop_blob(self, scope: Scope, ref: BlobRef, cause: BaseException) -> None:
        """事务失败后删掉刚写的 blob；删也失败就把两个异常一起抛，不吞。"""
        try:
            with anyio.CancelScope(shield=True):  # 被取消时也要把 blob 清掉
                await self._storage.blobs.delete(scope, ref)
        except Exception as drop_exc:
            if isinstance(cause, Exception):
                raise ExceptionGroup("存文件失败，清理 blob 也失败", [cause, drop_exc]) from None
            raise

    # ---- 管理动作 ----

    async def _change(self, scope: Scope, file_id: str, change: Change,
                      apply: Callable[[FileDoc], FileDoc]) -> FileDoc:
        """读改写一个文件的文档并发 ``FileChanged``；并发冲突重读重试。"""
        await self._ensure_writable(scope)
        for attempt in range(_RETRIES):
            f, doc = await self._load(scope, file_id)
            if doc.label.compartment != scope.compartment:
                raise NotFoundError(f"没有文件 {file_id}")
            new = apply(f)
            try:
                async with self._storage.unit_of_work(scope) as uow:
                    await _DOCS.put_file(uow, scope, new, label=doc.label,
                                         expected_version=doc.version)
                    uow.events.append(
                        "vault.FileChanged",
                        events.FileChanged(file_id=file_id, change=change).model_dump(mode="json"),
                        label=doc.label)
            except VersionConflict:
                if attempt == _RETRIES - 1:
                    raise ConflictError(f"文件 {file_id} 被并发修改，请重试") from None
                continue
            return new
        raise AssertionError("unreachable")  # pragma: no cover

    async def rename(self, scope: Scope, file_id: str, name: str) -> FileRef:
        """改名；已删的抛 ``ConflictError``。"""
        return _ref(await self._change(scope, file_id, "renamed", lambda f: f.renamed(name)))

    async def move(self, scope: Scope, file_id: str, matter_id: str | None, *,
                   folder: str | None = None) -> FileRef:
        """换事项或相对文件夹；已删的抛 ``ConflictError``。"""
        return _ref(await self._change(
            scope, file_id, "moved", lambda f: f.moved(matter_id, folder=folder)))

    async def delete(self, scope: Scope, file_id: str) -> datetime:
        """标记删除（可恢复），返回删除时刻。"""
        at = self._clock()
        await self._change(scope, file_id, "deleted", lambda f: f.deleted(at))
        return at

    async def undelete(self, scope: Scope, file_id: str) -> FileRef:
        """恢复已删的文件。"""
        return _ref(await self._change(scope, file_id, "undeleted", lambda f: f.undeleted()))

    async def purge(self, scope: Scope, file_id: str) -> bool:
        """彻底删除：只删「已删且过了删除时刻」的，返回删没删；文件不存在抛 ``NotFoundError``。"""
        f, doc = await self._load(scope, file_id)
        if f.deleted_at is None or self._clock() < f.deleted_at:
            return False
        await self._erase(scope, f, doc)
        return True

    async def discard_job_artifacts(self, scope: Scope, job_id: str) -> int:
        """丢掉一件没成的派工留下的成果；只由它建的文件整个真删，返回真删的文件数。"""
        erased = 0
        for art in await _DOCS.artifacts_of_job(self._storage.documents, scope, job_id):
            found = await _DOCS.file(self._storage.documents, scope, art.body["file_id"])
            if found is not None and all(v.job_id == job_id for v in found[0].versions):
                await self._erase(scope, *found)
                erased += 1
                continue
            async with self._storage.unit_of_work(scope) as uow:  # 文件已是别人的：只删成果记录
                await _DOCS.delete_artifact(uow, scope, art)
        return erased

    async def _erase(self, scope: Scope, f: FileDoc, doc: Document) -> None:
        """真删一个文件：文档、它名下的成果记录与 ``FileChanged(purged)`` 同事务，之后删 blob。"""
        file_id = f.id
        arts = await _DOCS.artifacts_of_file(self._storage.documents, scope, file_id)
        async with self._storage.unit_of_work(scope) as uow:
            await _DOCS.delete_file(uow, scope, file_id, expected_version=doc.version)
            for a in arts:
                await _DOCS.delete_artifact(uow, scope, a)
            uow.events.append(
                "vault.FileChanged",
                events.FileChanged(file_id=file_id, change="purged").model_dump(mode="json"),
                label=doc.label)
        for v in f.versions:  # 文档先没，再删 blob：中途失败只留孤儿 blob，不留指向空的文档
            await self._storage.blobs.delete(scope, BlobRef(v.blob_key, v.size, v.content_type))
