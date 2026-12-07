"""隐私零外泄、HTTPS/SSRF 守卫、ETag 离线回退与吊销停用通知测试（M1 验收第 6 条）。"""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

import httpx
import pytest

from server.kernel.config_sections.v3_market import MarketSection
from server.kernel.errors import InvalidRequestError
from server.kernel.plugins.market_v3.crypto import (
    INDEX_SCHEMA_VERSION,
    sign_index_document,
    signature_to_dict,
)
from server.kernel.plugins.market_v3.errors import SignatureTamperedError
from server.kernel.plugins.market_v3.index_client import HttpResponse, validate_market_url
from server.kernel.plugins.market_v3.service import MarketCatalogService
from server.kernel.storage.memory import MemoryStorage
from tests.contracts.market_suite import (
    OFFICIAL_KEY,
    OFFICIAL_PUBLIC,
    SEARCH_ID,
    plugin_archive,
    sign,
)
from tests.fakes.notify import RecordingNotifier
from tests.fakes.plugins import FakeOwnerPluginHost
from tests.fakes.scheduler import FakeClock
from tests.fakes.scope import scope_for

if TYPE_CHECKING:
    from collections.abc import Mapping

A = scope_for("own_a")
NOW = datetime(2026, 12, 7, 10, 0, tzinfo=UTC)
INDEX_URL = "https://market.lumorax.ai/v1/index.json"


async def _public_dns(_host: str, _port: int) -> list[str]:
    """测试用固定公网 IP 解析结果。"""
    return ["93.184.216.34"]


def _signed_index_bytes(
    *,
    entries: list[dict[str, Any]],
    revoked: list[dict[str, Any]] | None = None,
) -> bytes:
    """构造带官方 Ed25519 签名的静态 ``index.json`` 字节。"""
    body = {
        "schema_version": INDEX_SCHEMA_VERSION,
        "generated_at": NOW.isoformat(),
        "plugins": entries,
        "revoked": revoked or [],
    }
    signed = sign_index_document(OFFICIAL_KEY, body, signed_at=NOW)
    return json.dumps(signed, ensure_ascii=False).encode("utf-8")


def _index_entry(plugin_id: str, version: str, *, eval_score: float = 0.92) -> tuple[bytes, dict[str, Any]]:
    """生成一个可上架的归档与对应索引条目字典。"""
    archive, raw = plugin_archive(plugin_id, version, name="官方搜索")
    sig = sign(archive, raw, eval_score=eval_score)
    return archive, {
        "plugin_id": plugin_id,
        "version": version,
        "kind": "connection",
        "isolation": "process",
        "display_name": {"zh-CN": "官方搜索", "en": "Official Search"},
        "summary": {"zh-CN": "经过审核的搜索插件"},
        "permissions": {
            "network": ["api.search.example.com"],
            "memory.write": ["observation"],
            "effects": [],
        },
        "uses": [],
        "eval_score": eval_score,
        "download_url": f"https://market.lumorax.ai/v1/archives/{plugin_id}/{version}.zip",
        "archive_sha256": sig.archive_sha256,
        "signature": signature_to_dict(sig),
    }


@dataclass
class _RecordedCall:
    """记录一次发往市场服务器的请求。"""

    url: str
    headers: dict[str, str]


class _RecordingMarketHttp:
    """记录全部外发请求头与 URL 的测试市场 HTTP 替身。"""

    def __init__(self, responses: dict[str, list[HttpResponse | Exception]]) -> None:
        self._responses = {k: list(v) for k, v in responses.items()}
        self.calls: list[_RecordedCall] = []

    async def get(
        self,
        url: str,
        *,
        headers: Mapping[str, str],
        timeout_seconds: float,
    ) -> HttpResponse:
        """记录请求并返回预置响应或抛出模拟网络异常。"""
        del timeout_seconds
        self.calls.append(_RecordedCall(url=url, headers=dict(headers)))
        queue = self._responses[url]
        nxt = queue.pop(0) if len(queue) > 1 else queue[0]
        if isinstance(nxt, Exception):
            raise nxt
        return nxt


