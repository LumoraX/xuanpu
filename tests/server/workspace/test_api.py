"""工作台 HTTP 权限、严格请求和安全下载。"""

from __future__ import annotations

import json
import time
from types import SimpleNamespace

import httpx
import pytest

from server.api import create_app
from server.composition import Composer
from server.kernel.config_sections import V1Config
from server.kernel.config_sections.memory import MemorySection
from server.kernel.owner.identity import LoginSession, UserRecord
from server.kernel.owner.identity.config import IdentityConfig
from server.kernel.owner.identity.cookies import login_cookie_name, new_login_token
from server.kernel.owner.identity.service import IdentitySettings
from server.kernel.storage.controlplane import InMemoryControlPlane


@pytest.fixture
async def api(world_opener, local_sandboxes):
    """真实浏览器认证与两名员工身份。"""
    settings = IdentitySettings.from_config("https://xuanpu.example.com", IdentityConfig())
    world = await world_opener(
        store=InMemoryControlPlane(), sandboxes=local_sandboxes(), identity_settings=settings
    )
    await world.platform.reminders.close()
    users = {}
    for user_id in ("usr_a", "usr_b"):
        await world.platform.identity.store.create_user(
            UserRecord(
                tenant_id="acme", user_id=user_id, display_name=user_id, created_at=time.time()
            )
        )
        token, hashed = new_login_token()
        now = time.time()
        await world.platform.identity.store.create_login_session(
            LoginSession(
                token_hash=hashed,
                tenant_id="acme",
                user_id=user_id,
                created_at=now,
                expires_at=now + 3600,
                last_seen_at=now,
            )
        )
        users[user_id] = {"Cookie": f"{login_cookie_name(settings.cookie_secure)}={token}"}
    # 文件与人物的关联用例要建人物：旧人物接口 /v1/people 默认关（v1.memory.people_enabled），这里打开
    app = create_app(
        world.platform, composer=Composer(V1Config(enabled=False, memory=MemorySection(people_enabled=True)))
    )
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="https://xuanpu.example.com"
    ) as client:
        try:
            yield SimpleNamespace(world=world, client=client, users=users, app=app)
        finally:
            await world.platform.close()


def headers(api, user="usr_a"):
    """实际同源 CSRF 标识。"""
    return {**api.users[user], "X-Requested-By": "xuanpu", "Origin": "https://xuanpu.example.com"}


async def test_http_crud_owner_and_machine_isolation(api):
    """真实路由拒绝机器身份、CSRF和员工越权。"""
    client = api.client
    body = {"kind": "todo", "data": {"title": "任务"}, "request_id": "one"}
    assert (
        await client.post("/v1/workspace/items", json=body, headers=api.users["usr_a"])
    ).status_code == 403
    created = await client.post("/v1/workspace/items", json=body, headers=headers(api))
    assert created.status_code == 200, created.text
    item = created.json()
    assert (await client.get("/v1/workspace/items", headers=api.users["usr_b"])).json() == {
        "items": []
    }
    assert (
        await client.get(f"/v1/workspace/items/{item['id']}", headers=api.users["usr_b"])
    ).status_code == 404
    assert (
        await client.get(
            "/v1/workspace/settings", headers={"Authorization": f"Bearer {api.world.admin_key}"}
        )
    ).status_code == 403
    assert (
        await client.post(
            "/v1/workspace/items", json={**body, "user_id": "usr_b"}, headers=headers(api)
        )
    ).status_code == 400
    assert (
        await client.delete(f"/v1/workspace/items/{item['id']}?version=1", headers=headers(api))
    ).json()["trashed_at"] is not None
    assert (
        await client.post(
            f"/v1/workspace/items/{item['id']}/restore?version=2", headers=headers(api)
        )
    ).json()["version"] == 3


async def test_http_item_patch_merges_and_put_alias(api):
    """PATCH 只改带上的字段并检查版本；旧的 PUT 入口行为相同；越权与无 CSRF 被拒。"""
    client = api.client
    body = {"kind": "todo", "data": {"title": "回电话"}, "request_id": "patch"}
    item = (await client.post("/v1/workspace/items", json=body, headers=headers(api))).json()
    path = f"/v1/workspace/items/{item['id']}"
    change = {"data": {"status": "done"}, "version": item["version"]}
    assert (await client.patch(path, json=change, headers=api.users["usr_a"])).status_code == 403
    assert (await client.patch(path, json=change, headers=headers(api, "usr_b"))).status_code == 404
    done = await client.patch(path, json=change, headers=headers(api))
    assert done.status_code == 200, done.text
    assert done.json()["data"]["title"] == "回电话"
    assert done.json()["data"]["status"] == "done"
    assert (await client.patch(path, json=change, headers=headers(api))).status_code == 409
    reopened = await client.put(
        path, json={"data": {"status": "open"}, "version": done.json()["version"]}, headers=headers(api)
    )
    assert reopened.status_code == 200, reopened.text
    assert reopened.json()["data"] == {**done.json()["data"], "status": "open"}


