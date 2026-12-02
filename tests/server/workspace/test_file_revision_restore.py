"""校验历史正文恢复的作用域、原子性与幂等重试。"""

from __future__ import annotations

import json

from .test_api import api as api
from .test_api import headers


async def upload(api, name, text, *, references=()):
    """用真实本人上传入口建立不可变的文件版本。"""
    response = await api.client.post(
        "/v1/workspace/files", params={"name": name, "request_id": name},
        content=text.encode(), headers={
            **headers(api), "Content-Type": "text/plain", "X-Workspace-References": json.dumps(references),
        },
    )
    assert response.is_success, response.text
    return response.json()


async def test_restore_file_revision_preserves_exact_content_and_references(api):
    """恢复新版本而保留当前名称及历史引用，即使原引用对象已在回收站。"""
    target = await upload(api, "restore-reference-target", "原始资料")
    text = "📌 @资料"
    references = [{"kind": "file", "id": target["id"], "start": 3, "end": 6}]
    file = await upload(api, "restore-document", text, references=references)
    client, auth = api.client, headers(api)
    path = f"/v1/workspace/files/{file['id']}"
    content_path = path + "/content"
    changed = await client.put(
        content_path, params={"version": file["version"], "request_id": "changed", "name": "当前文件名"},
        content="新版".encode(), headers={**auth, "Content-Type": "text/plain"},
    )
    assert changed.is_success, changed.text
    changed = changed.json()
    trashed = await client.delete(f"/v1/workspace/items/{target['id']}?version={target['version']}", headers=auth)
    assert trashed.is_success, trashed.text

    endpoint = path + "/versions/1/restore"
    params = {"version": changed["version"], "request_id": "restore-first"}
    assert (await client.post(endpoint, params=params, headers=headers(api, "usr_b"))).status_code == 404
    assert (await client.post(endpoint, params=params, headers=api.users["usr_a"])).status_code == 403
    assert (await client.post(endpoint, params={**params, "version": file["version"]}, headers=auth)).status_code == 409
    restored = await client.post(endpoint, params=params, headers=auth)
    assert restored.is_success, restored.text
    current = restored.json()
    assert current["data"]["name"] == "当前文件名"
    assert current["data"]["references"] == references
    assert current["data"]["current_revision"] == 3
    assert (await client.post(endpoint, params=params, headers=auth)).json() == current
    assert (await client.get(content_path, headers=auth)).content == text.encode()
    assert (await client.get(content_path + "?revision=2", headers=auth)).content == "新版".encode()
    versions = (await client.get(path + "/versions", headers=auth)).json()["items"]
    assert [version["revision"] for version in versions] == [1, 2, 3]
    assert versions[0]["sha256"] == versions[2]["sha256"]
    assert versions[0]["references"] == versions[2]["references"]
    assert "object_key" not in versions[2]
