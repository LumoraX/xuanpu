"""资料库命令的测试：表单齐备、上传与撤回、改名挪动还原、删除撤回与 30 天真删、主人隔离。"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import pytest

from server.kernel.errors import NotFoundError
from server.kernel.scope import EXTERNAL_LABEL
from server.kernel.storage.ports import BlobRef, NotFound
from tests.server.vault._env import A, B, Env

if TYPE_CHECKING:
    from server.kernel.commands import CommandResult

DAY = 86400


async def _files(env: Env, scope: Any = A) -> list[dict[str, Any]]:
    """经查询列文件。"""
    out = await env.bus.query(scope, "vault.files", {})
    files: list[dict[str, Any]] = out["files"]
    return files


async def _undo(env: Env, result: CommandResult, scope: Any = A) -> None:
    """撤回一次命令并断言办成。"""
    assert result.ok and result.undo is not None
    back = await env.undo.undo(scope, result.undo.undo_id)
    assert back.ok, back.reason


async def test_every_command_has_form_and_effect() -> None:
    """六条命令都登记进总线，带中英表单、栏 files 与列表查询。"""
    env = Env()
    assert {s.name for s in env.specs} == {
        "vault.upload_file", "vault.rename_file", "vault.move_file", "vault.delete_file",
        "vault.restore_version", "vault.undelete_file"}
    for locale in ("zh", "en"):
        forms = {f.command: f for f in env.bus.forms(locale)}
        assert set(forms) == {s.name for s in env.specs}
    forms = {f.command: f for f in env.bus.forms("zh")}
    for spec in env.specs:
        assert forms[spec.name].section == "files"
        assert forms[spec.name].list_query == "vault.files"
    assert {f.name: f.kind for f in forms["vault.upload_file"].fields}["file"] == "file"
    undoable = {s.name: s.undoable for s in env.specs}
    assert undoable["vault.undelete_file"] is False
    assert all(v for k, v in undoable.items() if k != "vault.undelete_file")


async def test_upload_then_undo_deletes() -> None:
    """上传成功带撤回句柄；撤回后文件不在列表里，uploads/ 那份已删。"""
    env = Env()
    res = await env.upload(name="a.txt", matter_id="m1")
    assert res.ok and res.undo is not None
    files = await _files(env)
    assert [(f["name"], f["version"], f["matter_id"], f["size"]) for f in files] == [
        ("a.txt", 1, "m1", 5)]
    with pytest.raises(NotFound):
        await env.storage.blobs.get(A, BlobRef("uploads/upl_x", 5, "text/plain"))
    await _undo(env, res)
    assert await _files(env) == []


async def test_upload_default_name_and_new_version() -> None:
    """不给名字取上传 key 的最后一段；给 file_id 就是新版本，撤回回到原版。"""
    env = Env()
    first = await env.upload(key="uploads/upl_first")
    assert (await _files(env))[0]["name"] == "upl_first"
    fid = first.data["file_id"]
    second = await env.upload(key="uploads/upl_2", data=b"second!", name="b.txt", file_id=fid)
    assert second.ok
    assert (await _files(env))[0]["version"] == 2
    await _undo(env, second)
    versions = (await env.bus.query(A, "vault.versions", {"file_id": fid}))["versions"]
    assert [v["version"] for v in versions] == [1, 2, 3]  # 撤回是还原版本 1 成第 3 版
    current = await env.vault.get(A, fid)
    assert current.data == b"hello"


async def test_upload_external_label_kept() -> None:
    """含外部内容的上传照存，文件标 external。"""
    env = Env()
    ref = await env.storage.blobs.put(A, "uploads/upl_e", b"x", content_type="text/plain",
                                      label=EXTERNAL_LABEL)
    res = await env.bus.dispatch(A, "vault.upload_file", {"file": ref, "name": "e.txt"},
                                 labels=[EXTERNAL_LABEL])
    assert res.ok
    info = await env.vault.info(A, res.data["file_id"])
    assert info.label.trust == "external"


async def test_rename_move_restore_undo_roundtrip() -> None:
    """改名、挪事项、还原版本各自撤回后回到原值。"""
    env = Env()
    up = await env.upload(name="a.txt", matter_id="m1")
    fid = up.data["file_id"]
    rn = await env.bus.dispatch(A, "vault.rename_file", {"file_id": fid, "name": "b.txt"})
    assert (await _files(env))[0]["name"] == "b.txt"
    await _undo(env, rn)
    assert (await _files(env))[0]["name"] == "a.txt"
    mv = await env.bus.dispatch(A, "vault.move_file", {"file_id": fid, "matter_id": "m2"})
    assert (await _files(env))[0]["matter_id"] == "m2"
    await _undo(env, mv)
    assert (await _files(env))[0]["matter_id"] == "m1"
    await env.upload(key="uploads/upl_2", data=b"v2", file_id=fid)
    rs = await env.bus.dispatch(A, "vault.restore_version", {"file_id": fid, "version": 1})
    assert rs.ok and (await env.vault.get(A, fid)).data == b"hello"
    assert (await _files(env))[0]["version"] == 3
    await _undo(env, rs)
    assert (await env.vault.get(A, fid)).data == b"v2"


async def test_delete_undo_within_30_days_then_purge_after() -> None:
    """删除后排了真删；撤回取消定时；再删后过 30 天 blob 全删。"""
    env = Env()
    up = await env.upload(name="a.txt")
    fid = up.data["file_id"]
    keys = [v.blob_key for v in (await _versions(env, fid))]
    dele = await env.bus.dispatch(A, "vault.delete_file", {"file_id": fid})
    assert dele.ok and await _files(env) == []
    assert [t.key for t in await env.scheduler.pending(A)] == [f"vault.purge:{fid}"]
    await _undo(env, dele)
    assert len(await _files(env)) == 1
    assert await env.scheduler.pending(A) == []
    await env.bus.dispatch(A, "vault.delete_file", {"file_id": fid})
    await env.clock.advance(30 * DAY + 1)
    await env.events.idle()
    for k in keys:
        with pytest.raises((NotFoundError, NotFound)):
            await env.storage.blobs.get(A, BlobRef(k, 5, "text/plain"))
    with pytest.raises(NotFoundError):
        await env.vault.info(A, fid)


async def test_purge_skips_when_redeleted_or_restored() -> None:
    """定时到点时文件已恢复就不删；重删后以新的删除时刻为准。"""
    env = Env()
    fid = (await env.upload(name="a.txt")).data["file_id"]
    await env.bus.dispatch(A, "vault.delete_file", {"file_id": fid})
    await env.clock.advance(20 * DAY)
    await env.bus.dispatch(A, "vault.undelete_file", {"file_id": fid})
    await env.bus.dispatch(A, "vault.delete_file", {"file_id": fid})
    await env.clock.advance(15 * DAY)  # 距第二次删 15 天
    await env.events.idle()
    assert (await env.vault.info(A, fid)).deleted_at is not None
    await env.clock.advance(16 * DAY)
    await env.events.idle()
    with pytest.raises(NotFoundError):
        await env.vault.info(A, fid)


async def test_commands_isolate_owners() -> None:
    """主人 B 对 A 的文件改名、删除、恢复版本都得 NotFoundError。"""
    env = Env()
    fid = (await env.upload(name="a.txt")).data["file_id"]
    for name, payload in (("vault.rename_file", {"file_id": fid, "name": "x"}),
                          ("vault.delete_file", {"file_id": fid}),
                          ("vault.restore_version", {"file_id": fid, "version": 1}),
                          ("vault.move_file", {"file_id": fid, "matter_id": "m"})):
        with pytest.raises(NotFoundError):
            await env.bus.dispatch(B, name, payload)
    assert len(await _files(env)) == 1


async def _versions(env: Env, fid: str) -> list[Any]:
    """读文件文档里的版本链（含 blob key）。"""
    from server.contexts.vault.adapters.documents import VaultDocuments

    found = await VaultDocuments().file(env.storage.documents, A, fid)
    assert found is not None
    return list(found[0].versions)