async def test_http_file_todo_is_native_and_tracks_immutable_source(api):
    """文件录入与个人待办是同一记录，重试复用原始正文版本。"""
    client = api.client
    auth = headers(api)
    upload = await client.post(
        "/v1/workspace/files", params={"name": "会谈", "request_id": "file-todo-source"},
        content=b"meeting", headers={**auth, "Content-Type": "text/plain"},
    )
    assert upload.is_success, upload.text
    file_id = upload.json()["id"]
    matter = await client.post("/v1/workspace/items", json={
        "kind": "matter", "data": {"title": "采购"}, "request_id": "file-todo-matter",
    }, headers=auth)
    person = await client.post("/v1/people", json={
        "profile": {"name": "王总"}, "request_id": "file-todo-person",
    }, headers=auth)
    other_auth = headers(api, "usr_b")
    other_person = await client.post("/v1/people", json={
        "profile": {"name": "王总"}, "request_id": "file-todo-person",
    }, headers=other_auth)
    other_matter = await client.post("/v1/workspace/items", json={
        "kind": "matter", "data": {"title": "采购"}, "request_id": "file-todo-matter",
    }, headers=other_auth)
    for linked in (matter, person, other_person, other_matter):
        assert linked.is_success, linked.text
    path = f"/v1/workspace/files/{file_id}/todos"
    draft = {
        "title": "确认报价", "description": "查上次对话", "request_id": "file-todo-entry",
        "matter_id": matter.json()["id"], "person_ids": [person.json()["id"]],
        "start_at": 1700000000, "due_at": 1700000100, "source_revision": 1,
    }
    assert (await client.post(path, json=draft, headers=api.users["usr_a"])).status_code == 403
    assert (await client.post(path, json=draft, headers=other_auth)).status_code == 404
    assert (await client.get(path, headers=other_auth)).status_code == 404
    for changed in ({"start_at": 1700000200}, {"person_ids": [other_person.json()["id"]]}):
        assert (await client.post(path, json={**draft, **changed}, headers=auth)).status_code == 400
    assert (await client.post(path, json={
        **draft, "matter_id": other_matter.json()["id"],
    }, headers=auth)).status_code == 404
    assert (await client.get(path, headers=auth)).json() == {"items": []}

    saved = await client.post(path, json=draft, headers=auth)
    assert saved.is_success, saved.text
    todo = saved.json()
    assert todo["kind"] == "todo"
    assert todo["data"] == {
        **{key: value for key, value in draft.items() if key not in ("request_id", "source_revision")},
        "status": "open", "source_file_id": file_id, "source_file_revision": 1,
    }
    assert (await client.get("/v1/workspace/items?kind=todo", headers=auth)).json() == {"items": [todo]}
    assert (await client.get(path, headers=auth)).json() == {"items": [todo]}
    conflicting = await client.post(path, json={**draft, "title": "确认交货"}, headers=auth)
    assert conflicting.status_code == 409, conflicting.text
    changed_file = await client.put(
        f"/v1/workspace/files/{file_id}/content",
        params={"version": 1, "request_id": "file-todo-source-update"}, content=b"updated",
        headers={**auth, "Content-Type": "text/plain"},
    )
    assert changed_file.is_success, changed_file.text
    assert (await client.post(path, json=draft, headers=auth)).json() == todo
    stale = await client.post(path, json={**draft, "request_id": "file-todo-stale"}, headers=auth)
    assert stale.status_code == 409, stale.text

    todo_path = f"/v1/workspace/items/{todo['id']}"
    update = {"data": {"status": "done"}, "version": todo["version"]}
    done = await client.patch(todo_path, json=update, headers=auth)
    assert done.is_success, done.text
    assert done.json()["data"] == {**todo["data"], "status": "done"}
    assert (await client.get(path, headers=auth)).json() == {"items": [done.json()]}
    forged = await client.patch(todo_path, json={
        "data": {"source_file_revision": 2}, "version": done.json()["version"],
    }, headers=auth)
    assert forged.status_code == 400, forged.text
    forged_create = await client.post("/v1/workspace/items", json={
        "kind": "todo", "data": todo["data"], "request_id": "file-todo-forge",
    }, headers=auth)
    assert forged_create.status_code == 400, forged_create.text
    trashed = await client.delete(todo_path, params={"version": done.json()["version"]}, headers=auth)
    assert trashed.is_success, trashed.text
    assert (await client.get(path, headers=auth)).json() == {"items": []}


