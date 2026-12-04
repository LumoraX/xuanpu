"""搜索路由：按主人的搜索设置在「模型自带搜索」与「搜索密钥」之间选，每次都过闸；实现 ``WebSearch``。

另有 ``ConnectionSearchSwitch``（第二版，实现 ``SearchSwitch``）：读网页挂在同一份搜索设置上。
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Literal

from server.contexts.connections.adapters.documents import ConnectionDocuments
from server.kernel.connectors.sources import SearchUnavailable
from server.kernel.gate.ports import EffectClass

if TYPE_CHECKING:
    from collections.abc import Sequence

    from server.contexts.connections.application import Provider
    from server.contexts.connections.application.gated import GateCall
    from server.kernel.connectors.sources import Observation, WebSearch
    from server.kernel.models.ports import UsageMeter, UsagePurpose
    from server.kernel.scope import Label, Scope
    from server.kernel.storage.ports import Storage

_DOCS = ConnectionDocuments()

SearchRoute = Literal["off", "no_provider", "model", "key"]
"""这次搜索走哪一路：关着、选了搜索密钥却没有那条连接、模型自带、搜索密钥。"""


async def search_route(storage: Storage, scope: Scope) -> SearchRoute:
    """按主人的搜索设置与搜索密钥连接定这次走哪一路；只读文档，不出网、不过闸。

    ``RoutedWebSearch`` 与 ``ConnectionSearchSwitch`` 共用它，两边对「不搜」的判断逐字一致
    （契约稿第 8.1 节，开工前评审 R6）。
    """
    docs = storage.documents
    settings, _ = await _DOCS.search(docs, scope)
    if not settings.enabled:
        return "off"
    if settings.provider != "search-key":
        return "model"
    if await _DOCS.by_provider(docs, scope, "search-key") is None:
        return "no_provider"
    return "key"


class RoutedWebSearch:
    """设置关着就不搜；选了搜索密钥就走它（并计量）；否则走模型自带的搜索。"""

    def __init__(self, *, storage: Provider[Storage], model: WebSearch, key: WebSearch,
                 call: GateCall, meter: Provider[UsageMeter]) -> None:
        """注入存储、两路搜索、过闸调用器与计量（延迟取）。"""
        self._storage = storage
        self._model = model
        self._key = key
        self._call = call
        self._meter = meter

    async def search(self, scope: Scope, query: str, *, purpose: UsagePurpose,
                     labels: Sequence[Label] | None = None) -> list[Observation]:
        """搜一次；结果一律是外部内容。

        设置关着抛 ``SearchUnavailable("off")``；选了搜索密钥却没有对应连接抛 ``no_provider``；
        这两种都不过闸、不出网。摘要只写查询词的字数，不写查询词本身。

        ``labels`` 是查询词用到的数据的标签；``WebSearch.search`` 端口本身还没有这个参数
        （已提出契约变更，好让 L8 把标签传进来），所以这里是多出来的可选关键字，
        仍满足端口的结构类型。带了外部标签，闸门按 R2 拒掉；不带且执行者不是主人，
        输入标签留空（来源不明，不冒称主人标签）。
        """
        route = await search_route(self._storage(), scope)
        if route in ("off", "no_provider"):
            raise SearchUnavailable(route)
        use_key = route == "key"
        inner = self._key if use_key else self._model
        found = await self._call.run(
            scope, provider="search", kind="key" if use_key else "model", op="query",
            effect=EffectClass.SEARCH, summary=f"联网搜索（查询 {len(query)} 字）",
            change="none",
            labels=None if labels is None else tuple(labels), key_payload=None, purpose=purpose,
            call=lambda: inner.search(scope, query, purpose=purpose))
        if use_key:
            await self._meter().record_search(scope, purpose=purpose, provider="search-key",
                                              cost_estimate=None)
        return found


class ConnectionSearchSwitch:
    """主人的联网搜索开着没有（实现 ``SearchSwitch``，契约稿第 8.1 节）：读网页挂在它上面。

    与 ``RoutedWebSearch.search`` 读同一份设置文档、同一个 ``by_provider``：设置关着、或选了搜索密钥
    却没有那条连接为假，其余为真。不出网、不过闸。
    """

    def __init__(self, storage: Provider[Storage]) -> None:
        """注入存储（延迟取）。"""
        self._storage = storage

    async def is_on(self, scope: Scope) -> bool:
        """``RoutedWebSearch`` 这时会搜就为真。"""
        return await search_route(self._storage(), scope) in ("model", "key")
