"""原始资料的真实 HTTP 入口锁定登录员工及本人的时区。"""

from __future__ import annotations

from datetime import datetime
from zoneinfo import ZoneInfo

from .test_api import api, headers  # noqa: F401 — 复用真实登录及 CSRF 夹具


async def test_http_materials_resolves_saved_attachments(api):  # noqa: F811 — pytest 夹具注入
    """原件上传后立即可回看，授权和输入校验沿用工作台。"""
    client = api.client
    auth = headers(api)
    response = await client.post(
        "/v1/workspace/files?name=原始附件&request_id=material-api&source=attachment",
        content=b"raw text attachment", headers={**auth, "Content-Type": "text/plain"},
    )
    assert response.is_success, response.text
    asset = response.json()
    versions = await client.get(f"/v1/workspace/files/{asset['id']}/versions", headers=auth)
    created_at = versions.json()["items"][0]["created_at"]
    listed = (await client.get("/v1/workspace/materials", headers=auth)).json()
    assert listed["timezone"] == "Asia/Shanghai"
    assert listed["items"] == [{
        "id": f"file:{asset['id']}:1", "kind": "attachment", "created_at": created_at,
        "title": "原始附件", "file_id": asset["id"], "revision": 1, "status": "saved",
        "local_time": datetime.fromtimestamp(created_at, ZoneInfo("Asia/Shanghai")).strftime("%H:%M"),
    }]
    assert (await client.get("/v1/workspace/materials", headers=headers(api, "usr_b"))).json()["items"] == []
    assert (
        await client.get("/v1/workspace/materials", headers={"Authorization": f"Bearer {api.world.admin_key}"})
    ).status_code == 403
    for params in ({"day": "2026-02-31"}, {"before": "invalid"}, {"limit": 0}):
        assert (await client.get("/v1/workspace/materials", headers=auth, params=params)).status_code == 400
