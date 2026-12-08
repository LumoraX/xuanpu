"""资料库命令的测试：表单齐备、上传与撤回、改名挪动还原、删除撤回与 30 天真删、主人隔离。"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import pytest

from server.kernel.errors import InvalidRequestError, NotFoundError
from server.kernel.scope import EXTERNAL_LABEL, OWNER_LABEL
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
    """八条命令都登记进总线，带中英表单、栏 files 与列表查询。"""
    env = Env()
    assert {s.name for s in env.specs} == {
        "vault.create_document", "vault.upload_file", "vault.replace_file", "vault.rename_file",
        "vault.move_file", "vault.delete_file", "vault.restore_version", "vault.undelete_file"}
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


async def test_create_document_then_undo_deletes() -> None:
    """动态新建 Markdown 文档自动补 .md、绑定事项且支持撤回删除。"""
    env = Env()
    res = await env.bus.dispatch(A, "vault.create_document", {
        "name": "03-需求规格说明书",
        "content": "# 03-需求规格说明书\n\n- 阶段：第一阶段\n",
        "matter_id": "mt_biren",
    })
    assert res.ok and res.undo is not None
    fid = res.data["file_id"]
    assert res.data["name"] == "03-需求规格说明书.md"
    files = await _files(env)
    assert [(f["id"], f["name"], f["matter_id"], f["content_type"]) for f in files] == [
        (fid, "03-需求规格说明书.md", "mt_biren", "text/markdown")]
    loaded = await env.vault.get(A, fid)
    assert "第一阶段" in loaded.data.decode("utf-8")
    await _undo(env, res)
    assert await _files(env) == []


async def test_upload_requires_name_and_has_no_file_id() -> None:
    """新上传的 name 必填、没有 file_id 字段：缺名字入参校验失败。"""
    env = Env()
    res = await env.upload()
    assert not res.ok and "name" in (res.reason or "")
    fields = {f.name for f in next(f for f in env.bus.forms("zh")
                                   if f.command == "vault.upload_file").fields}
    assert fields == {"file", "name", "matter_id", "folder"}


async def test_document_and_move_folder_validation_and_undo() -> None:
    """文档支持相对文件夹路径，拒绝越界路径（..），移动文件夹可撤回还原。"""
    env = Env()
    res = await env.bus.dispatch(A, "vault.create_document", {
        "name": "03-需求规格",
        "content": "# 03-需求规格\n",
        "matter_id": "mt_biren",
        "folder": "/第一阶段/交付物/",
    })
    assert res.ok
    fid = res.data["file_id"]
    assert res.data["folder"] == "第一阶段/交付物"

    with pytest.raises(InvalidRequestError):
        await env.bus.dispatch(A, "vault.create_document", {
            "name": "非法", "content": "", "folder": "../secret",
        })

    moved = await env.bus.dispatch(A, "vault.move_file", {
        "file_id": fid, "matter_id": "mt_biren", "folder": "第二阶段",
    })
    assert moved.ok and moved.data["folder"] == "第二阶段"
    files = await _files(env)
    assert files[0]["folder"] == "第二阶段"

    await _undo(env, moved)
    files_after = await _files(env)
    assert files_after[0]["folder"] == "第一阶段/交付物"


async def test_replace_keeps_name_and_undo_restores() -> None:
    """替换不给名字沿用旧名；撤回把内容还原成原来的当前版。"""
    env = Env()
    fid = (await env.upload(name="a.txt")).data["file_id"]
    ref = await env.storage.blobs.put(A, "uploads/upl_2", b"second!",
                                      content_type="text/plain", label=OWNER_LABEL)
    res = await env.bus.dispatch(A, "vault.replace_file", {"file_id": fid, "file": ref})
    assert res.ok
    assert [(f["name"], f["version"]) for f in await _files(env)] == [("a.txt", 2)]
    await _undo(env, res)
    assert (await env.vault.get(A, fid)).data == b"hello"
    with pytest.raises(NotFound):
        await env.storage.blobs.get(A, ref)


@pytest.mark.parametrize("key", ["exports/own_a.zip", "vault/file_x/1-y", "uploads/../vault/x"])
async def test_upload_and_replace_refuse_non_upload_blobs(key: str) -> None:
    """上传与替换只收 uploads/ 下的 blob：别的 key 一律拒绝，也不删那份 blob。"""
    env = Env()
    fid = (await env.upload(name="a.txt")).data["file_id"]
    other = await env.storage.blobs.put(A, key, b"not mine", content_type="text/plain",
                                        label=OWNER_LABEL)
    for command, payload in (("vault.upload_file", {"file": other, "name": "b.txt"}),
                             ("vault.replace_file", {"file_id": fid, "file": other})):
        with pytest.raises(InvalidRequestError):
            await env.bus.dispatch(A, command, payload)
    assert await env.storage.blobs.get(A, other) == b"not mine"
    assert [(f["name"], f["version"]) for f in await _files(env)] == [("a.txt", 1)]


async def test_external_replace_denied_but_new_upload_allowed() -> None:
    """含外部内容：替换已有文件（modify）被闸门拒，新上传（create）放行并标 external。"""
    env = Env()
    fid = (await env.upload(name="a.txt")).data["file_id"]
    ref = await env.storage.blobs.put(A, "uploads/upl_e", b"x", content_type="text/plain",
                                      label=EXTERNAL_LABEL)
    denied = await env.bus.dispatch(A, "vault.replace_file", {"file_id": fid, "file": ref},
                                    labels=[EXTERNAL_LABEL])
    assert not denied.ok and denied.decision_id is not None
    assert (await env.vault.get(A, fid)).ref.version == 1
    ok = await env.bus.dispatch(A, "vault.upload_file", {"file": ref, "name": "e.txt"},
                                labels=[EXTERNAL_LABEL])
    assert ok.ok
    assert (await env.vault.info(A, ok.data["file_id"])).label.trust == "external"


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
    ref2 = await env.storage.blobs.put(A, "uploads/upl_2", b"v2", content_type="text/plain",
                                       label=OWNER_LABEL)
    await env.bus.dispatch(A, "vault.replace_file", {"file_id": fid, "file": ref2})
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


async def test_files_and_versions_expose_timestamps_actor_and_label() -> None:
    """vault.files 与 vault.versions 交回创建/更新时间、来源操作者与安全标签；加版本后创建时间保持首版不变。"""
    env = Env()
    res = await env.upload(name="notes.md", matter_id="m1")
    fid = res.data["file_id"]
    first_files = await _files(env)
    assert len(first_files) == 1
    f1 = first_files[0]
    assert f1["created_at"] is not None
    assert f1["updated_at"] == f1["created_at"]
    assert f1["created_by"] == "owner"
    assert f1["updated_by"] == "owner"
    assert f1["label"] == {"trust": "owner", "sensitivity": "normal"}

    await env.clock.advance(3600)
    ref2 = await env.storage.blobs.put(A, "uploads/upl_v2", b"# v2",
                                       content_type="text/markdown", label=OWNER_LABEL)
    rep = await env.bus.dispatch(A, "vault.replace_file", {"file_id": fid, "file": ref2})
    assert rep.ok

    f2 = (await _files(env))[0]
    assert f2["created_at"] == f1["created_at"]
    assert f2["updated_at"] != f1["created_at"]
    assert f2["created_by"] == "owner"
    assert f2["updated_by"] == "owner"

    v_out = await env.bus.query(A, "vault.versions", {"file_id": fid})
    vers = v_out["versions"]
    assert len(vers) == 2
    assert vers[0]["created_at"] == f1["created_at"]
    assert vers[1]["created_at"] == f2["updated_at"]
    assert [v["by"] for v in vers] == ["owner", "owner"]


async def _versions(env: Env, fid: str) -> list[Any]:
    """读文件文档里的版本链（含 blob key）。"""
    from server.contexts.vault.adapters.documents import VaultDocuments

    found = await VaultDocuments().file(env.storage.documents, A, fid)
    assert found is not None
    return list(found[0].versions)
