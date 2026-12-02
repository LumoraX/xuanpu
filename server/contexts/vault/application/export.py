"""资料库的导出与注销：每个文件的每个版本都导出，注销时删净 blob 与文档。"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from server.contexts.vault.adapters.documents import ArtifactDoc, VaultDocuments
from server.kernel.export import label_row
from server.kernel.storage.ports import BlobRef, NotFound

if TYPE_CHECKING:
    from server.contexts.vault.application.service import VaultService
    from server.contexts.vault.domain.files import FileDoc, VersionEntry
    from server.kernel.export import ExportSink
    from server.kernel.scope import Scope
    from server.kernel.storage.ports import Document, Storage

__all__ = ["VaultExportable"]

_DOCS = VaultDocuments()


def _safe(name: str) -> str:
    """文件名里的路径分隔符换成下划线，免得导出包里多出目录或越界。"""
    return name.replace("/", "_").replace("\\", "_")


def _path(f: FileDoc, v: VersionEntry) -> str:
    """一个版本的字节在导出包里的路径（相对 ``files/``）。"""
    return f"vault/{f.id}/v{v.n}-{_safe(v.name)}"


class VaultExportable:
    """资料库的 ``Exportable``：``vault/files.jsonl``、``vault/artifacts.jsonl`` 与全部版本字节。"""

    name = "vault"

    def __init__(self, storage: Storage, vault: VaultService) -> None:
        """注入存储与资料库服务。"""
        self._storage = storage
        self._vault = vault

    async def _files(self, scope: Scope) -> list[tuple[FileDoc, Document]]:
        """这位主人的全部文件（含已删的），读文档拿版本链与 blob key。"""
        out: list[tuple[FileDoc, Document]] = []
        for info in await self._vault.list_all(scope, include_deleted=True):
            found = await _DOCS.file(self._storage.documents, scope, info.ref.id)
            if found is not None:  # 列出之后被并发真删了：不导
                out.append(found)
        return out

    async def export(self, scope: Scope, sink: ExportSink) -> None:
        """每个文件一行元数据（不含字节），每个版本一个字节文件；成果记录另成一份。"""
        rows: list[dict[str, Any]] = []
        artifacts: list[dict[str, Any]] = []
        for f, doc in await self._files(scope):
            for v in f.versions:
                ref = BlobRef(v.blob_key, v.size, v.content_type)
                sink.write_file(_path(f, v), await self._storage.blobs.get(scope, ref))
            rows.append(self._row(f, doc))
            for a in await _DOCS.artifacts_of_file(self._storage.documents, scope, f.id):
                artifacts.append({"id": a.id, **ArtifactDoc.from_doc(a).to_body()})
        sink.write_jsonl("vault/files", rows)
        sink.write_jsonl("vault/artifacts", artifacts)

    @staticmethod
    def _row(f: FileDoc, doc: Document) -> dict[str, Any]:
        """一个文件的导出行：元数据加版本清单。"""
        body = f.to_body()
        body["versions"] = [{**v.to_body(), "file": f"files/{_path(f, v)}"}
                            for v in f.versions]
        for v in body["versions"]:
            del v["blob_key"]  # 内部存储 key 不进导出包
        return {"id": f.id, **body, "label": label_row(doc.label)}

    async def erase(self, scope: Scope) -> None:
        """先删 blob 再删文档：中途失败重跑即可；blob 已不在就算了。"""
        for f, doc in await self._files(scope):
            for v in f.versions:
                try:
                    await self._storage.blobs.delete(
                        scope, BlobRef(v.blob_key, v.size, v.content_type))
                except NotFound:
                    continue  # 上次中断前已删：要的结果已达成
            arts = await _DOCS.artifacts_of_file(self._storage.documents, scope, f.id)
            async with self._storage.unit_of_work(scope) as uow:
                for a in arts:
                    await _DOCS.delete_artifact(uow, scope, a)
                await _DOCS.delete_file(uow, scope, f.id, expected_version=doc.version)
