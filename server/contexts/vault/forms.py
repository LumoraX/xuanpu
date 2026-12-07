"""资料库的命令与查询：上传、改名、挪事项、删除、还原版本、恢复，以及「更多」文件栏的两份列表。

红线 8：每条命令都有声明式表单，不靠模型也能在「更多」里做完。除「恢复」外每个改动都登记
反向命令（反向命令本身也是已登记的命令，撤回时经命令总线执行）。
"""

from __future__ import annotations

from dataclasses import replace
from typing import TYPE_CHECKING

from pydantic import BaseModel, Field
from pydantic.config import JsonDict  # noqa: TC002 —— 注解里用

from server.contexts.vault.domain.files import strictest
from server.kernel.commands import CommandResult, CommandSpec, QuerySpec
from server.kernel.errors import InvalidRequestError
from server.kernel.forms import form_from_model
from server.kernel.gate.ports import EffectClass
from server.kernel.scope import Label
from server.kernel.storage.ports import BlobRef  # noqa: TC001 —— pydantic 运行时解析

if TYPE_CHECKING:
    from server.contexts.vault.application import Provider
    from server.contexts.vault.application.purge import PurgePlanner
    from server.contexts.vault.application.service import VaultService
    from server.kernel.commands import CommandContext
    from server.kernel.gate.ports import Change, UndoRegistry
    from server.kernel.scope import Scope
    from server.kernel.storage.ports import Storage

__all__ = ["command_specs", "query_specs"]

SECTION = "files"
UPLOADS_PREFIX = "uploads/"
"""经 ``/v2`` 上传的文件在主人 ``BlobStore`` 里的 key 前缀（与 HTTP 层的约定一致）。"""
LIST_QUERY = "vault.files"


def _is_upload_key(key: str) -> bool:
    """key 在 ``uploads/`` 下，且没有空段、``.``、``..`` 段。"""
    return key.startswith(UPLOADS_PREFIX) and all(
        part not in ("", ".", "..") for part in key.split("/"))


def _label(zh: str, en: str) -> JsonDict:
    """表单字段的中英文案。"""
    return {"label": {"zh": zh, "en": en}}


class CreateDocumentInput(BaseModel):
    """动态新建一份 Markdown 文档的入参（供管家或项目匠人直接写入资料库）。"""

    name: str = Field(min_length=1, max_length=200,
                      json_schema_extra=_label("文档名", "Document name"))
    content: str = Field("", max_length=200_000,
                         json_schema_extra=_label("正文（Markdown）", "Content (Markdown)"))
    matter_id: str | None = Field(None, json_schema_extra=_label("所属事项", "Matter"))
    folder: str = Field("", max_length=200,
                        json_schema_extra=_label("文件夹（可选，如 第一阶段）",
                                                 "Folder (optional)"))


class UploadInput(BaseModel):
    """上传一个新文件的入参（只新建，不动已有文件）。"""

    file: BlobRef = Field(json_schema_extra=_label("文件", "File"))
    name: str = Field(min_length=1, json_schema_extra=_label("文件名", "Name"))
    matter_id: str | None = Field(None, json_schema_extra=_label("所属事项", "Matter"))
    folder: str = Field("", max_length=200,
                        json_schema_extra=_label("文件夹（可选）", "Folder (optional)"))


class ReplaceInput(BaseModel):
    """替换文件（加一个新版本）的入参。"""

    file_id: str = Field(json_schema_extra=_label("替换哪个文件", "File to replace"))
    file: BlobRef = Field(json_schema_extra=_label("新文件", "New file"))
    name: str | None = Field(None, json_schema_extra=_label("文件名（不填沿用）",
                                                          "Name (keep current if empty)"))


class RenameInput(BaseModel):
    """改名的入参。"""

    file_id: str = Field(json_schema_extra=_label("文件", "File"))
    name: str = Field(min_length=1, json_schema_extra=_label("新文件名", "New name"))


class MoveInput(BaseModel):
    """挪事项或文件夹的入参。"""

    file_id: str = Field(json_schema_extra=_label("文件", "File"))
    matter_id: str | None = Field(None, json_schema_extra=_label("挪到事项", "Matter"))
    folder: str | None = Field(None, max_length=200,
                               json_schema_extra=_label("挪到文件夹（空串为根目录）",
                                                        "Folder (empty for root)"))


class FileInput(BaseModel):
    """只指一个文件的入参（删除、恢复）。"""

    file_id: str = Field(json_schema_extra=_label("文件", "File"))


class RestoreInput(BaseModel):
    """还原版本的入参。"""

    file_id: str = Field(json_schema_extra=_label("文件", "File"))
    version: int = Field(ge=1, json_schema_extra=_label("还原到第几版", "Version"))


class FilesParams(BaseModel):
    """列文件的参数。"""

    matter_id: str | None = Field(None, json_schema_extra=_label("事项", "Matter"))


class VersionsParams(BaseModel):
    """列版本的参数。"""

    file_id: str = Field(json_schema_extra=_label("文件", "File"))


