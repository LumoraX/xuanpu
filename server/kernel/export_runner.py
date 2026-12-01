"""导出与注销的工作者：整包导出、失败点名、断点续删、包的保留期。

- 导出：``request`` 在一个事务里建 ``owner.export`` 文档（``queued``）并追加 ``owner.ExportRequested``；
  ``run_export`` 依次调每个 ``Exportable.export``，成功就把 zip 存进对象存储（``exports/<id>.zip``），
  任何一个失败就把文档标 ``failed`` 并点名失败的那个，不存半截包。开始新导出前先删掉旧的 ``ready`` 包，
  否则文档导出会把旧包再装进新包。
- 注销：``start_erasure`` 把主人置 ``erasing`` 并删全部会话；``run_erasure`` 按「旧数据 → 各 Exportable
  （owner 排最后）→ 影子租户」的顺序逐步做，每步做完写进目录的进度，失败的那一步下一轮重试，已完成的不重做；
  全部做完才 ``tombstone``。
- 包在内存里打 zip（``ExportSink`` 的写入是同步方法）；第一版数据量够用，大包留作遗留问题。
"""

from __future__ import annotations

import asyncio
import io
import json
import logging
import zipfile
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Any

import anyio
from ulid import ULID

from server.kernel.errors import NotFoundError
from server.kernel.owner.deferred import Deferred, resolve
from server.kernel.owner.scope_issuer import erasure_scope
from server.kernel.owner.shadow_tenant import erase_shadow_tenant
from server.kernel.scope import OWNER_LABEL, OwnerId, OwnerInactive
from server.kernel.storage.ports import BlobRef, NotFound

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable, Sequence

    from server.kernel.export import Exportable, LegacyImportable, LegacyLink
    from server.kernel.owner.directory import OwnerDirectory
    from server.kernel.owner.identity.store import IdentityStore
    from server.kernel.scope import Scope, ScopeIssuer
    from server.kernel.storage.controlplane.store import ControlPlaneStore
    from server.kernel.storage.ports import Document, Storage

_log = logging.getLogger(__name__)

EXPORT_COLLECTION = "owner.export"
"""导出记录的文档集合；id 就是导出号。"""
EXPORT_ACTOR_ID = "owner.export"
"""导出与清理用的系统作用域执行者。"""
FORMAT = "xuanpu.export"
VERSION = 1
ERASURE_STEPS_PREFIX = ("exportable:", "legacy:")
"""注销步骤名前缀：``exportable:<name>``、``legacy:<name>``。"""
SHADOW_STEP = "shadow_tenant"
"""注销的最后一步：影子租户。"""
_ACTIVE = ["queued", "running"]
_PAGE = 200


def _check_path(path: str) -> str:
    """包里的相对路径：不能空、不能以 / 开头、不能有空段或 . 与 .. 段、不能有反斜杠。"""
    parts = path.split("/")
    if not path or any(part in ("", ".", "..") for part in parts) or "\\" in path:
        raise ValueError(f"导出包里的路径不合法：{path!r}")
    return path