async def test_http_file_todo_source_anchor_is_specific_and_immutable(api):
    """待办附上服务器从原始版本提取的范围，保留浏览器坐标、幂等和员工隔离。"""
    client, auth = api.client, headers(api)
    content = "\ufeff开头🙂\r\n核对报价🙂\r下段".encode()
    upload = await client.post(
        "/v1/workspace/files", params={"name": "会谈", "request_id": "source-anchor-upload"},
        content=content, headers={**auth, "Content-Type": "text/plain"},
    )
    assert upload.is_success, upload.text
    file_path = f"/v1/workspace/files/{upload.json()['id']}"
    path = file_path + "/todos"
    anchor = {"start": 5, "end": 11}
    draft = {"title": "核对", "request_id": "source-anchor", "source_revision": 1, "source_anchor": anchor}
    other = headers(api, "usr_b")
    assert (await client.post(path, json=draft, headers=other)).status_code == 404
    for invalid in (
        {"source_revision": None}, {"source_anchor": {"start": 2, "end": 3}},
        {"source_anchor": {"start": 0, "end": 2001}}, {"source_anchor": {"start": 12, "end": 99}},
        {"source_anchor": {"start": 5, "end": 5}}, {"source_anchor": {**anchor, "quote": "伪造原文"}},
    ):
        result = await client.post(path, json={**draft, **invalid}, headers=auth)
        assert result.status_code == 400, result.text
    assert (await client.get(path, headers=auth)).json() == {"items": []}

    created = await client.post(path, json=draft, headers=auth)
    assert created.is_success, created.text
    todo = created.json()
    assert todo["data"]["source_anchor"] == {**anchor, "quote": "核对报价🙂", "origin_unique": True}
    assert todo["data"]["source_file_revision"] == 1
    assert (await client.get(file_path + "/content?revision=1", headers=other)).status_code == 404
    change = await client.put(
        file_path + "/content", params={"version": 1, "request_id": "source-anchor-update"},
        content=b"edited", headers={**auth, "Content-Type": "text/plain"},
    )
    assert change.is_success, change.text
    assert (await client.get(file_path + "/content?revision=1", headers=auth)).content == content
    assert (await client.post(path, json=draft, headers=auth)).json() == todo
    changed_anchor = {**draft, "source_anchor": {"start": 0, "end": 2}}
    assert (await client.post(path, json=changed_anchor, headers=auth)).status_code == 409
    assert (await client.post(path, json={**draft, "request_id": "source-anchor-stale"}, headers=auth)).status_code == 409
    patch = await client.patch(f"/v1/workspace/items/{todo['id']}", headers=auth, json={
        "data": {"source_anchor": {**anchor, "quote": "伪造原文"}}, "version": todo["version"],
    })
    assert patch.status_code == 400, patch.text
    assert (await client.get(path, headers=auth)).json() == {"items": [todo]}


def reference_headers(api, references, user="usr_a"):
    """发送实际编辑器的纯文本正文和引用请求头。"""
    return {
        **headers(api, user),
        "Content-Type": "text/plain;charset=UTF-8",
        "X-Workspace-References": json.dumps(references),
    }


async def test_http_file_reference_targets_are_typed_and_scoped(api):
    """引用保存明确类型和标识，其他员工的资料无法伪造为本人的引用。"""
    client = api.client
    body = "🙂@报价 @王总 @采购 @鼎天司 @回电".encode()
    file = await client.post(
        "/v1/workspace/files", content=b"source", headers=headers(api),
        params={"name": "报价", "request_id": "reference-target-file"},
    )
    assert file.is_success, file.text
    references = [{"kind": "file", "id": file.json()["id"], "start": 2, "end": 5}]
    targets = (
        ("person", "/v1/people", {"profile": {"name": "王总"}}, 6, 9),
        ("matter", "/v1/workspace/items", {"kind": "matter", "data": {"title": "采购"}}, 10, 13),
        ("organization", "/v1/people/orgs", {"profile": {"name": "鼎天司"}}, 14, 18),
        ("todo", "/v1/workspace/items", {"kind": "todo", "data": {"title": "回电", "status": "done"}}, 19, 22),
    )
    for kind, endpoint, data, start, end in targets:
        target = await client.post(
            endpoint, json={**data, "request_id": f"target-{kind}"}, headers=headers(api),
        )
        assert target.is_success, target.text
        references.append({"kind": kind, "id": target.json()["id"], "start": start, "end": end})
    for reference in references:
        kind = reference["kind"]
        unauthorized = await client.post(
            "/v1/workspace/files", content=body,
            params={"name": f"引用-{kind}", "request_id": f"foreign-{kind}"},
            headers=reference_headers(api, [reference], "usr_b"),
        )
        assert unauthorized.status_code == 400, unauthorized.text
    assert (await client.get("/v1/workspace/items", headers=headers(api, "usr_b"))).json()["items"] == []
    mislabeled = {**references[-1], "id": references[2]["id"]}
    wrong_kind = await client.post(
        "/v1/workspace/files", content=body,
        params={"name": "错误类型", "request_id": "wrong-todo-kind"},
        headers=reference_headers(api, [mislabeled]),
    )
    assert wrong_kind.status_code == 400, wrong_kind.text

    created = await client.post(
        "/v1/workspace/files", content=body, params={"name": "记录", "request_id": "record-refs"},
        headers=reference_headers(api, list(reversed(references))),
    )
    assert created.is_success, created.text
    item = created.json()
    assert item["data"]["references"] == references
    item_path = f"/v1/workspace/items/{item['id']}"
    forged = await client.patch(
        item_path, json={"data": {"references": []}, "version": item["version"]}, headers=headers(api),
    )
    assert forged.status_code == 400, forged.text
    renamed = await client.patch(
        item_path, json={"data": {"name": "记录新名"}, "version": item["version"]}, headers=headers(api),
    )
    assert renamed.json()["data"]["references"] == references