async def test_privacy_zero_leakage_and_etag_offline_fallback() -> None:
    """核对发往市场服务器的请求头与查询串零 owner_id/Cookie/搜索词；验证 ETag 304 与断网回退。"""
    archive, entry = _index_entry(SEARCH_ID, "1.0.0")
    idx_bytes = _signed_index_bytes(entries=[entry])
    http = _RecordingMarketHttp({
        INDEX_URL: [
            HttpResponse(200, {"etag": '"v1"'}, idx_bytes),
            HttpResponse(304, {"etag": '"v1"'}, b""),
            httpx.ConnectError("network down"),
        ],
        entry["download_url"]: [HttpResponse(200, {}, archive)],
    })
    storage = MemoryStorage()
    cfg = MarketSection(index_url=INDEX_URL, official_public_keys=(OFFICIAL_PUBLIC,))
    svc = MarketCatalogService(
        cfg,
        storage=lambda: storage,
        clock=lambda: NOW,
        http_client=http,
        resolver=_public_dns,
    )

    secret_query = "绝密项目关键词"
    # 1) 首次搜索：拉回并缓存索引，本地过滤
    empty = await svc.search(A, query=secret_query)
    assert empty == []
    # 2) 二次搜索：带 If-None-Match 收到 304 复用已验签缓存
    found = await svc.search(A, query="官方搜索")
    assert [item.plugin_id for item in found] == [SEARCH_ID]
    # 3) 三次搜索：模拟断网，回退到 plugins.market_cache
    offline_found = await svc.search(A, query="官方搜索")
    assert [item.plugin_id for item in offline_found] == [SEARCH_ID]

    # 逐条审计发往市场服务器的 HTTP 请求：零隐私泄露
    assert len(http.calls) == 3
    for call in http.calls:
        assert call.url == INDEX_URL
        assert "?" not in call.url
        assert secret_query not in call.url
        assert str(A.owner_id) not in call.url
        lower_keys = {k.lower() for k in call.headers}
        assert lower_keys <= {"accept", "user-agent", "if-none-match"}
        joined_headers = " ".join(f"{k}:{v}" for k, v in call.headers.items())
        assert str(A.owner_id) not in joined_headers
        assert secret_query not in joined_headers
        assert "cookie" not in lower_keys
        assert "authorization" not in lower_keys
    assert http.calls[1].headers.get("If-None-Match") == '"v1"'


async def test_ssrf_and_https_url_guards() -> None:
    """强制 HTTPS、主机白名单，拦截字面与 DNS 解析出的内网/回环/元数据 IP。"""
    allowed = ("market.lumorax.ai",)
    with pytest.raises(InvalidRequestError):
        await validate_market_url(
            "http://market.lumorax.ai/v1/index.json", allowed_hosts=allowed, resolver=_public_dns
        )
    with pytest.raises(InvalidRequestError):
        await validate_market_url(
            "https://evil.example.com/v1/index.json", allowed_hosts=allowed, resolver=_public_dns
        )
    with pytest.raises(InvalidRequestError):
        await validate_market_url(
            "https://user:pass@market.lumorax.ai/v1/index.json",
            allowed_hosts=allowed,
            resolver=_public_dns,
        )

    for private_ip in ("127.0.0.1", "10.0.0.5", "169.254.169.254", "::1"):
        async def _bad_dns(_h: str, _p: int, ip: str = private_ip) -> list[str]:
            return [ip]

        with pytest.raises(InvalidRequestError):
            await validate_market_url(INDEX_URL, allowed_hosts=allowed, resolver=_bad_dns)


async def test_tampered_remote_index_is_rejected() -> None:
    """远端返回篡改 1 字节的索引直接抛 ``SignatureTamperedError``，不静默降级。"""
    _, entry = _index_entry(SEARCH_ID, "1.0.0")
    raw = _signed_index_bytes(entries=[entry]).replace(b"0.92", b"0.99")
    http = _RecordingMarketHttp({INDEX_URL: [HttpResponse(200, {}, raw)]})
    storage = MemoryStorage()
    cfg = MarketSection(index_url=INDEX_URL, official_public_keys=(OFFICIAL_PUBLIC,))
    svc = MarketCatalogService(
        cfg, storage=lambda: storage, clock=lambda: NOW, http_client=http, resolver=_public_dns
    )
    with pytest.raises(SignatureTamperedError):
        await svc.search(A)


async def test_revoked_plugin_is_hidden_blocked_and_disabled_with_interrupt_notice() -> None:
    """命中签名吊销列表 ``revoked`` 的版本：搜索隐藏、禁止拉取、已装版本自动停用并发打断通知。"""
    archive, entry = _index_entry(SEARCH_ID, "1.0.0")
    sig = sign(archive, plugin_archive(SEARCH_ID, "1.0.0", name="官方搜索")[1], eval_score=0.92)
    idx_bytes = _signed_index_bytes(
        entries=[entry],
        revoked=[
            {
                "plugin_id": SEARCH_ID,
                "version": "1.0.0",
                "sha256": entry["archive_sha256"],
                "reason": "CVE-2026-0001",
            }
        ],
    )
    http = _RecordingMarketHttp({INDEX_URL: [HttpResponse(200, {}, idx_bytes)]})
    storage = MemoryStorage()
    host = FakeOwnerPluginHost(lambda: NOW, official_keys=[OFFICIAL_PUBLIC])
    notifier = RecordingNotifier(clock=FakeClock(NOW))
    await host.install(A, archive, signature=sig)

    cfg = MarketSection(index_url=INDEX_URL, official_public_keys=(OFFICIAL_PUBLIC,))
    svc = MarketCatalogService(
        cfg,
        storage=lambda: storage,
        clock=lambda: NOW,
        host=lambda: host,
        notifier=lambda: notifier,
        http_client=http,
        resolver=_public_dns,
    )

    assert await svc.search(A) == []
    with pytest.raises(SignatureTamperedError):
        await svc.fetch_official(SEARCH_ID, version="1.0.0")

    disabled = await svc.enforce_revocations(A)
    assert disabled == [SEARCH_ID]
    installed = await host.list_installed(A)
    assert installed[0].enabled is False
    assert len(notifier.sent) == 1
    assert notifier.sent[0][1].urgency == "interrupt"
    assert "CVE-2026-0001" in notifier.sent[0][1].body