class ZipSink:
    """``ExportSink`` 的真实现：内存里打 zip，``finish`` 写 ``manifest.json`` 并返回整包字节。"""

    def __init__(self) -> None:
        """空包。"""
        self._buffer = io.BytesIO()
        self._zip: zipfile.ZipFile | None = zipfile.ZipFile(self._buffer, "w",
                                                            zipfile.ZIP_DEFLATED)
        self._entries: list[dict[str, Any]] = []
        self._rows = 0

    def _write(self, path: str, data: bytes, entry: dict[str, Any]) -> None:
        """写一个条目；收尾后或重名都抛错。"""
        if self._zip is None:
            raise RuntimeError("导出包已收尾，不能再写")
        if any(e["path"] == path for e in self._entries):
            raise ValueError(f"导出包里 {path} 已写过")
        self._zip.writestr(path, data)
        self._entries.append({"path": path, **entry})

    def write_jsonl(self, name: str, rows: Iterable[dict[str, Any]]) -> None:
        """写 ``<name>.jsonl``：每行一个 JSON 对象（UTF-8，不转义中文）。"""
        path = _check_path(name) + ".jsonl"
        lines = [json.dumps(row, ensure_ascii=False, allow_nan=False) + "\n" for row in rows]
        self._write(path, "".join(lines).encode("utf-8"), {"rows": len(lines)})
        self._rows += len(lines)

    def write_file(self, path: str, data: bytes) -> None:
        """写 ``files/<path>``。"""
        self._write("files/" + _check_path(path), bytes(data), {"bytes": len(data)})

    def rows_written(self) -> int:
        """到目前为止写了多少行 JSONL（给 manifest 计条数）。"""
        return self._rows

    def entries(self) -> list[dict[str, Any]]:
        """已写条目的清单（路径与行数或字节数）。"""
        return list(self._entries)

    def finish(self, manifest: dict[str, Any]) -> bytes:
        """写 ``manifest.json``、关 zip，返回整包字节。"""
        if self._zip is None:
            raise RuntimeError("导出包已收尾")
        self._zip.writestr("manifest.json",
                           json.dumps(manifest, ensure_ascii=False, indent=2).encode("utf-8"))
        self._zip.close()
        self._zip = None
        return self._buffer.getvalue()


class ExportFailed(Exception):
    """某个 ``Exportable`` 导出失败（内部用：带上名字，由 ``run_export`` 转成文档上的点名）。"""

    def __init__(self, name: str) -> None:
        """记下失败的 Exportable 名字。"""
        super().__init__(name)
        self.name = name