@pytest.mark.parametrize(
    "patch", [{"start": 1}, {"start": 0}, {"end": 8}, {"end": 9}, {"end": 2}, {"start": True}],
)
async def test_http_invalid_file_reference_span_does_not_write(api, patch):
    """跨行、字符中点、越界、空区间和错误类型不会产生新版本。"""
    client = api.client
    created = await client.post(
        "/v1/workspace/files", content=b"original", headers=headers(api),
        params={"name": "原件", "request_id": "valid-original"},
    )
    assert created.is_success, created.text
    item = created.json()
    path = f"/v1/workspace/files/{item['id']}"
    reference = {"kind": "file", "id": item["id"], "start": 2, "end": 5, **patch}
    invalid = await client.put(
        f"{path}/content", content="🙂@正文\n另行".encode(),
        params={"name": "新名字", "version": item["version"], "request_id": "invalid-span"},
        headers=reference_headers(api, [reference]),
    )
    assert invalid.status_code == 400, invalid.text
    assert (await client.get(f"{path}/content", headers=headers(api))).content == b"original"
    assert (await client.get(f"/v1/workspace/items/{item['id']}", headers=headers(api))).json() == item


async def test_http_file_move_uses_version_and_owner_scope(api):
    """拖动接口校验写入身份与版本，并返回持久化的同级顺序。"""
    client = api.client
    created = []
    for name in ("Alpha", "Beta", "Gamma"):
        response = await client.post(
            "/v1/workspace/items",
            json={"kind": "folder", "data": {"name": name}, "request_id": f"drag-{name}"},
            headers=headers(api),
        )
        assert response.status_code == 200, response.text
        created.append(response.json())
    alpha, beta, gamma = created
    route = f"/v1/workspace/items/{gamma['id']}/move"
    body = {"version": gamma["version"], "parent_id": None, "before_id": alpha["id"]}
    assert (await client.post(route, json=body, headers=api.users["usr_a"])).status_code == 403
    assert (await client.post(route, json=body, headers=headers(api, "usr_b"))).status_code == 404
    ordered = await client.post(route, json=body, headers=headers(api))
    assert ordered.status_code == 200, ordered.text
    result = ordered.json()
    assert [item["id"] for item in result["siblings"]] == [gamma["id"], alpha["id"], beta["id"]]
    assert result["item"] == result["siblings"][0]
    assert [item["file_order"] for item in result["siblings"]] == [1, 2, 3]
    assert (await client.post(route, json=body, headers=headers(api))).status_code == 409
    visible = await client.get(f"/v1/workspace/items/{beta['id']}", headers=api.users["usr_a"])
    assert visible.json()["version"] == beta["version"]
    assert visible.json()["file_order"] == 3


async def test_http_upload_versions_and_safe_download(api):
    """上传正本、版本读回和浏览器强制附件响应。"""
    person = await api.client.post(
        "/v1/people",
        json={"request_id": "upload-person", "profile": {"name": "赵总"}},
        headers=headers(api),
    )
    assert person.status_code == 201, person.text
    person_id = person.json()["id"]
    created = await api.client.post(
        "/v1/workspace/files",
        params={"name": "报告.html", "request_id": "upload"},
        content=b"<script>alert(1)</script>",
        headers={**headers(api), "Content-Type": "text/html"},
    )
    assert created.status_code == 200, created.text
    item = created.json()
    downloaded = await api.client.get(
        f"/v1/workspace/files/{item['id']}/content", headers=api.users["usr_a"]
    )
    assert downloaded.status_code == 200 and downloaded.content == b"<script>alert(1)</script>"
    assert downloaded.headers["content-disposition"].startswith("attachment;")
    assert downloaded.headers["x-content-type-options"] == "nosniff"
    assert downloaded.headers["cache-control"] == "private, no-store"
    assert (
        await api.client.get(
            f"/v1/workspace/files/{item['id']}/content", headers=api.users["usr_b"]
        )
    ).status_code == 404
    assert (
        await api.client.get(
            f"/v1/workspace/files/{item['id']}/versions", headers=api.users["usr_a"]
        )
    ).json()["items"][0]["revision"] == 1
    linked = await api.client.put(
        f"/v1/workspace/files/{item['id']}/people",
        json={"person_ids": [person_id], "version": item["version"]},
        headers={**headers(api), **api.users["usr_a"]},
    )
    assert linked.status_code == 200, linked.text
    assert linked.json()["data"]["person_ids"] == [person_id]
    foreign_person = await api.client.post(
        "/v1/people",
        json={"request_id": "foreign-upload-person", "profile": {"name": "外部人物"}},
        headers=headers(api, "usr_b"),
    )
    assert foreign_person.status_code == 201, foreign_person.text
    rejected = await api.client.put(
        f"/v1/workspace/files/{item['id']}/people",
        json={
            "person_ids": [foreign_person.json()["id"]],
            "version": linked.json()["version"],
        },
        headers=headers(api),
    )
    assert rejected.status_code == 400, rejected.text
    unchanged = await api.client.put(
        f"/v1/workspace/files/{item['id']}/content",
        params={"version": linked.json()["version"], "request_id": "md-v2"},
        content=b"# updated",
        headers={**headers(api), "Content-Type": "text/markdown"},
    )
    assert unchanged.status_code == 200
    assert unchanged.json()["data"]["person_ids"] == [person_id]
    assert (
        await api.client.post(
            "/v1/workspace/messages",
            json={"role": "assistant", "text": "injection"},
            headers=headers(api),
        )
    ).status_code in (404, 405)
    invalid = await api.client.post(
        "/v1/workspace/items",
        json={
            "kind": "event",
            "data": {"title": "x", "start_at": 5, "end_at": 4},
            "request_id": "bad",
        },
        headers=headers(api),
    )
    assert invalid.status_code == 400