class _Handlers:
    """七条命令的处理函数；端口延迟取（组合时还没装好）。"""

    def __init__(self, vault: Provider[VaultService], undo: Provider[UndoRegistry],
                 storage: Provider[Storage], purge: Provider[PurgePlanner]) -> None:
        """记下四个提供者。"""
        self._vault = vault
        self._undo = undo
        self._storage = storage
        self._purge = purge

    async def _done(self, scope: Scope, command: str, inverse: dict[str, object],
                    summary: str, data: dict[str, object]) -> CommandResult:
        """登记反向命令并交回结果。"""
        handle = await self._undo().register(scope, command=command, inverse=inverse,
                                             summary=summary)
        return CommandResult(ok=True, data=data, undo=handle)

    async def _read_upload(self, scope: Scope, ref: BlobRef) -> bytes:
        """读出 uploads/ 里的字节；不是上传区的 key 一律拒绝（之后会删它，不能删到别的对象）。

        HTTP 层已经挡过一次；命令也可能不经 HTTP 进来（对话、组合层），这里再守一道。
        """
        if not _is_upload_key(ref.key):
            raise InvalidRequestError(f"文件引用只能指向上传的文件（{UPLOADS_PREFIX}…）")
        return await self._storage().blobs.get(scope, ref)

    async def create_document(self, scope: Scope, payload: BaseModel,
                              ctx: CommandContext) -> CommandResult:
        """新建一份 Markdown 文档直接存进资料库；反向是删除。"""
        assert isinstance(payload, CreateDocumentInput)
        cleaned = payload.name.strip()
        if not cleaned:
            raise InvalidRequestError("文档名不能为空")
        filename = cleaned if cleaned.lower().endswith((".md", ".txt")) else f"{cleaned}.md"
        label = strictest(ctx.labels) if ctx.labels else Label(scope.compartment, "owner")
        ref = await self._vault().store(
            scope, filename, payload.content.encode("utf-8"), "text/markdown",
            label=label, matter_id=payload.matter_id, folder=payload.folder)
        return await self._done(
            scope, "vault.delete_file", {"file_id": ref.id}, "新建了一份文档",
            {"file_id": ref.id, "name": ref.name, "version": ref.version,
             "matter_id": payload.matter_id, "folder": ref.folder})

    async def upload(self, scope: Scope, payload: BaseModel,
                     ctx: CommandContext) -> CommandResult:
        """上传新文件：读出 uploads/ 的字节存进资料库，再删掉上传那份；反向是删除。"""
        assert isinstance(payload, UploadInput)
        label = strictest(ctx.labels) if ctx.labels else Label(scope.compartment, "owner")
        data = await self._read_upload(scope, payload.file)
        ref = await self._vault().store(scope, payload.name, data, payload.file.content_type,
                                        label=label, matter_id=payload.matter_id,
                                        folder=payload.folder)
        await self._storage().blobs.delete(scope, payload.file)
        return await self._done(scope, "vault.delete_file", {"file_id": ref.id},
                                "上传了一个文件", {"file_id": ref.id, "version": ref.version,
                                               "folder": ref.folder})

    async def replace(self, scope: Scope, payload: BaseModel,
                      ctx: CommandContext) -> CommandResult:
        """给已有文件加新版本（modify）；不给名字沿用当前名；反向是还原到原来的当前版。"""
        assert isinstance(payload, ReplaceInput)
        vault = self._vault()
        before = (await vault.info(scope, payload.file_id)).ref
        label = strictest(ctx.labels) if ctx.labels else Label(scope.compartment, "owner")
        data = await self._read_upload(scope, payload.file)
        ref = await vault.store(scope, payload.name or before.name, data,
                                payload.file.content_type, label=label,
                                file_id=payload.file_id)
        await self._storage().blobs.delete(scope, payload.file)
        return await self._done(scope, "vault.restore_version",
                                {"file_id": ref.id, "version": before.version},
                                "给一个文件传了新版本",
                                {"file_id": ref.id, "version": ref.version})

    async def rename(self, scope: Scope, payload: BaseModel,
                     ctx: CommandContext) -> CommandResult:
        """改名；反向是改回原名。"""
        assert isinstance(payload, RenameInput)
        old = (await self._vault().info(scope, payload.file_id)).ref.name
        ref = await self._vault().rename(scope, payload.file_id, payload.name)
        return await self._done(scope, "vault.rename_file",
                                {"file_id": ref.id, "name": old}, "改了一个文件的名字",
                                {"file_id": ref.id, "name": ref.name})

    async def move(self, scope: Scope, payload: BaseModel, ctx: CommandContext) -> CommandResult:
        """换事项或文件夹；反向是挪回原事项与原文件夹。"""
        assert isinstance(payload, MoveInput)
        old = await self._vault().info(scope, payload.file_id)
        ref = await self._vault().move(
            scope, payload.file_id, payload.matter_id, folder=payload.folder)
        return await self._done(
            scope, "vault.move_file",
            {"file_id": ref.id, "matter_id": old.matter_id, "folder": old.folder},
            "挪了一个文件的位置",
            {"file_id": ref.id, "matter_id": payload.matter_id, "folder": ref.folder})

    async def delete(self, scope: Scope, payload: BaseModel,
                     ctx: CommandContext) -> CommandResult:
        """标记删除并排 30 天后的真删；反向是恢复。"""
        assert isinstance(payload, FileInput)
        at = await self._vault().delete(scope, payload.file_id)
        await self._purge().plan(scope, payload.file_id, at)
        return await self._done(scope, "vault.undelete_file", {"file_id": payload.file_id},
                                "删了一个文件", {"file_id": payload.file_id,
                                                 "deleted_at": at.isoformat()})

    async def restore(self, scope: Scope, payload: BaseModel,
                      ctx: CommandContext) -> CommandResult:
        """把旧版本复制成新版本；反向是再还原到原来的当前版。"""
        assert isinstance(payload, RestoreInput)
        before = (await self._vault().info(scope, payload.file_id)).ref.version
        ref = await self._vault().restore_version(scope, payload.file_id, payload.version)
        return await self._done(scope, "vault.restore_version",
                                {"file_id": ref.id, "version": before}, "还原了一个文件的版本",
                                {"file_id": ref.id, "version": ref.version})

    async def undelete(self, scope: Scope, payload: BaseModel,
                       ctx: CommandContext) -> CommandResult:
        """恢复已删的文件并取消真删定时；这条命令本身不可撤回（它就是删除的反向）。"""
        assert isinstance(payload, FileInput)
        ref = await self._vault().undelete(scope, payload.file_id)
        await self._purge().unplan(scope, payload.file_id)
        return CommandResult(ok=True, data={"file_id": ref.id})


