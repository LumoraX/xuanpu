"""导出包写入端的假实现：在内存里打一个 zip，收尾时写 ``manifest.json``（规范第 7.5 节的包格式）。

包里的路径：``write_jsonl(name)`` → ``<name>.jsonl``，``write_file(path)`` → ``files/<path>``。
路径只许由非空、不是 ``.``/``..`` 的段用 ``/`` 连起来；同一个路径只能写一次（不悄悄覆盖）。
"""

from __future__ import annotations

import io
import json
import zipfile
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from collections.abc import Iterable
    from datetime import datetime

    from server.kernel.export import ExportSink

FORMAT = "xuanpu.export"
VERSION = 1


def _check_path(path: str) -> str:
    """包里的相对路径：不能空、不能以 / 开头、不能有空段或 . 与 .. 段。"""
    parts = path.split("/")
    if not path or any(part in ("", ".", "..") for part in parts) or "\\" in path:
        raise ValueError(f"导出包里的路径不合法：{path!r}")
    return path


class ZipExportSink:
    """把导出写进内存里的 zip；``finish()`` 写 manifest 并返回整包字节。"""

    def __init__(self, *, owner_id: str, exported_at: datetime) -> None:
        """记下是谁的包、什么时候导的。"""
        self._buffer = io.BytesIO()
        self._zip: zipfile.ZipFile | None = zipfile.ZipFile(self._buffer, "w",
                                                            zipfile.ZIP_DEFLATED)
        self._owner_id = owner_id
        self._exported_at = exported_at
        self._entries: list[dict[str, Any]] = []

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

    def write_file(self, path: str, data: bytes) -> None:
        """写 ``files/<path>``。"""
        full = "files/" + _check_path(path)
        self._write(full, bytes(data), {"bytes": len(data)})

    def finish(self) -> bytes:
        """写 ``manifest.json``、关 zip，返回整包字节。"""
        if self._zip is None:
            raise RuntimeError("导出包已收尾")
        manifest = {"format": FORMAT, "version": VERSION, "owner_id": self._owner_id,
                    "exported_at": self._exported_at.isoformat(), "entries": self._entries}
        self._zip.writestr("manifest.json",
                           json.dumps(manifest, ensure_ascii=False, indent=2).encode("utf-8"))
        self._zip.close()
        self._zip = None
        return self._buffer.getvalue()


def read_package(data: bytes) -> dict[str, bytes]:
    """把导出包读回成（路径 → 内容）。"""
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        return {name: archive.read(name) for name in archive.namelist()}


if TYPE_CHECKING:

    def _conforms(sink: ZipExportSink) -> ExportSink:
        """静态检查：满足 ``ExportSink``。"""
        return sink