async def test_http_save_content_and_name_atomically(api):
    """同一请求保存名称和正文，冲突不留部分更新，成功重试复用原版本。"""
    client = api.client
    file_headers = {**headers(api), "Content-Type": "text/plain"}
    original = await client.post(
        "/v1/workspace/files",
        params={"name": "未命名", "request_id": "original"},
        content=b"original",
        headers=file_headers,
    )
    assert original.status_code == 200, original.text
    item = original.json()
    sibling = await client.post(
        "/v1/workspace/files",
        params={"name": "已有文件", "request_id": "sibling"},
        content=b"sibling",
        headers=file_headers,
    )
    assert sibling.status_code == 200, sibling.text

    path = f"/v1/workspace/files/{item['id']}"
    params = {"version": item["version"], "request_id": "edit", "name": "已有文件"}
    collision = await client.put(path + "/content", params=params, content=b"draft", headers=file_headers)
    assert collision.status_code == 409, collision.text
    invalid = await client.put(
        path + "/content", params={**params, "name": "路径/文件"}, content=b"draft", headers=file_headers,
    )
    assert invalid.status_code == 400, invalid.text
    assert (await client.get(f"/v1/workspace/items/{item['id']}", headers=file_headers)).json() == item
    assert (await client.get(path + "/content", headers=file_headers)).content == b"original"

    params["name"] = "新名称"
    saved = await client.put(path + "/content", params=params, content=b"draft", headers=file_headers)
    assert saved.status_code == 200, saved.text
    updated = saved.json()
    assert updated["id"] == item["id"] and updated["version"] == item["version"] + 1
    assert updated["data"]["name"] == "新名称" and updated["data"]["current_revision"] == 2
    replay = await client.put(path + "/content", params=params, content=b"draft", headers=file_headers)
    assert replay.status_code == 200 and replay.json() == updated
    changed = await client.put(
        path + "/content", params={**params, "name": "另一个名称"}, content=b"draft", headers=file_headers,
    )
    assert changed.status_code == 409, changed.text
    assert (await client.get(path + "/content", headers=file_headers)).content == b"draft"
    assert (await client.get(path + "/content?revision=1", headers=file_headers)).content == b"original"
    versions = (await client.get(path + "/versions", headers=file_headers)).json()["items"]
    assert [version["revision"] for version in versions] == [1, 2]


async def test_http_upload_common_attachment_types(api):
    """PDF、Office 和图片附件均作为个人文件保存并可列出。"""
    attachments = (
        ("材料.pdf", "application/pdf"),
        ("方案.docx", "application/vnd.openxmlformats-officedocument.wordprocessingml.document"),
        ("演示.pptx", "application/vnd.openxmlformats-officedocument.presentationml.presentation"),
        ("现场.png", "image/png"),
    )
    for index, (name, mime) in enumerate(attachments):
        response = await api.client.post(
            "/v1/workspace/files",
            params={"name": name, "request_id": f"attachment-{index}"},
            content=b"attachment",
            headers={**headers(api), "Content-Type": mime},
        )
        assert response.status_code == 200, response.text
        assert response.json()["data"]["mime_type"] == mime
    listed = (await api.client.get("/v1/workspace/items?kind=file", headers=headers(api))).json()["items"]
    assert {item["data"]["name"] for item in listed} >= {name for name, _ in attachments}


async def test_history_before_cursor_http_bounds(api):
    """上界游标拒绝零值和数据库整数溢出。"""
    for value in ("0", "9223372036854775808", "nonsense"):
        response = await api.client.get(
            "/v1/workspace/messages", params={"before_id": value}, headers=api.users["usr_a"]
        )
        assert response.status_code == 400


