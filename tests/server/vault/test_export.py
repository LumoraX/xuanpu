"""资料库导出与注销：每个版本都导出，注销后文档与 blob 不剩。"""

from __future__ import annotations

from typing import Any

from server.contexts.vault.adapters.documents import ARTIFACTS, FILES
from server.kernel.scope import OWNER_LABEL
from tests.server.vault._env import A, Env


class Sink:
    """记录写入的导出端。"""

    def __init__(self) -> None:
        """空。"""
        self.jsonl: dict[str, list[dict[str, Any]]] = {}
        self.files: dict[str, bytes] = {}

    def write_jsonl(self, name: str, rows: Any) -> None:
        """记行。"""
        assert name not in self.jsonl
        self.jsonl[name] = list(rows)

    def write_file(self, path: str, data: bytes) -> None:
        """记文件。"""
        assert path not in self.files
        self.files[path] = data


async def test_export_writes_every_version_and_erase_removes_blobs() -> None:
    """两个文件共三个版本：三个字节文件与每文件一行的 jsonl；erase 后什么都不剩。"""
    env = Env()
    f1 = (await env.upload(name="a.txt", data=b"one")).data["file_id"]
    ref = await env.storage.blobs.put(A, "uploads/upl_2", b"two", content_type="text/plain",
                                      label=OWNER_LABEL)
    await env.bus.dispatch(A, "vault.replace_file", {"file_id": f1, "file": ref})
    f2 = (await env.upload(key="uploads/upl_3", data=b"three", name="b/c.txt")).data["file_id"]
    await env.bus.dispatch(A, "vault.delete_file", {"file_id": f2})
    sink = Sink()
    await env.exportable.export(A, sink)
    assert env.exportable.name == "vault"
    assert set(sink.files) == {f"vault/{f1}/v1-a.txt", f"vault/{f1}/v2-a.txt",
                               f"vault/{f2}/v1-b_c.txt"}
    assert sink.files[f"vault/{f1}/v2-a.txt"] == b"two"
    rows = sink.jsonl["vault/files"]
    assert {r["id"] for r in rows} == {f1, f2}
    assert all("data" not in str(r.keys()) for r in rows)
    r1 = next(r for r in rows if r["id"] == f1)
    assert [v["n"] for v in r1["versions"]] == [1, 2]
    assert r1["versions"][0]["file"] == f"files/vault/{f1}/v1-a.txt"
    assert next(r for r in rows if r["id"] == f2)["deleted_at"] is not None
    await env.exportable.erase(A)
    for collection in (FILES, ARTIFACTS):
        assert (await env.storage.documents.query(A, collection, limit=10)).items == []
    inventory: Any = env.storage
    keys = [b.ref.key for b in await inventory.stored_blobs(A)]
    assert not [k for k in keys if k.startswith("vault/")]
    await env.exportable.erase(A)  # 可以重跑
