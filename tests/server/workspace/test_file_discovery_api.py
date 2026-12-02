"""固定链接、正文查找、明确引用和输入候选的实际 HTTP 路径。"""

from __future__ import annotations

import json

from .test_api import api as api
from .test_api import headers

BASE = "/v1/workspace"


async def write_file(api, name, text, *, parent=None, refs=None):
    """从正常上传入口保存原文。"""
    params = {"name": name, "request_id": "discovery-" + name}
    if parent:
        params["parent_id"] = parent
    auth = {**headers(api), "Content-Type": "text/plain"}
    if refs:
        auth["X-Workspace-References"] = json.dumps(refs)
    response = await api.client.post(BASE + "/files", params=params, headers=auth, content=text.encode())
    assert response.is_success, response.text
    return response.json()


async def test_discovery_checks_current_revision_and_visibility(api):
    """查找和最近打开以本人活动文件的当前版本为准。"""
    auth, foreign = headers(api), headers(api, "usr_b")
    client = api.client
    parent = await write_file(api, "资料", "")
    file = await write_file(api, "早会记录", "\ufeff📎\r\n跨月经营复盘在例会上审议", parent=parent["id"])
    search, location = BASE + "/file-search", BASE + "/file-locations/" + file["id"]
    assert (await client.get(location, headers=auth)).json() == file
    assert (await client.get(location, headers=foreign)).status_code == 404
    assert (await client.post(location + "/opened", headers=foreign)).status_code == 404
    assert (await client.post(location + "/opened", headers=auth)).status_code == 204
    assert [r["id"] for r in (await client.get(search, headers=auth)).json()["items"]] == [file["id"]]
    assert (await client.get(search, headers=foreign)).json()["items"] == []
    params = {"q": "跨月经营复盘"}
    shown = await client.post(search, json=params, headers=auth)
    assert shown.is_success and shown.headers["cache-control"] == "private, no-store"
    [hit] = shown.json()["items"]
    assert hit["path"] == ["资料"]
    assert hit["anchor"] == {
        "start": 3, "end": 9, "quote": "跨月经营复盘", "before": "📎\n", "after": "在例会上审议",
    }
    assert (await client.post(search, json=params, headers=foreign)).json()["items"] == []

    record = BASE + "/items/" + file["id"]
    renamed = await client.patch(
        record, headers=auth, json={"version": file["version"], "data": {"name": "已改名", "parent_id": None}},
    )
    assert renamed.is_success, renamed.text
    assert (await client.get(location, headers=auth)).json()["data"]["name"] == "已改名"
    assert (await client.post(search, json=params, headers=auth)).json()["items"][0]["path"] == []
    updated = await client.put(
        BASE + "/files/" + file["id"] + "/content",
        params={"version": renamed.json()["version"], "request_id": "discovery-v2"},
        headers={**auth, "Content-Type": "text/plain"}, content="新证据".encode(),
    )
    assert updated.is_success, updated.text
    assert (await client.post(search, json=params, headers=auth)).json()["items"] == []
    fresh = {"q": "新证据"}
    assert (await client.post(search, json=fresh, headers=auth)).json()["items"][0]["revision"] == 2
    trashed = await client.delete(record, params={"version": updated.json()["version"]}, headers=auth)
    assert trashed.is_success, trashed.text
    assert (await client.get(location, headers=auth)).status_code == 404
    assert (await client.get(search, headers=auth)).json()["items"] == []
    assert (await client.post(search, json=fresh, headers=auth)).json()["items"] == []
    restored = await client.post(record + "/restore", params={"version": trashed.json()["version"]}, headers=auth)
    assert restored.is_success, restored.text
    assert (await client.get(location, headers=auth)).json()["id"] == file["id"]


async def test_backlinks_from_an_explicit_reference(api):
    """反向引用按浏览器位置定位，只显示还可见的已保存引用。"""
    auth, foreign = headers(api), headers(api, "usr_b")
    client = api.client
    target_id = (await write_file(api, "原始报价", "价目"))["id"]
    prefix, quote = "📎\r\n参阅 ", "@原始报价"
    start = len(prefix.encode("utf-16-le")) // 2
    source = await write_file(
        api, "会议原句", prefix + quote + " 完毕",
        refs=[{"id": target_id, "kind": "file", "start": start, "end": start + len(quote)}],
    )
    path = f"{BASE}/backlinks/file/{target_id}"
    [hit] = (await client.get(path, headers=auth)).json()["items"]
    assert hit["id"] == source["id"]
    assert hit["anchor"] == {
        "start": start - 1, "end": start - 1 + len(quote), "quote": quote, "before": "📎\n参阅 ", "after": " 完毕",
    }
    assert (await client.get(path, headers=foreign)).status_code == 404
    edited = await client.put(
        f"{BASE}/files/{source['id']}/content",
        params={"version": source["version"], "request_id": "clear-backlink"},
        headers={**auth, "Content-Type": "text/plain"}, content=(prefix + quote + " 完毕").encode(),
    )
    assert edited.is_success, edited.text
    assert (await client.get(path, headers=auth)).json()["items"] == []


async def test_input_context_keeps_uncertainty_and_scoped_dismissal(api):
    """同名保留候选，忽略对同一文件的指定版本生效。"""
    auth, foreign = headers(api), headers(api, "usr_b")
    client = api.client
    for organization in ("华东区", "华南区"):
        saved = await client.post("/v1/people", headers=auth, json={
            "profile": {"name": "王总", "organization": organization}, "request_id": "context-person-" + organization,
        })
        assert saved.is_success, saved.text
    saved_org = await client.post("/v1/people/orgs", headers=auth, json={
        "profile": {"name": "鼎天司科技有限公司", "summary": "现有已记载背景"}, "request_id": "context-company",
    })
    assert saved_org.is_success, saved_org.text
    matter = await client.post(BASE + "/items", headers=auth, json={
        "kind": "matter", "data": {"title": "报价调整"}, "request_id": "context-matter",
    })
    assert matter.is_success, matter.text
    text = "ß📎 鼎天司公司明天与王总核对报价调整，好像预算变了"
    file = await write_file(api, "待关联资料", text)
    path = BASE + "/input-context"
    params = {"text": text, "file_id": file["id"], "revision": 1}
    response = await client.post(path, headers=auth, json=params)
    assert response.is_success, response.text
    hints = {hit["kind"]: hit for hit in response.json()["items"]}
    assert set(hints) == {"organization", "person", "date", "matter", "verify"}
    assert hints["organization"]["start"] == 4 and hints["organization"]["text"] == "鼎天司公司"
    assert hints["organization"]["candidates"][0]["background"] == "现有已记载背景"
    assert len(hints["person"]["candidates"]) == 2 and hints["person"]["text"] == "王总"
    assert len(hints["date"]["detail"]) == 10
    assert (await client.post(path, headers=foreign, json=params)).status_code == 404
    ignored = {"file_id": file["id"], "revision": 1, "key": hints["person"]["key"]}
    assert (await client.post(path + "/ignore", headers=auth, json=ignored)).status_code == 204
    assert (await client.post(path + "/ignore", headers=foreign, json=ignored)).status_code == 404
    assert not any(hint["kind"] == "person" for hint in (await client.post(path, headers=auth, json=params)).json()["items"])