class ExportRunner:
    """导出、注销与过期清理的工作者；实现 ``ExportRequests``。"""

    def __init__(self, *, storage: Deferred[Storage] | Storage,
                 directory: Deferred[OwnerDirectory] | OwnerDirectory,
                 issuer: Deferred[ScopeIssuer] | ScopeIssuer,
                 exportables: Callable[[], Sequence[Exportable]],
                 legacy: Callable[[], Sequence[LegacyImportable]],
                 control: Deferred[ControlPlaneStore] | ControlPlaneStore,
                 identity: Deferred[IdentityStore] | IdentityStore,
                 clock: Callable[[], datetime], retention: timedelta,
                 interval: float) -> None:
        """依赖都经构造函数注入，可以是组合根的 ``Deferred``（用时才取）；``exportables``、``legacy``
        是取清单的函数（延迟到用时才取）。"""
        self._storage_dep = storage
        self._directory_dep = directory
        self._issuer_dep = issuer
        self._exportables = exportables
        self._legacy = legacy
        self._control_dep = control
        self._identity_dep = identity
        self._clock = clock
        self._retention = retention
        self._interval = interval
        self._wake = anyio.Event()
        self._request_locks: dict[str, asyncio.Lock] = {}

    @property
    def _storage(self) -> Storage:
        """核心存储。"""
        return resolve(self._storage_dep)

    @property
    def _directory(self) -> OwnerDirectory:
        """主人目录。"""
        return resolve(self._directory_dep)

    @property
    def _issuer(self) -> ScopeIssuer:
        """作用域签发器。"""
        return resolve(self._issuer_dep)

    @property
    def _control(self) -> ControlPlaneStore:
        """控制面存储。"""
        return resolve(self._control_dep)

    @property
    def _identity(self) -> IdentityStore:
        """旧身份存储。"""
        return resolve(self._identity_dep)

    def wake(self) -> None:
        """叫醒 ``run_forever``：有新的导出或注销要做。"""
        self._wake.set()

    # ---- 导出 ----

    async def request(self, scope: Scope) -> str:
        """要一次导出；已有 ``queued``/``running`` 的回那个号，否则新建。

        「同时只有一个」靠按主人的进程内 ``asyncio.Lock`` 保证（检查与新建在同一把锁里）；
        第一版单进程部署，够用；多进程要换成存储层的条件写入。
        """
        lock = self._request_locks.setdefault(scope.owner_id, asyncio.Lock())
        async with lock:
            return await self._request_locked(scope)

    async def _request_locked(self, scope: Scope) -> str:
        """持锁时的检查与新建。"""
        active = await self._storage.documents.query(
            scope, EXPORT_COLLECTION, where={"status": {"$in": _ACTIVE}}, limit=1)
        if active.items:
            return active.items[0].id
        export_id = f"exp_{ULID()}"
        body = {"export_id": export_id, "status": "queued",
                "requested_at": self._clock().isoformat(), "finished_at": None,
                "failed_exportable": None, "blob": None}
        async with self._storage.unit_of_work(scope) as uow:
            await uow.documents.put(scope, EXPORT_COLLECTION, export_id, body,
                                    label=OWNER_LABEL, expected_version=None)
            uow.events.append("owner.ExportRequested", {"export_id": export_id},
                              label=OWNER_LABEL)
        self.wake()
        return export_id

    async def list_exports(self, scope: Scope) -> list[dict[str, Any]]:
        """这位主人的导出记录，新的在前。"""
        page = await self._storage.documents.query(scope, EXPORT_COLLECTION,
                                                   order_by="-requested_at", limit=_PAGE)
        keys = ("export_id", "status", "requested_at", "finished_at", "failed_exportable")
        return [{k: d.body[k] for k in keys} for d in page.items]

    async def download(self, scope: Scope, export_id: str) -> bytes:
        """取包的字节；不是本主人的或不是 ``ready`` 一律 ``NotFoundError``。"""
        doc = await self._storage.documents.get(scope, EXPORT_COLLECTION, export_id)
        if doc is None or doc.body["status"] != "ready":
            raise NotFoundError("没有这个导出包")
        try:
            return await self._storage.blobs.get(scope, BlobRef(**doc.body["blob"]))
        except NotFound as e:
            raise NotFoundError("没有这个导出包") from e

    async def _update_doc(self, scope: Scope, doc: Document, changes: dict[str, Any],
                          event: tuple[str, dict[str, Any]] | None = None) -> Document:
        """一个事务里改导出文档（带版本）并可选追加事件。"""
        async with self._storage.unit_of_work(scope) as uow:
            new = await uow.documents.put(scope, EXPORT_COLLECTION, doc.id,
                                          {**doc.body, **changes}, label=OWNER_LABEL,
                                          expected_version=doc.version)
            if event is not None:
                uow.events.append(event[0], event[1], label=OWNER_LABEL)
        return new

    async def _expire(self, scope: Scope, doc: Document) -> None:
        """删包（已不在算达成）并把文档标 ``expired``。"""
        if doc.body["blob"] is not None:
            try:
                await self._storage.blobs.delete(scope, BlobRef(**doc.body["blob"]))
            except NotFound:
                _log.info("导出包已不在，直接标过期 export_id=%s", doc.id)
        await self._update_doc(scope, doc, {"status": "expired", "blob": None})

    async def _ready_docs(self, scope: Scope) -> list[Document]:
        """这位主人所有 ``ready`` 的导出文档。"""
        page = await self._storage.documents.query(
            scope, EXPORT_COLLECTION, where={"status": "ready"}, limit=_PAGE)
        return page.items

    async def run_export(self, owner_id: OwnerId, export_id: str) -> None:
        """做一次导出：先清旧包，逐个 Exportable 写进 zip，成功存包、失败点名。"""
        scope = await self._issuer.system(owner_id, actor_id=EXPORT_ACTOR_ID)
        doc = await self._storage.documents.get(scope, EXPORT_COLLECTION, export_id)
        if doc is None or doc.body["status"] not in _ACTIVE:
            return
        for old in await self._ready_docs(scope):
            await self._expire(scope, old)
        doc = await self._update_doc(scope, doc, {"status": "running"})
        try:
            data, manifest_names = await self._build(scope, owner_id)
        except ExportFailed as e:
            await self._finish_failed(scope, doc, e.name)
            return
        except Exception:
            await self._finish_failed(scope, doc, None)
            raise
        key = f"exports/{export_id}.zip"
        ref = await self._storage.blobs.put(scope, key, data, content_type="application/zip",
                                            label=OWNER_LABEL)
        blob = {"key": ref.key, "size": ref.size, "content_type": ref.content_type}
        await self._update_doc(scope, doc, {
            "status": "ready", "finished_at": self._clock().isoformat(), "blob": blob,
            "exportables": manifest_names},
            ("owner.ExportReady", {"export_id": export_id, "status": "ready"}))

    async def _finish_failed(self, scope: Scope, doc: Document, name: str | None) -> None:
        """把导出标成失败（点名失败的 Exportable）并追加事件。"""
        await self._update_doc(
            scope, doc,
            {"status": "failed", "finished_at": self._clock().isoformat(),
             "failed_exportable": name},
            ("owner.ExportReady", {"export_id": doc.id, "status": "failed"}))

    async def _build(self, scope: Scope, owner_id: OwnerId) -> tuple[bytes, list[str]]:
        """逐个导出并打包；某个失败抛 ``ExportFailed``（带名字）。"""
        sink = ZipSink()
        summary: list[dict[str, Any]] = []
        for exp in self._exportables():
            started, rows_before = self._clock(), sink.rows_written()
            try:
                await exp.export(scope, sink)
            except Exception as e:
                _log.exception("导出失败 exportable=%s", exp.name)
                raise ExportFailed(exp.name) from e
            summary.append({"name": exp.name, "rows": sink.rows_written() - rows_before,
                            "seconds": (self._clock() - started).total_seconds(), "ok": True})
        manifest = {"format": FORMAT, "version": VERSION, "owner_id": owner_id,
                    "exported_at": self._clock().isoformat(), "exportables": summary,
                    "entries": sink.entries()}
        return sink.finish(manifest), [s["name"] for s in summary]

    # ---- 注销 ----

    async def start_erasure(self, scope: Scope) -> None:
        """开始注销：先置 ``erasing`` 并删全部会话，再记事件（重复调用不重复记），叫醒工作者。"""
        owner = await self._directory.get_owner(scope.owner_id)
        first = owner is None or owner.status != "erasing"
        await self._directory.set_status(scope.owner_id, "erasing")
        await self._directory.delete_sessions(scope.owner_id)
        if first:
            async with self._storage.unit_of_work(scope) as uow:
                uow.events.append("owner.ErasureStarted", {}, label=OWNER_LABEL)
        self.wake()

    def _erasure_order(self) -> list[Exportable]:
        """注销时的 Exportable 顺序：``owner`` 排最后（别的步骤还可能要用登录数据）。"""
        items = list(self._exportables())
        return [e for e in items if e.name != "owner"] + [e for e in items if e.name == "owner"]

    async def run_erasure(self, owner_id: OwnerId) -> bool:
        """做完（或接着做）一位主人的注销；全做完返回 True，某步抛错记日志并返回 False。"""
        owner = await self._directory.get_owner(owner_id)
        if owner is None or owner.status != "erasing":
            return True  # 已销毁（或不在注销中）：没有要做的
        scope = await erasure_scope(self._directory, owner_id)
        done = await self._directory.erasure_done(owner_id)
        links = await self._directory.legacy_links(owner_id)
        steps: list[tuple[str, Callable[[], Any]]] = []
        for imp in self._legacy():
            steps.append((f"{ERASURE_STEPS_PREFIX[1]}{imp.name}", self._legacy_eraser(imp, links)))
        for exp in self._erasure_order():
            steps.append((f"{ERASURE_STEPS_PREFIX[0]}{exp.name}", self._eraser(exp, scope)))
        steps.append((SHADOW_STEP, self._shadow_eraser(owner_id)))
        for name, action in steps:
            if name in done:
                continue
            try:
                await action()
                await self._directory.mark_erasure_step(owner_id, name, self._clock())
            except Exception:
                _log.exception("注销步骤失败 owner=%s step=%s，下一轮重试", owner_id, name)
                return False
        if not await self._final_sweep(owner_id, scope):
            return False
        await self._directory.tombstone(owner_id, self._clock())
        return True

    async def _final_sweep(self, owner_id: OwnerId, scope: Scope) -> bool:
        """墓碑前把每个 Exportable 再 erase 一遍（幂等、不记步骤），清掉记录的步骤做完之后才落下的迟到写入。"""
        for exp in self._erasure_order():
            try:
                await exp.erase(scope)
            except Exception:
                _log.exception("注销收尾扫失败 owner=%s exportable=%s，下一轮重试", owner_id, exp.name)
                return False
        return True

    @staticmethod
    def _eraser(exp: Exportable, scope: Scope) -> Callable[[], Any]:
        """一个 Exportable 的删除动作。"""
        return lambda: exp.erase(scope)

    @staticmethod
    def _legacy_eraser(imp: LegacyImportable, links: list[LegacyLink]) -> Callable[[], Any]:
        """一个旧数据导入者对这位主人每条对应的删除动作。"""
        async def run() -> None:
            """逐条对应删旧数据。"""
            for link in links:
                await imp.erase_legacy(link)
        return run

    def _shadow_eraser(self, owner_id: OwnerId) -> Callable[[], Any]:
        """影子租户的删除动作。"""
        return lambda: erase_shadow_tenant(self._control, self._identity, owner_id)

    # ---- 清理与循环 ----

    async def purge_expired(self) -> int:
        """删超过保留期的 ``ready`` 包，顺带清目录里过期的会话与令牌；返回删了几个包。"""
        now = self._clock()
        purged = 0
        async for owner_id in self._storage.owners():
            try:
                scope = await self._issuer.system(owner_id, actor_id=EXPORT_ACTOR_ID)
            except OwnerInactive:
                continue  # 注销中的主人不在这里清，由注销流程负责
            for doc in await self._ready_docs(scope):
                finished = datetime.fromisoformat(doc.body["finished_at"])
                if now - finished > self._retention:
                    await self._expire(scope, doc)
                    purged += 1
        await self._directory.purge_expired(now)
        return purged

    async def _queued(self) -> list[tuple[OwnerId, str]]:
        """所有待做（``queued``，或上次中断留下的 ``running``）的导出。"""
        found: list[tuple[OwnerId, str]] = []
        async for owner_id in self._storage.owners():
            try:
                scope = await self._issuer.system(owner_id, actor_id=EXPORT_ACTOR_ID)
            except OwnerInactive:
                continue
            page = await self._storage.documents.query(
                scope, EXPORT_COLLECTION, where={"status": {"$in": _ACTIVE}}, limit=_PAGE)
            found.extend((owner_id, d.id) for d in page.items)
        return found

    async def run_once(self) -> None:
        """循环里的一轮：注销、导出、清理；每件事的错误各自记日志，不拖累别的。"""
        for owner_id in await self._directory.owners_with_status("erasing"):
            await self._guarded(f"erasure {owner_id}", self.run_erasure(owner_id))
        for owner_id, export_id in await self._queued():
            await self._guarded(f"export {export_id}", self.run_export(owner_id, export_id))
        await self._guarded("purge", self.purge_expired())

    @staticmethod
    async def _guarded(what: str, work: Any) -> None:
        """跑一件事；出错 ``logger.exception`` 后继续（取消不被拦）。"""
        try:
            await work
        except Exception:
            _log.exception("导出工作者出错 what=%s", what)

    async def run_forever(self) -> None:
        """常驻循环：做一轮，然后等唤醒或 ``interval`` 秒；可取消。"""
        while True:
            wake = self._wake = anyio.Event()
            try:
                await self.run_once()
            except Exception:
                _log.exception("导出工作者一轮失败")
            with anyio.move_on_after(self._interval):
                await wake.wait()


__all__ = ["ERASURE_STEPS_PREFIX", "EXPORT_COLLECTION", "SHADOW_STEP", "ExportRunner", "ZipSink"]
