"""第一版与第二版连接出进程回归测试：长期凭据零驻留、L5/N1 核心读写发送、空闲回收与崩溃隔离（M2 验收第 6 条）。"""

from __future__ import annotations

import asyncio
import json
import subprocess
import sys
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

import pytest

from plugins.connections._common.grants import Grant
from server.contexts.connections.adapters.out_of_process import (
    OutOfProcessCalendarSource,
    OutOfProcessInviteSender,
    OutOfProcessKeyWebSearch,
    OutOfProcessMailSender,
    OutOfProcessMessageSender,
    OutOfProcessObservationReader,
    OutOfProcessTodoSource,
)
from server.kernel.connectors.outbound import (
    Invitation,
    InviteResponse,
    OutboundMail,
    OutboundMessage,
    Recipient,
)
from server.kernel.models.ports import UsagePurpose
from server.kernel.plugins.workers.connector_worker import (
    ConnectorWorkerUnavailable,
    OutOfProcessConnectorHost,
)
from server.kernel.plugins.workers.pool import ScopedWorkerPool, WorkerLaunchSpec
from server.kernel.scope import OWNER_LABEL
from tests.fakes.scope import scope_for

if TYPE_CHECKING:
    from pathlib import Path

pytestmark = pytest.mark.skipif(
    sys.platform not in ("darwin", "linux"), reason="本机沙盒仅支持 macOS 与 Linux"
)

OWNER_A = scope_for("own_a")
OWNER_B = scope_for("own_b")
REFRESH_SECRET = "rt_super_secret_refresh_token_never_in_worker"
DB_DSN_SECRET = "postgresql://xuanpu:super_secret_pw@127.0.0.1:5432/xuanpu"


