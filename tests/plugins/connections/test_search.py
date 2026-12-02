"""搜索插件的测试：模型自带搜索与 Brave（另接一家）。"""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime

import httpx
import pytest

from plugins.connections._common.errors import SourceUnavailable, is_uncertain
from plugins.connections._common.http import make_client
from plugins.connections.search.sources import BRAVE_HOSTS, KeyWebSearch, ModelWebSearch
from server.kernel.connectors.sources import SearchUnavailable
from server.kernel.models.ports import ModelNotConfigured, UsagePurpose, WebSearchUnsupported
from server.kernel.scope import EXTERNAL_LABEL
from tests.contracts.sources_suite import A
from tests.fakes.models import CONFIGURED, UNCONFIGURED, ScriptedModel, reply
from tests.plugins.connections.fake_brave import FakeBrave

NOW = datetime(2026, 11, 30, 12, tzinfo=UTC)


def _clock() -> datetime:
    """固定时钟。"""
    return NOW


def _model(model: ScriptedModel) -> ModelWebSearch:
    """用脚本模型造模型搜索。"""
    return ModelWebSearch(lambda: model, clock=_clock)


async def test_model_search_citations_to_observations() -> None:
    """每个去重后的网址一条外部观察，请求是快档联网搜索，用途原样。"""
    model = ScriptedModel([reply("北京明天晴。其余…", citations=(
        "https://a.example/1", "https://a.example/1", "https://b.example/2"))])
    got = await _model(model).search(A, "北京天气", purpose=UsagePurpose.PROACTIVE)
    assert [o.external_id for o in got] == ["https://a.example/1", "https://b.example/2"]
    assert all(o.label == EXTERNAL_LABEL and o.source == "search.model" and o.kind == "web"
               for o in got)
    assert got[0].summary == "a.example · 北京明天晴。" and got[0].ref == got[0].external_id
    assert got[0].fetched_at == NOW
    call = model.calls[0]
    assert call.request.web_search is True and call.request.tier == "fast"
    assert call.request.messages == [{"role": "user", "content": "北京天气"}]
    assert call.purpose is UsagePurpose.PROACTIVE


async def test_model_lacks_search() -> None:
    """服务商不支持联网搜索：说明原因，且一次都不调模型。"""
    model = ScriptedModel([], provider_info=replace(CONFIGURED, supports_web_search=False))
    with pytest.raises(SearchUnavailable) as err:
        await _model(model).search(A, "q", purpose=UsagePurpose.OWNER_TASK)
    assert err.value.reason == "model_lacks_search" and model.calls == []


async def test_model_not_configured_is_no_provider() -> None:
    """没配服务商（或网关在调用时才发现）一律是 no_provider。"""
    model = ScriptedModel([], provider_info=UNCONFIGURED)
    with pytest.raises(SearchUnavailable) as err:
        await _model(model).search(A, "q", purpose=UsagePurpose.OWNER_TASK)
    assert err.value.reason == "no_provider"
    late = ScriptedModel([ModelNotConfigured("没配")])
    with pytest.raises(SearchUnavailable) as err2:
        await _model(late).search(A, "q", purpose=UsagePurpose.OWNER_TASK)
    assert err2.value.reason == "no_provider"


async def test_gateway_unsupported_is_model_lacks_search() -> None:
    """网关调用时才说不支持，同样映射。"""
    model = ScriptedModel([WebSearchUnsupported("不支持")])
    with pytest.raises(SearchUnavailable) as err:
        await _model(model).search(A, "q", purpose=UsagePurpose.OWNER_TASK)
    assert err.value.reason == "model_lacks_search"


async def test_model_answer_without_punctuation_and_no_citations() -> None:
    """没有标点取全文（截到 200）；没有来源就没有观察。"""
    model = ScriptedModel([reply("x" * 300, citations=("https://a.example/1",)),
                           reply("无来源。")])
    search = _model(model)
    got = await search.search(A, "q", purpose=UsagePurpose.OWNER_TASK)
    assert got[0].summary == "a.example · " + "x" * 200 + "…"
    assert await search.search(A, "q", purpose=UsagePurpose.OWNER_TASK) == []


def _key_env() -> tuple[FakeBrave, KeyWebSearch, list[str]]:
    """假 Brave + 客户端 + 密钥回调（记下被问的次数）。"""
    fake = FakeBrave()
    asked: list[str] = []

    async def api_key(scope: object) -> str:
        """每次调用现取密钥。"""
        asked.append("k")
        return "brave-key"

    http = make_client(BRAVE_HOSTS, timeout=5, transport=httpx.MockTransport(fake.handler))
    return fake, KeyWebSearch(http, api_key, clock=_clock), asked


async def test_key_search_brave() -> None:
    """请求头带密钥、主机在白名单内、结果映射成外部观察。"""
    fake, search, asked = _key_env()
    got = await search.search(A, "北京 天气", purpose=UsagePurpose.OWNER_TASK)
    req = fake.requests[0]
    assert req.headers["X-Subscription-Token"] == "brave-key"
    assert req.url.host == "api.search.brave.com" and req.url.path == "/res/v1/web/search"
    assert req.url.params["q"] == "北京 天气" and req.url.params["count"] == "10"
    assert [o.external_id for o in got] == ["https://w.example/bj", "https://b.example/x"]
    assert got[0].source == "search.key" and got[0].label == EXTERNAL_LABEL
    assert got[0].summary.startswith("北京天气 · ") and got[0].summary.endswith("…")
    assert got[1].summary == "Beijing · sunny" and got[1].fetched_at == NOW
    assert asked == ["k"]


async def test_key_rejected_is_no_provider() -> None:
    """401/403 是 no_provider，异常里不出现密钥。"""
    fake, search, _ = _key_env()
    for status in (401, 403):
        fake.status = status
        with pytest.raises(SearchUnavailable) as err:
            await search.search(A, "q", purpose=UsagePurpose.OWNER_TASK)
        assert err.value.reason == "no_provider" and "brave-key" not in str(err.value)


async def test_key_transient_and_timeout() -> None:
    """429/5xx 可重试；超时结果不明；都不带密钥。"""
    fake, search, _ = _key_env()
    for status in (429, 503):
        fake.status = status
        with pytest.raises(SourceUnavailable) as err:
            await search.search(A, "q", purpose=UsagePurpose.OWNER_TASK)
        assert err.value.retryable and not is_uncertain(err.value)
        assert "brave-key" not in str(err.value)
    fake.status = None
    fake.timeout = True
    with pytest.raises(SourceUnavailable) as err2:
        await search.search(A, "q", purpose=UsagePurpose.OWNER_TASK)
    assert is_uncertain(err2.value) and "brave-key" not in str(err2.value)


async def test_key_non_json_2xx_is_unavailable() -> None:
    """2xx 却不是 JSON：按约定抛 SourceUnavailable，不漏出解析异常。"""
    fake, search, _ = _key_env()
    fake.raw_body = "<html>oops</html>"
    with pytest.raises(SourceUnavailable) as err:
        await search.search(A, "q", purpose=UsagePurpose.OWNER_TASK)
    assert not err.value.retryable


async def test_key_drops_urlless_and_dedups() -> None:
    """没有网址的结果丢掉；网址重复只留第一条。"""
    fake, search, _ = _key_env()
    fake.results = [{"title": "无链接"}, {"title": "一", "url": "https://u.example/1"},
                    {"title": "二", "url": "https://u.example/1"}]
    got = await search.search(A, "q", purpose=UsagePurpose.OWNER_TASK)
    assert [(o.external_id, o.summary) for o in got] == [("https://u.example/1", "一")]