async def test_integration_bridge_fixed_revision_and_identity(api):
    """桥仅开放已认证员工的固定版本，摘要或归属不符拒绝。"""
    import hashlib

    response = await api.client.get('/v1/integration-gateway/identity', headers=api.users['usr_a'])
    assert response.status_code == 200
    assert response.json() == {'tenant_id': 'acme', 'user_id': 'usr_a', 'active': True}
    machine = {'Authorization': f'Bearer {api.world.admin_key}'}
    assert (await api.client.get('/v1/integration-gateway/identity', headers=machine)).status_code == 403
    created = await api.client.post('/v1/workspace/files', params={'name': 'a.txt', 'request_id': 'bridge'},
                                    content=b'first', headers={**headers(api), 'Content-Type': 'text/plain'})
    item = created.json()
    await api.client.put(f"/v1/workspace/files/{item['id']}/content", params={'version': item['version'],
                         'request_id': 'bridge-update'}, content=b'second',
                         headers={**headers(api), 'Content-Type': 'text/plain'})
    path = f"/v1/integration-gateway/files/{item['id']}"
    params = {'revision': 1, 'sha256': hashlib.sha256(b'first').hexdigest()}
    result = await api.client.get(path, params=params, headers=api.users['usr_a'])
    assert result.status_code == 200 and result.content == b'first'
    assert (await api.client.get(path, params=params, headers=api.users['usr_b'])).status_code == 404
    assert (await api.client.get(path, headers=api.users['usr_a'])).status_code == 400
    params['sha256'] = '0' * 64
    assert (await api.client.get(path, params=params, headers=api.users['usr_a'])).status_code == 400


async def test_bridge_trusted_act_as_and_disabled_employee(api):
    """独立服务需显式代员工授权；员工停用即时拒绝读取。"""
    from server.platform import ROOT_PRINCIPAL

    key = await api.world.platform.issue_key(ROOT_PRINCIPAL, tenant_id='acme', name='finance',
                                             role='tenant_member', act_as_users=True)
    machine = {'Authorization': f'Bearer {key.key}'}
    employee = {**machine, 'X-Xuanpu-Act-As': 'usr_a'}
    path = '/v1/integration-gateway/identity'
    assert (await api.client.get(path, headers=machine)).status_code == 403
    assert (await api.client.get(path, headers=employee)).json()['user_id'] == 'usr_a'
    forged = {**machine, 'X-Xuanpu-Act-As': 'foreign-user'}
    assert (await api.client.get(path, headers=forged)).status_code == 403
    unauthorized = {'Authorization': f'Bearer {api.world.admin_key}', 'X-Xuanpu-Act-As': 'usr_a'}
    assert (await api.client.get(path, headers=unauthorized)).status_code == 403
    await api.world.platform.identity.disable_user('acme', 'usr_a', 'admin', ROOT_PRINCIPAL, keep_an_admin=False)
    assert (await api.client.get(path, headers=employee)).status_code == 403
    assert (await api.client.get(path, headers=api.users['usr_a'])).status_code == 401


async def test_bridge_files_reject_root_machine_foreign_tenant_and_disabled(api):
    """直接文件路由对四类未授权主体拒绝，管理员也不默认拥有员工文件。"""
    import hashlib

    from server.platform import ROOT_PRINCIPAL

    created = await api.client.post('/v1/workspace/files', params={'name': 'receipt.pdf', 'request_id': 'guards'},
        content=b'private-file', headers={**headers(api), 'Content-Type': 'application/pdf'})
    item = created.json()
    path = f"/v1/integration-gateway/files/{item['id']}"
    params = {'revision': 1, 'sha256': hashlib.sha256(b'private-file').hexdigest()}
    for token in (api.world.root_key, api.world.admin_key, api.world.member_key):
        assert (await api.client.get(path, params=params, headers={'Authorization': f'Bearer {token}'})).status_code == 403
    await api.world.platform.create_tenant(ROOT_PRINCIPAL, tenant_id='foreign', name='Foreign')
    await api.world.platform.identity.store.create_user(UserRecord(tenant_id='foreign', user_id='usr_foreign',
        display_name='foreign', created_at=time.time()))
    foreign_key = await api.world.platform.issue_key(ROOT_PRINCIPAL, tenant_id='foreign', name='foreign-service',
        role='tenant_member', act_as_users=True)
    foreign = {'Authorization': f'Bearer {foreign_key.key}', 'X-Xuanpu-Act-As': 'usr_foreign'}
    assert (await api.client.get(path, params=params, headers=foreign)).status_code == 404
    key = await api.world.platform.issue_key(ROOT_PRINCIPAL, tenant_id='acme', name='files-service',
        role='tenant_member', act_as_users=True)
    owner = {'Authorization': f'Bearer {key.key}', 'X-Xuanpu-Act-As': 'usr_a'}
    assert (await api.client.get(path, params=params, headers=owner)).status_code == 200
    await api.world.platform.identity.disable_user('acme', 'usr_a', 'admin', ROOT_PRINCIPAL, keep_an_admin=False)
    assert (await api.client.get(path, params=params, headers=owner)).status_code == 403
    assert (await api.client.get(path, params=params, headers=api.users['usr_a'])).status_code == 401


