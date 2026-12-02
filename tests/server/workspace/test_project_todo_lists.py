"""项目待办清单在内存和 PostgreSQL 上共用原生记录。"""

from __future__ import annotations

from dataclasses import replace

import pytest

from server.kernel.errors import ConflictError, InvalidRequestError, NotFoundError

from .test_contract import env  # noqa: F401 — 复用双后端工作台夹具


async def test_project_todo_list_tracks_live_todos(env):  # noqa: F811 — pytest 夹具注入
    """事项更名、待办完成、转移和回收都由清单读取原记录反映。"""
    service, who, _, _ = env
    views = service.project_todo_lists
    file = await service.upload(who, "方案", b"notes", "text/plain", "view-file")
    project = await service.create(who, "matter", {"title": "采购项目"}, "view-matter")
    other_project = await service.create(who, "matter", {"title": "销售项目"}, "view-other")
    task = await service.create(who, "todo", {
        "title": "核实报价", "matter_id": project["id"],
    }, "view-todo")
    transferred = await service.create(who, "todo", {
        "title": "补充回执", "matter_id": other_project["id"],
    }, "view-transfer")
    file_id, matter_id = file["id"], project["id"]

    assert await views.list(who, file_id) == []
    await views.set(who, file_id, matter_id, file["version"], attached=True)
    assert await views.list(who, file_id) == [{
        "matter_id": matter_id, "title": "采购项目", "available": True, "todos": [task],
    }]
    done = await service.update(who, task["id"], {"status": "done"}, task["version"])
    assert (await views.list(who, file_id))[0]["todos"] == [done]
    reopened = await service.update(who, task["id"], {"status": "open"}, done["version"])
    assert (await views.list(who, file_id))[0]["todos"] == [reopened]

    await service.update(who, project["id"], {"title": "采购进展"}, project["version"])
    await service.update(who, transferred["id"], {"matter_id": matter_id}, transferred["version"])
    projection = (await views.list(who, file_id))[0]
    assert projection["title"] == "采购进展"
    assert projection["todos"] == await service.list(who, kind="todo")
    recycled = await service.trash(who, task["id"], reopened["version"])
    assert [item["id"] for item in (await views.list(who, file_id))[0]["todos"]] == [transferred["id"]]
    restored = await service.restore(who, task["id"], recycled["version"])
    assert restored in (await views.list(who, file_id))[0]["todos"]


async def test_project_todo_list_metadata_survives_body_and_tree_changes(env):  # noqa: F811 — pytest 夹具注入
    """清单通过文件版本设置，改正文、移动或回收项目不触碰其他记录。"""
    service, who, _, _ = env
    views = service.project_todo_lists
    file = await service.upload(who, "计划", b"initial", "text/plain", "view-file")
    folder = await service.create(who, "folder", {"name": "工作"}, "view-folder")
    first = await service.create(who, "matter", {"title": "采购"}, "view-first")
    second = await service.create(who, "matter", {"title": "报价"}, "view-second")
    other = replace(who, user_id="usr_b", role="tenant_admin")
    foreign = await service.create(other, "matter", {"title": "他人的事项"}, "view-foreign")
    file_id, first_id, second_id = file["id"], first["id"], second["id"]

    with pytest.raises(NotFoundError):
        await views.list(other, file_id)
    with pytest.raises(NotFoundError):
        await views.set(who, file_id, foreign["id"], file["version"], attached=True)
    with pytest.raises(InvalidRequestError):
        await service.update(who, file_id, {"todo_list_matter_ids": [first_id]}, file["version"])
    attached = await views.set(who, file_id, first_id, file["version"], attached=True)
    assert attached["version"] == file["version"] + 1
    assert attached["data"]["current_revision"] == file["data"]["current_revision"]
    assert await views.set(who, file_id, first_id, file["version"], attached=True) == attached
    with pytest.raises(ConflictError):
        await views.set(who, file_id, second_id, file["version"], attached=True)

    attached = await views.set(who, file_id, second_id, attached["version"], attached=True)
    changed = await service.replace_content(who, file_id, b"later", "text/plain", attached["version"], "view-edit")
    moved = await service.move_file(who, file_id, changed["version"], parent_id=folder["id"])
    latest = moved["item"]
    assert latest["data"]["todo_list_matter_ids"] == [first_id, second_id]
    assert (await service.download(who, file_id))[0] == b"later"
    assert [view["matter_id"] for view in await views.list(who, file_id)] == [first_id, second_id]

    await service.trash(who, second_id, second["version"])
    assert (await views.list(who, file_id))[1] == {
        "matter_id": second_id, "title": "报价", "available": False, "todos": [],
    }
    detached = await views.set(who, file_id, second_id, latest["version"], attached=False)
    assert await views.set(who, file_id, second_id, latest["version"], attached=False) == detached
    with pytest.raises(ConflictError):
        await views.set(who, file_id, second_id, detached["version"], attached=True)
    emptied = await views.set(who, file_id, first_id, detached["version"], attached=False)
    assert "todo_list_matter_ids" not in emptied["data"]
    assert await views.list(who, file_id) == []