def _spec(name: str, model: type[BaseModel], handler: object, change: Change,
          zh: str, en: str, *, undoable: bool = True) -> CommandSpec:
    """一条文件命令的登记：栏 files、主人地盘、带列表查询的表单。"""
    return CommandSpec(
        name=name, input_model=model, handler=handler,  # type: ignore[arg-type]
        form=replace(form_from_model(model, section=SECTION), list_query=LIST_QUERY),
        effect=EffectClass.OWNER_DOMAIN, change=change, undoable=undoable,
        title={"zh": zh, "en": en})


def command_specs(*, vault: Provider[VaultService], undo: Provider[UndoRegistry],
                  storage: Provider[Storage], purge: Provider[PurgePlanner]) -> list[CommandSpec]:
    """资料库的八条命令。"""
    h = _Handlers(vault, undo, storage, purge)
    return [
        _spec("vault.create_document", CreateDocumentInput, h.create_document, "create",
              "新建文档", "Create a document"),
        _spec("vault.upload_file", UploadInput, h.upload, "create", "上传文件", "Upload a file"),
        _spec("vault.replace_file", ReplaceInput, h.replace, "modify",
              "替换文件（加一个新版本）", "Replace file (new version)"),
        _spec("vault.rename_file", RenameInput, h.rename, "modify", "文件改名", "Rename a file"),
        _spec("vault.move_file", MoveInput, h.move, "modify", "挪文件到别的事项",
              "Move a file to another matter"),
        _spec("vault.delete_file", FileInput, h.delete, "delete", "删除文件", "Delete a file"),
        _spec("vault.restore_version", RestoreInput, h.restore, "modify", "还原文件的旧版本",
              "Restore an older version"),
        _spec("vault.undelete_file", FileInput, h.undelete, "modify", "恢复已删的文件",
              "Restore a deleted file", undoable=False),
    ]


def query_specs(*, vault: Provider[VaultService]) -> list[QuerySpec]:
    """资料库的两条查询：文件列表与版本列表。"""

    async def files(scope: Scope, params: BaseModel) -> dict[str, object]:
        """列文件（不含已删的），各取最新版与基础属性（创建/更新时间、来源、标签）。"""
        assert isinstance(params, FilesParams)
        rows = await vault().list_all(scope, matter_id=params.matter_id)
        return {"files": [{
            "id": i.ref.id,
            "name": i.ref.name,
            "version": i.ref.version,
            "content_type": i.ref.content_type,
            "size": i.ref.size,
            "matter_id": i.matter_id,
            "folder": i.folder,
            "created_at": i.created_at.isoformat() if i.created_at is not None else None,
            "updated_at": i.updated_at.isoformat() if i.updated_at is not None else None,
            "created_by": i.created_by,
            "updated_by": i.updated_by,
            "label": {"trust": i.label.trust, "sensitivity": i.label.sensitivity},
        } for i in rows]}

    async def versions(scope: Scope, params: BaseModel) -> dict[str, object]:
        """一个文件的全部版本，旧到新（含每版时间与操作者）。"""
        assert isinstance(params, VersionsParams)
        return {"versions": [{
            "version": r.version,
            "name": r.name,
            "content_type": r.content_type,
            "size": r.size,
            "created_at": r.created_at.isoformat() if r.created_at is not None else None,
            "by": r.by,
        } for r in await vault().versions(scope, params.file_id)]}

    return [QuerySpec("vault.files", FilesParams, files),
            QuerySpec("vault.versions", VersionsParams, versions)]