@pytest.fixture
async def finance_bridge_store():
    """只在显式独立测试库的随机 schema 中运行跨服务联调。"""
    import os
    from uuid import uuid4

    import asyncpg

    from finance.storage import FinanceStore

    dsn = os.environ.get('FINANCE_TEST_DSN')
    if not dsn:
        pytest.skip('跨服务联调须提供独立 FINANCE_TEST_DSN')
    schema = 'finance_bridge_test_' + uuid4().hex
    admin = await asyncpg.connect(dsn)
    actual_database = await admin.fetchval("SELECT current_database()")
    if not actual_database.startswith("finance_test"):
        await admin.close()
        pytest.fail("只允许 finance_test 开头的独立测试数据库")
    await admin.execute(f'CREATE SCHEMA "{schema}"')
    pool = await asyncpg.create_pool(dsn, min_size=1, max_size=4, server_settings={'search_path': schema})
    store = FinanceStore(pool)
    await store.migrate()
    try:
        yield store
    finally:
        await pool.close()
        await admin.execute(f'DROP SCHEMA "{schema}" CASCADE')
        await admin.close()


async def finance_bridge_client(api, store, objects):
    """连接真实平台身份文件桥和财务ASGI，JWT私钥只在租户保管库。"""
    import taifeng
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

    from finance.api import create_app as finance_app
    from finance.auth import FinanceAuthenticator
    from finance.gateway import PlatformGateway
    from finance.invoices.worker import FinanceWorker
    from server.kernel.config import CallContextConfig
    from server.kernel.connectors.connectors import ConnectorGate
    from server.kernel.connectors.http_api import HttpApiClient
    from server.kernel.gate.call_context import CallContextSigner
    from server.kernel.gate.gate_audit import ConnectorToolInfo
    from server.kernel.runtime.events import SubmissionIndex
    from server.platform import ROOT_PRINCIPAL
    from spec.manifest import HttpAuth
    from spec.openapi import Operation, Parameter

    key = Ed25519PrivateKey.generate()
    platform = api.world.platform
    await platform.vault.put('acme', 'context-key', key.private_bytes(serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8, serialization.NoEncryption()).decode(), actor='test')
    await platform.vault.put('acme', 'finance-service', 'test-service', actor='test')
    service_key = await platform.issue_key(ROOT_PRINCIPAL, tenant_id='acme', name='finance-bridge',
                                          role='tenant_member', act_as_users=True)
    gateway = PlatformGateway(api.client, tenant_tokens={'acme': service_key.key})
    auth = FinanceAuthenticator(service_token='test-service', issuer='platform', audience='finance',
        public_keys={'bridge': key.public_key().public_bytes(serialization.Encoding.PEM,
            serialization.PublicFormat.SubjectPublicKeyInfo).decode()}, store=store, gateway=gateway)
    worker = FinanceWorker(store, objects, gateway, synthetic=True)
    app = finance_app(store=store, auth=auth, worker=worker, start_worker=False)
    signer = CallContextSigner(config=CallContextConfig(issuer='platform', keyId='bridge',
        privateKeySecret='context-key', allowedAudiences={'https://finance.example': ['finance']}),
        store=platform.store, vault=platform.vault)
    client = HttpApiClient(base_url='https://finance.example', auth=HttpAuth(type='bearer', secret='finance-service'),
        tenant_id='acme', vault=platform.vault, timeout_seconds=5, transport=httpx.ASGITransport(app),
        context_signer=signer, context_audience='finance')
    operation = Operation('importInvoices', 'post', '/v1/finance/invoice-imports', '', parameters=(
        Parameter('Idempotency-Key', 'header', True, {}),), request_body={}, request_body_required=True)
    async def invoke(args):
        """保留真实HTTP客户端构造、签名和财务鉴权。"""
        return await client.call(operation, args)
    await api.world.publish()
    who = await platform.authenticate(service_key.key, act_as='usr_a')
    session = await platform.sessions.create(who, package='support-desk')
    submissions = SubmissionIndex()
    submissions.register('submission-bridge', session.session_id, 'forged')
    gate = ConnectorGate(invoke=invoke, info=ConnectorToolInfo('finance', 'http', 'importInvoices', 'write'),
        full_name='api__finance__importInvoices', tenant_id='acme', policy=taifeng.PermissionPolicy(default_mode='allow'),
        audit=platform.audit, submissions=submissions, timeout_seconds=10)
    context = taifeng.ToolContext(call_id='actual-import', cancel=taifeng.CancellationToken(), thread_id='trusted-thread',
                                 extras={'submission_id': 'submission-bridge'})
    return client, gate, context, worker


