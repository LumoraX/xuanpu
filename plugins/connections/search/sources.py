"""两个联网搜索：模型自带的（经模型网关）与主人另接的 Brave Search API。"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import httpx

from plugins.connections._common.errors import SourceUnavailable
from plugins.connections.search.mapping import observation_from_brave, observation_from_citation
from server.kernel.connectors.sources import SearchUnavailable
from server.kernel.models.ports import ModelNotConfigured, ModelRequest, WebSearchUnsupported

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable, Sequence
    from datetime import datetime

    from server.kernel.connectors.sources import Observation
    from server.kernel.models.ports import ModelGateway, UsagePurpose
    from server.kernel.scope import Label, Scope

BRAVE_HOSTS = frozenset({"api.search.brave.com"})
BRAVE_URL = "https://api.search.brave.com/res/v1/web/search"
BRAVE_COUNT = 10


class ModelWebSearch:
    """模型自带的联网搜索（预装缺省）：把查询交给模型网关，来源网址当结果。"""

    source_id = "search.model"

    def __init__(self, gateway: Callable[[], ModelGateway], *,
                 clock: Callable[[], datetime]) -> None:
        """``gateway`` 是延迟取的函数：组合时网关还没就绪。"""
        self._gateway = gateway
        self._clock = clock

    async def search(self, scope: Scope, query: str, *, purpose: UsagePurpose,
                     labels: Sequence[Label] | None = None) -> list[Observation]:
        """搜一次：先看服务商配了没有、支不支持，再请模型联网回答。

        ``labels`` 由外层的路由实现交给闸门判定，到这里已经放行，本层不再用它。
        """
        del labels
        gateway = self._gateway()
        info = await gateway.provider(scope)
        if not info.configured:
            raise SearchUnavailable("no_provider")
        if not info.supports_web_search:
            raise SearchUnavailable("model_lacks_search")
        request = ModelRequest(tier="fast", messages=[{"role": "user", "content": query}],
                               web_search=True)
        try:
            response = await gateway.complete(scope, request, purpose=purpose)
        except WebSearchUnsupported as exc:
            raise SearchUnavailable("model_lacks_search") from exc
        except ModelNotConfigured as exc:
            raise SearchUnavailable("no_provider") from exc
        now = self._clock()
        urls = list(dict.fromkeys(response.citations))  # 去重、保序
        return [observation_from_citation(self.source_id, u, response.text, now) for u in urls]


class KeyWebSearch:
    """主人另接的一家：Brave Search API，密钥由主人给、每次调用现取。"""

    source_id = "search.key"

    def __init__(self, http: httpx.AsyncClient,
                 api_key: Callable[[Scope], Awaitable[str]], *,
                 clock: Callable[[], datetime]) -> None:
        """``http`` 带出口白名单；``api_key`` 每次调用都会被等待，不缓存。"""
        self._http = http
        self._api_key = api_key
        self._clock = clock

    async def search(self, scope: Scope, query: str, *, purpose: UsagePurpose,
                     labels: Sequence[Label] | None = None) -> list[Observation]:
        """搜一次；异常信息里不带密钥。``labels`` 已由外层的路由实现交给闸门，本层不用。"""
        del labels
        key = await self._api_key(scope)
        try:
            resp = await self._http.get(BRAVE_URL, params={"q": query, "count": BRAVE_COUNT},
                                        headers={"X-Subscription-Token": key,
                                                 "Accept": "application/json"})
        except httpx.TimeoutException:
            raise SourceUnavailable("搜索服务超时", retryable=True, uncertain=True) from None
        except httpx.TransportError:
            raise SourceUnavailable("连不上搜索服务", retryable=True) from None
        self._check(resp)
        return self._observations(resp)

    @staticmethod
    def _check(resp: httpx.Response) -> None:
        """状态码到异常：密钥被拒是 no_provider，限流与故障可重试。"""
        status = resp.status_code
        if 200 <= status < 300:
            return
        if status in (401, 403):
            raise SearchUnavailable("no_provider", "搜索服务不认这把密钥")
        if status == 429 or status >= 500:
            raise SourceUnavailable(f"搜索服务暂时不可用（HTTP {status}）", retryable=True)
        raise SourceUnavailable(f"搜索服务拒绝了请求（HTTP {status}）", retryable=False)

    def _observations(self, resp: httpx.Response) -> list[Observation]:
        """把 ``web.results`` 映射成外部观察；网址重复的只留第一条。"""
        try:
            body: Any = resp.json()
        except ValueError:
            raise SourceUnavailable("搜索服务返回了意外的内容", retryable=False) from None
        web = body.get("web") if isinstance(body, dict) else None
        items = web.get("results") if isinstance(web, dict) else None
        if not isinstance(items, list):
            raise SourceUnavailable("搜索服务返回了意外的内容", retryable=False)
        now = self._clock()
        seen: dict[str, Observation] = {}
        for item in items:
            obs = observation_from_brave(self.source_id, item, now) if isinstance(item, dict) else None
            if obs is not None:
                seen.setdefault(obs.external_id, obs)
        return list(seen.values())
