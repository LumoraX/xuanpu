"""场景六：整份导出带走、注销删净（产品目标第 5 节；L1 第 5.5 节，验收 7、9）。

主人在各条线上留下东西：一条记忆、一个上传的文件、一个事项、一条待办、一个日程、几句对话（以及
随之而来的留痕）→ ``POST /v2/me/export`` 由 L1 的导出工作者依次调各线登记的 ``Exportable`` 打成
zip → 包里有 ``manifest.json``、``events.jsonl``，每样东西的标记串都在包里，没有模型密钥 → 注销
（``POST /v2/me/delete``）→ 注销工作者依次调各线的 ``erase`` → 同一个 cookie 401、用口令登录 401，
SQLite 库里任何一张表都找不到这位主人的 owner_id（``xp_owners`` 的墓碑只剩 id 与注销时间）、
各样东西的标记串与邮箱，对象存储里他名下没有文件。

同一台服务器上另有一位主人 B（经邀请链接注册，带自己的标记串）：A 的导出包里有 A 的每一条留痕、
没有 B 的任何东西；注销 A 之后 B 的东西都还在，B 照常登录着。
"""

from __future__ import annotations

import io
import sqlite3
import zipfile
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Any
from zoneinfo import ZoneInfo

from tests.e2e.v1._model import Turn
from tests.e2e.v1.conftest import MODEL_KEY, OWNER_EMAIL, PASSWORD, TIMEZONE, wait_for

if TYPE_CHECKING:
    from pathlib import Path

    import httpx

    from tests.e2e.v1.conftest import V1World

MARKS = {
    "memory": "MEM-4b1d",
    "file": "FILE-77ce",
    "matter": "MAT-0a9f",
    "todo": "TODO-3e52",
    "event": "EVT-c6d0",
    "conversation": "SAY-91af",
}
"""每样东西里的标记串：导出包里要都找得到。"""
TOMBSTONE_TABLE = "xp_owners"
OTHER_EMAIL = "other@x.com"
"""另一位主人 B。"""
OTHER_MARKS = {"memory": "B-MEM-5c2e", "todo": "B-TODO-8d41", "file": "B-FILE-19ab"}
"""B 留下的东西里的标记串：A 的导出包里一个都不能有，注销 A 之后都还在。"""


async def _seed_other(http: httpx.AsyncClient) -> None:
    """主人 B 留下带自己标记串的记忆、待办与文件。"""
    for name, payload in (
            ("memory.record", {"subject": "self", "predicate": "爱好",
                               "value": f"喜欢游泳 {OTHER_MARKS['memory']}"}),
            ("agenda.create_todo", {"title": f"买菜 {OTHER_MARKS['todo']}"})):
        resp = await http.post(f"/v2/commands/{name}", json=payload)
        assert resp.status_code == 200 and resp.json()["ok"], resp.text
    up = await http.post("/v2/commands/vault.upload_file", files={
        "file": ("b.txt", f"B 的纪要 {OTHER_MARKS['file']}".encode(), "text/plain"),
        "name": (None, "b.txt")})
    assert up.status_code == 200 and up.json()["ok"], up.text


async def _seed(world: V1World) -> None:
    """在各条线上留下带标记串的东西。"""
    await world.command("memory.record", {
        "subject": "self", "predicate": "爱好", "value": f"喜欢爬山 {MARKS['memory']}"})
    up = await world.http.post("/v2/commands/vault.upload_file", files={
        "file": ("notes.txt", f"会议纪要 {MARKS['file']}".encode(), "text/plain"),
        "name": (None, "notes.txt")})
    assert up.status_code == 200 and up.json()["ok"], up.text
    matter = await world.command("agenda.create_matter", {"title": f"装修 {MARKS['matter']}"})
    tomorrow = datetime.now(ZoneInfo(TIMEZONE)) + timedelta(days=1)
    await world.command("agenda.create_todo", {
        "title": f"量尺寸 {MARKS['todo']}", "due": tomorrow.isoformat()})
    await world.command("agenda.create_event", {
        "title": f"见设计师 {MARKS['event']}", "start": tomorrow.isoformat(),
        "end": (tomorrow + timedelta(hours=1)).isoformat(), "timezone": TIMEZONE,
        "matter_id": matter["data"]["id"]})
    world.model.script(Turn(reply="好的，记下了。"))
    await world.final_reply(await world.say(f"装修的事这周要推进 {MARKS['conversation']}"))