async def test_real_upload_signed_finance_and_worker_download(api, finance_bridge_store, tmp_path):
    """真实员工上传→平台签名→独立PG财务受理→worker经真实文件桥建立加密副本。"""
    import hashlib
    import json

    from finance.models import FinancePrincipal
    from finance.objects import EncryptedLocalObjects

    sample = b'''<Invoice xmlns="urn:xuanpu:finance:synthetic:v1"><Number>BRIDGE-001</Number><IssueDate>2026-10-21</IssueDate><SellerName>Seller</SellerName><SellerTaxId>SELLER</SellerTaxId><BuyerName>Buyer</BuyerName><BuyerTaxId>BUYER</BuyerTaxId><Currency>CNY</Currency><Amount>100.00</Amount><TaxAmount>6.00</TaxAmount><Total>106.00</Total><Lines><Line><Name>Service</Name><Quantity>1</Quantity><UnitPrice>100.00</UnitPrice><Amount>100.00</Amount><TaxRate>0.06</TaxRate><TaxAmount>6.00</TaxAmount></Line></Lines></Invoice>'''
    seen = []
    @api.app.middleware('http')
    async def record_bridge(request, call_next):
        """记录实际网关路由，仅观察，不替换鉴权或文件读取。"""
        if request.url.path.startswith('/v1/integration-gateway/'):
            seen.append((request.url.path, request.headers.get('X-Xuanpu-Act-As'), dict(request.query_params)))
        return await call_next(request)
    uploaded = await api.client.post('/v1/workspace/files', params={'name': 'invoice.xml', 'request_id': 'invoice-source'},
        content=sample, headers={**headers(api), 'Content-Type': 'application/xml'})
    assert uploaded.status_code == 200, uploaded.text
    file = {'file_id': uploaded.json()['id'], 'revision': 1, 'sha256': hashlib.sha256(sample).hexdigest()}
    store = finance_bridge_store
    await store.seed_company('acme', 'company-a', 'A', 'BUYER')
    await store.grant('acme', 'usr_a', 'company-a')
    objects = EncryptedLocalObjects(tmp_path / 'finance-originals', b'k' * 32)
    client, gate, context, worker = await finance_bridge_client(api, store, objects)
    try:
        result = await gate({'Idempotency-Key': 'actual-import', 'body': {'legal_entity_id': 'company-a', 'files': [file]}}, context)
        assert not result.is_error, result.output
        operation = json.loads(result.output.split('\n', 1)[1])
        assert await worker.run_once()
        persisted = await store.get_operation(FinancePrincipal('acme', 'usr_a'), operation['id'])
        assert persisted['summary']['parsed'] == 1, persisted
        receipts = await store.pool.fetch('SELECT object_key FROM finance_receipt')
        assert len(receipts) == 1 and await objects.get(receipts[0]['object_key']) == sample
        assert all(sample not in path.read_bytes() for path in (tmp_path / 'finance-originals').rglob('*.enc'))
        assert ('/v1/integration-gateway/files/' + file['file_id'], 'usr_a',
                {'revision': '1', 'sha256': file['sha256']}) in seen
        assert any(path == '/v1/integration-gateway/identity' and user == 'usr_a' for path, user, _ in seen)
    finally:
        await client.close()


async def test_http_stage_skin_settings_merge_and_bounds(api):
    """舞台皮肤的三个字段跟着本人走；只带部分字段保存时，别的字段（含旧客户端不认识的新字段）保持不变。"""
    client = api.client
    first = (await client.get("/v1/workspace/settings", headers=api.users["usr_a"])).json()
    assert first["stage_skin"] is None and first["stage_mode"] == "normal" and first["stage_prefs"] == {}
    saved = await client.put(
        "/v1/workspace/settings",
        json={"stage_skin": "builtin:control-center", "stage_mode": "dev", "stage_prefs": {"builtin:control-center": {"wall": {"normal": [["tasks", 1]]}}}, "version": first["version"]},
        headers=headers(api),
    )
    assert saved.status_code == 200, saved.text
    # 旧客户端（例如自主办理开关）只带自己的字段：舞台设置不能被默认值覆盖
    toggled = await client.put(
        "/v1/workspace/settings", json={"auto_execute_personal": False, "version": saved.json()["version"]}, headers=headers(api)
    )
    assert toggled.status_code == 200, toggled.text
    body = toggled.json()
    assert body["auto_execute_personal"] is False
    assert body["stage_skin"] == "builtin:control-center" and body["stage_mode"] == "dev"
    assert body["stage_prefs"]["builtin:control-center"]["wall"]["normal"] == [["tasks", 1]]
    assert body["assistant_name"] == first["assistant_name"]
    # 另一位员工看不到
    other = (await client.get("/v1/workspace/settings", headers=api.users["usr_b"])).json()
    assert other["stage_skin"] is None and other["stage_prefs"] == {}
    version = body["version"]
    for bad in (
        {"stage_mode": "god"},
        {"stage_skin": "a b"},
        {"stage_prefs": {"bad id!": {}}},
        {"stage_prefs": {"builtin:courtyard": {"blob": "x" * 5000}}},
        {"stage_prefs": {f"skin{i}": {} for i in range(33)}},
    ):
        resp = await client.put("/v1/workspace/settings", json={**bad, "version": version}, headers=headers(api))
        assert resp.status_code == 400, (bad, resp.text)
