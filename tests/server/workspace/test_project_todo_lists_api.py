"""项目待办内嵌的 HTTP 作用域和原生状态同步。"""

from __future__ import annotations

from .test_api import api as api
from .test_api import headers


async def create_record(api, kind, data, *, user="usr_a"):
    """通过本人入口创建测试事项或待办。"""
    response = await api.client.post(
        "/v1/workspace/items",
        json={"kind": kind, "data": data, "request_id": f"project-list-{user}-{data['title']}"},
        headers=headers(api, user),
    )
    assert response.is_success, response.text
    return response.json()


async def upload_file(api):
    """用已有正文验证清单操作独立于正文版本。"""
    response = await api.client.post(
        "/v1/workspace/files", params={"name": "项目说明", "request_id": "project-list-file"},
        headers={**headers(api), "Content-Type": "text/plain"}, content=b"project note",
    )
    assert response.is_success, response.text
    return response.json()


async def test_http_project_todo_list_reads_and_updates_the_original_items(api):
    """文件内清单读出项目待办的当前状态，移除清单也保留原待办。"""
    client, auth = api.client, headers(api)
    file = await upload_file(api)
    file_path = f"/v1/workspace/files/{file['id']}"
    path = file_path + "/todo-lists"
    matter = await create_record(api, "matter", {"title": "投标准备"})
    todo = await create_record(api, "todo", {"title": "确认报价", "matter_id": matter["id"]})
    unrelated = await create_record(api, "todo", {"title": "整理收件箱"})
    mount_path = f"{path}/{matter['id']}"

    assert "todo_list_matter_ids" not in file["data"]
    assert (await client.get(path, headers=auth)).json() == {"items": []}
    mounted = await client.put(mount_path, params={"version": file["version"]}, headers=auth)
    assert mounted.is_success, mounted.text
    attached = mounted.json()
    assert attached["version"] == file["version"] + 1
    assert attached["data"] == {**file["data"], "todo_list_matter_ids": [matter["id"]]}
    expected = {"matter_id": matter["id"], "title": "投标准备", "available": True, "todos": [todo]}
    assert (await client.get(path, headers=auth)).json() == {"items": [expected]}

    status_update = await client.patch(
        f"/v1/workspace/items/{todo['id']}",
        json={"data": {"status": "done"}, "version": todo["version"]}, headers=auth,
    )
    assert status_update.is_success, status_update.text
    completed = status_update.json()
    assert completed["id"] == todo["id"] and completed["data"]["status"] == "done"
    assert (await client.get(path, headers=auth)).json() == {"items": [{**expected, "todos": [completed]}]}
    mine = (await client.get("/v1/workspace/items", params={"kind": "todo"}, headers=auth)).json()
    assert {item["id"]: item for item in mine["items"]} == {todo["id"]: completed, unrelated["id"]: unrelated}

    removed = await client.delete(mount_path, params={"version": attached["version"]}, headers=auth)
    assert removed.is_success, removed.text
    assert removed.json()["data"] == file["data"]
    assert (await client.get(path, headers=auth)).json() == {"items": []}
    assert (await client.get(file_path + "/content", headers=auth)).content == b"project note"
    assert (await client.get(f"/v1/workspace/items/{todo['id']}", headers=auth)).json() == completed


async def test_http_project_todo_list_enforces_csrf_versions_and_owner_scope(api):
    """条目只可通过本人专用入口修改，失去响应的重试不会产生清单副本。"""
    client, auth = api.client, headers(api)
    file = await upload_file(api)
    path = f"/v1/workspace/files/{file['id']}/todo-lists"
    matter = await create_record(api, "matter", {"title": "本人项目"})
    foreign = await create_record(api, "matter", {"title": "他人项目"}, user="usr_b")
    mount_path = f"{path}/{matter['id']}"
    original_version = {"version": file["version"]}

    assert (await client.get(path, headers=headers(api, "usr_b"))).status_code == 404
    assert (await client.put(mount_path, params=original_version, headers=headers(api, "usr_b"))).status_code == 404
    assert (await client.put(mount_path, params=original_version, headers=api.users["usr_a"])).status_code == 403
    assert (await client.put(f"{path}/{foreign['id']}", params=original_version, headers=auth)).status_code == 404
    assert (await client.put(f"{path}/{file['id']}", params=original_version, headers=auth)).status_code == 404
    forged = await client.patch(
        f"/v1/workspace/items/{file['id']}",
        json={**original_version, "data": {"todo_list_matter_ids": [foreign["id"]]}}, headers=auth,
    )
    assert forged.status_code == 400, forged.text

    saved = await client.put(mount_path, params=original_version, headers=auth)
    assert saved.is_success, saved.text
    assert (await client.put(mount_path, params=original_version, headers=auth)).json() == saved.json()
    assert (await client.delete(mount_path, params=original_version, headers=auth)).status_code == 409
    current_version = {"version": saved.json()["version"]}
    assert (await client.delete(mount_path, params=current_version, headers=headers(api, "usr_b"))).status_code == 404
    removed = await client.delete(mount_path, params=current_version, headers=auth)
    assert removed.is_success, removed.text
    assert (await client.delete(mount_path, params=current_version, headers=auth)).json() == removed.json()