def _read_process_env_text(pid: int) -> str:
    """读取子进程环境变量快照（Linux 读 ``/proc/<pid>/environ``，macOS 用 ``ps eww``）。"""
    proc_env = f"/proc/{pid}/environ"
    try:
        with open(proc_env, "rb") as fh:
            return fh.read().decode("utf-8", errors="replace")
    except OSError:
        out = subprocess.run(
            ["ps", "eww", "-p", str(pid)],
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
        return out.stdout


async def _start_mock_api_server() -> tuple[asyncio.Server, str, list[tuple[str, str]]]:
    """启动本地 HTTP 模拟服务，同时响应 Google / Feishu / Brave Search 核心接口。"""
    seen: list[tuple[str, str]] = []

    async def _handle(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        raw = await reader.read(65536)
        if not raw:
            writer.close()
            return
        head = raw.decode("utf-8", errors="replace").split("\r\n\r\n", 1)[0]
        first_line = head.splitlines()[0]
        method, target, *_ = first_line.split(" ")
        seen.append((method, target))
        path = target.split("?", 1)[0]
        body: dict[str, Any] = {}

        if path.endswith("/calendars/primary/events") and method == "GET":
            body = {
                "items": [
                    {
                        "id": "g_ev_1",
                        "summary": "项目例会",
                        "start": {"dateTime": "2026-12-08T09:00:00Z"},
                        "end": {"dateTime": "2026-12-08T10:00:00Z"},
                        "organizer": {"self": True, "email": "owner@example.com"},
                        "attendees": [{"email": "owner@example.com", "self": True}],
                        "htmlLink": "https://calendar.google.com/event?eid=g_ev_1",
                    }
                ]
            }
        elif path.endswith("/calendars/primary/events") and method == "POST":
            body = {
                "id": "g_inv_1",
                "summary": "外部对齐会",
                "htmlLink": "https://calendar.google.com/event?eid=g_inv_1",
            }
        elif "/calendars/primary/events/" in path and method == "GET":
            body = {
                "id": "g_ev_1",
                "summary": "外部邀请",
                "start": {"dateTime": "2026-12-08T09:00:00Z"},
                "end": {"dateTime": "2026-12-08T10:00:00Z"},
                "organizer": {"self": False, "email": "alice@other.com"},
                "attendees": [{"email": "owner@example.com", "self": True, "responseStatus": "needsAction"}],
                "htmlLink": "https://calendar.google.com/event?eid=g_ev_1",
            }
        elif "/calendars/primary/events/" in path and method == "PATCH":
            body = {"id": "g_ev_1", "htmlLink": "https://calendar.google.com/event?eid=g_ev_1"}
        elif path.endswith("/lists/@default/tasks") and method == "GET":
            body = {"items": [{"id": "g_t_1", "title": "提交周报", "status": "needsAction"}]}
        elif path.endswith("/users/me/messages") and method == "GET":
            body = {"messages": [{"id": "g_m_1"}]}
        elif "/users/me/messages/g_m_1" in path and method == "GET":
            body = {
                "id": "g_m_1",
                "snippet": "合同已确认",
                "payload": {
                    "headers": [
                        {"name": "Subject", "value": "合同进展"},
                        {"name": "From", "value": "bob@example.com"},
                    ]
                },
            }
        elif path.endswith("/users/me/messages/send") and method == "POST":
            body = {"id": "g_sent_1", "threadId": "th_1"}
        elif path.endswith("/res/v1/web/search") and method == "GET":
            body = {
                "web": {
                    "results": [
                        {
                            "url": "https://example.org/news",
                            "title": "示例新闻",
                            "description": "一条测试搜索摘要",
                        }
                    ]
                }
            }
        elif path.endswith("/im/v1/messages") and method == "POST":
            body = {"code": 0, "data": {"message_id": "om_feishu_1"}}
        else:
            body = {"code": 0, "data": {}}

        payload = json.dumps(body, ensure_ascii=False).encode("utf-8")
        writer.write(
            b"HTTP/1.1 200 OK\r\n"
            b"Content-Type: application/json; charset=utf-8\r\n"
            + f"Content-Length: {len(payload)}\r\n".encode("ascii")
            + b"Connection: close\r\n\r\n"
            + payload
        )
        await writer.drain()
        writer.close()

    server = await asyncio.start_server(_handle, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    return server, f"http://127.0.0.1:{port}", seen


async def test_out_of_process_connections_l5_n1_and_no_long_lived_secrets_in_env(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """进程外 Google/Feishu/Search 跑通 L5 读日历/待办/邮件/搜索与 N1 发信/发消息/发/回邀请，
    且 worker 子进程环境变量绝不含 refresh token 与数据库 DSN。"""
    monkeypatch.setenv("XUANPU_TEST_REFRESH_TOKEN", REFRESH_SECRET)
    monkeypatch.setenv("XUANPU_PG_DSN", DB_DSN_SECRET)

    server, base_url, seen = await _start_mock_api_server()
    pool = ScopedWorkerPool(idle_seconds=60.0, call_timeout_seconds=15.0)
    host = OutOfProcessConnectorHost(
        pool,
        base_urls={"google": base_url, "feishu": base_url, "search": base_url},
    )

    async def google_grant(_scope: Any, *, refresh: bool = False) -> Grant:
        del refresh
        return Grant(
            connection_id="conn_g",
            access_token="short_lived_google_access_token",
            owner_ids=("owner@example.com",),
            account="owner@example.com",
        )

    async def feishu_grant(_scope: Any, *, refresh: bool = False) -> Grant:
        del refresh
        return Grant(
            connection_id="conn_f",
            access_token="short_lived_feishu_access_token",
            owner_ids=("ou_owner",),
            account="ou_owner",
        )

    try:
        # L5：Google 日历 / 待办 / 邮件 + Brave 搜索
        cal = OutOfProcessCalendarSource(host, google_grant, provider="google", dedupes_client_id=True)
        events = await cal.list_events(
            OWNER_A,
            start=datetime(2026, 12, 8, 0, tzinfo=UTC),
            end=datetime(2026, 12, 9, 0, tzinfo=UTC),
        )
        assert [e.external_id for e in events] == ["g_ev_1"]

        todos = await OutOfProcessTodoSource(host, google_grant, provider="google", dedupes_client_id=False).list_todos(
            OWNER_A
        )
        assert [t.title for t in todos] == ["提交周报"]

        mails = await OutOfProcessObservationReader(
            host, google_grant, provider="google", kind="mail"
        ).search(OWNER_A, "合同")
        assert len(mails) == 1 and mails[0].label.trust == "external"

        searcher = OutOfProcessKeyWebSearch(host, lambda _: asyncio.sleep(0, result="brave_short_key"))
        found = await searcher.search(OWNER_A, "玄圃", purpose=UsagePurpose.OWNER_TASK)
        assert len(found) == 1 and found[0].ref == "https://example.org/news"

        # N1：Google 发信、发/回邀请 + 飞书发消息
        alice = Recipient(contact_id="c1", name="Alice", address="alice@example.com")
        mail_receipt = await OutOfProcessMailSender(host, google_grant, provider="google").send(
            OWNER_A,
            OutboundMail(
                to=(alice,),
                subject="问候",
                body="你好",
                signature="主人",
                label=OWNER_LABEL,
            ),
            idempotency_key="idem_mail_1",
        )
        assert mail_receipt.external_id == "g_sent_1"

        inv_sender = OutOfProcessInviteSender(host, google_grant, provider="google")
        inv_receipt = await inv_sender.send(
            OWNER_A,
            Invitation(
                title="外部对齐会",
                start=datetime(2026, 12, 8, 9, tzinfo=UTC),
                end=datetime(2026, 12, 8, 10, tzinfo=UTC),
                attendees=(alice,),
                signature="主人",
                label=OWNER_LABEL,
            ),
            idempotency_key="idem_inv_1",
        )
        assert len(inv_receipt.external_id) == 64

        resp_receipt = await inv_sender.respond(
            OWNER_A,
            InviteResponse(
                source_id="google.calendar",
                event_external_id="g_ev_1",
                response="accepted",
                label=OWNER_LABEL,
            ),
            idempotency_key="idem_resp_1",
        )
        assert resp_receipt.external_id == "g_ev_1"

        feishu_receipt = await OutOfProcessMessageSender(host, feishu_grant, provider="feishu").send(
            OWNER_A,
            OutboundMessage(
                to=Recipient(contact_id="c2", name="Bob", address="ou_bob"),
                text="明天九点见",
                signature="主人",
                label=OWNER_LABEL,
            ),
            idempotency_key="idem_msg_1",
        )
        assert feishu_receipt.external_id == "om_feishu_1"

        # 检查活跃 worker 子进程环境变量不含 refresh token 与数据库 DSN
        for plugin_id in (
            "xuanpu.connection.google",
            "xuanpu.connection.feishu",
            "xuanpu.connection.search",
        ):
            pid = pool.worker_pid(OWNER_A.owner_id, plugin_id, "1.0.0")
            assert pid is not None
            env_text = _read_process_env_text(pid)
            assert REFRESH_SECRET not in env_text
            assert DB_DSN_SECRET not in env_text
            assert "short_lived_google_access_token" not in env_text
            assert "short_lived_feishu_access_token" not in env_text

        assert len(seen) >= 7
    finally:
        await pool.close()
        server.close()
        await server.wait_closed()


async def test_worker_pool_idle_eviction_and_crash_isolation(tmp_path: Path) -> None:
    """worker 按主人隔离、空闲超时自动回收；崩溃时写操作标 ``uncertain=True`` 且不拖垮内核。"""
    now = [100.0]
    pool = ScopedWorkerPool(idle_seconds=10.0, call_timeout_seconds=5.0, clock=lambda: now[0])
    script = tmp_path / "echo_or_crash.py"
    script.write_text(
        "import json, sys\n"
        "for line in sys.stdin:\n"
        "    msg = json.loads(line)\n"
        "    if msg['method'] == 'crash':\n"
        "        sys.exit(42)\n"
        "    print(json.dumps({'jsonrpc': '2.0', 'id': msg['id'], 'result': {'ok': True}}), flush=True)\n",
        encoding="utf-8",
    )
    spec = WorkerLaunchSpec(
        plugin_id="demo.echo",
        version="1.0.0",
        argv=(sys.executable, "-u", str(script)),
        network=False,
        readable_roots=(tmp_path,),
    )
    try:
        res_a = await pool.call(OWNER_A.owner_id, spec, "ping", {})
        res_b = await pool.call(OWNER_B.owner_id, spec, "ping", {})
        assert res_a == {"ok": True} and res_b == {"ok": True}
        assert len(pool.active_keys()) == 2

        # 主人 A 的 worker 崩溃，写操作标 uncertain=True，主人 B 的 worker 完好无损
        with pytest.raises(Exception) as caught:
            await pool.call(OWNER_A.owner_id, spec, "crash", {}, uncertain_on_crash=True)
        assert getattr(caught.value, "uncertain", False) is True
        assert (str(OWNER_B.owner_id), "demo.echo", "1.0.0") in pool.active_keys()
        assert await pool.call(OWNER_B.owner_id, spec, "ping", {}) == {"ok": True}

        # 拨钟超过 idle_seconds，空闲回收自动清掉主人 B 的 worker
        now[0] += 15.0
        evicted = await pool.evict_idle()
        assert evicted == [(str(OWNER_B.owner_id), "demo.echo", "1.0.0")]
        assert pool.active_keys() == ()
    finally:
        await pool.close()
    assert ConnectorWorkerUnavailable.code == "connector_worker_unavailable"