async def _export(world: V1World) -> zipfile.ZipFile:
    """请求导出，等工作者打好包，下载回来。"""
    started = await world.http.post("/v2/me/export")
    assert started.status_code == 202, started.text
    export_id = started.json()["export_id"]

    async def ready() -> dict[str, Any] | None:
        """导出办完（成或败）时交回状态。"""
        state: dict[str, Any] = await world.get(f"/v2/me/export/{export_id}")
        return state if state["status"] not in ("queued", "running") else None

    state = await wait_for(ready, timeout=20)
    assert state["status"] == "ready", state
    resp = await world.http.get(f"/v2/me/export/{export_id}", params={"download": 1})
    assert resp.status_code == 200, resp.text
    assert resp.headers["content-type"] == "application/zip"
    return zipfile.ZipFile(io.BytesIO(resp.content))


def _rows_with(db: Path, needle: str) -> dict[str, int]:
    """SQLite 库里每张表含 ``needle`` 的行数（只列有的）；墓碑表另算。"""
    found: dict[str, int] = {}
    with sqlite3.connect(db) as conn:
        tables = [r[0] for r in conn.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table'")]
        for table in tables:
            cols = [r[1] for r in conn.execute(f'PRAGMA table_info("{table}")')]
            if not cols:
                continue
            where = " OR ".join(f'CAST("{c}" AS TEXT) LIKE ?' for c in cols)
            n = conn.execute(f'SELECT COUNT(*) FROM "{table}" WHERE {where}',  # noqa: S608
                             [f"%{needle}%"] * len(cols)).fetchone()[0]
            if n:
                found[table] = n
    return found


async def test_export_then_erase(v1_world: V1World) -> None:
    """导出包含各线的东西；注销后登录不了，库里不剩这位主人的任何一行（墓碑除外）。"""
    world = v1_world
    me = await world.signup()
    owner_id = str(me["owner_id"])
    await _seed(world)
    records = (await world.get("/v2/records", limit=100))["records"]
    assert records, "留痕里应当有这些命令"
    async with world.client() as other:
        other_id = str((await world.invite(other, OTHER_EMAIL))["owner_id"])
        await _seed_other(other)
        await _export_and_erase(world, owner_id, records, other_id)
        # 注销 A 不碰 B：B 照常登录着
        assert (await other.get("/v2/me")).status_code == 200


async def _export_and_erase(world: V1World, owner_id: str, records: list[dict[str, Any]],
                            other_id: str) -> None:
    """导出 A（只有 A 的、全部留痕都在）→ 注销 A → 库里只剩墓碑，B 的东西都还在。"""

    package = await _export(world)
    names = package.namelist()
    assert "manifest.json" in names and "events.jsonl" in names, names
    blob = b"\n".join(package.read(n) for n in names)
    text = blob.decode("utf-8", errors="replace")
    missing = [k for k, mark in MARKS.items() if mark not in text]
    assert not missing, (missing, names)
    absent = [str(r["id"]) for r in records if str(r["id"]) not in text]
    assert not absent, ("留痕不在包里", absent)
    assert MODEL_KEY not in text and PASSWORD not in text
    leaked = [m for m in (*OTHER_MARKS.values(), other_id, OTHER_EMAIL) if m in text]
    assert not leaked, ("导出包里有别的主人的东西", leaked)

    gone = await world.http.post("/v2/me/delete", json={"email_confirmation": OWNER_EMAIL})
    assert gone.status_code == 202, gone.text
    assert (await world.http.get("/v2/me")).status_code == 401
    login = await world.http.post("/v2/auth/login",
                                  json={"email": OWNER_EMAIL, "password": PASSWORD})
    assert login.status_code == 401, login.text

    db = world.sqlite_path()

    async def erased() -> bool:
        """库里只剩墓碑那一行。"""
        return set(_rows_with(db, owner_id)) <= {TOMBSTONE_TABLE}

    await wait_for(erased, timeout=20)
    assert _rows_with(db, owner_id) == {TOMBSTONE_TABLE: 1}
    for mark in (*MARKS.values(), OWNER_EMAIL):
        assert _rows_with(db, mark) == {}, mark
    # 对象存储里这位主人名下一个文件都不剩（上传的文件、导出包）
    blobs = world.data_dir / "xuanpu-blobs" / owner_id
    assert not blobs.exists() or not any(p.is_file() for p in blobs.rglob("*"))
    for mark in (OTHER_MARKS["memory"], OTHER_MARKS["todo"], other_id):
        assert _rows_with(db, mark), ("注销 A 删了 B 的东西", mark)
    # B 上传的文件内容在对象存储里，照样在
    kept = [p for p in (world.data_dir / "xuanpu-blobs" / other_id).rglob("*") if p.is_file()]
    assert any(OTHER_MARKS["file"].encode() in p.read_bytes() for p in kept), kept
