"""本线唯一持有 ``WebSearch`` 的地方：``ScrubbedSearch``（设计稿第 5.5 节末）。

每一次出网搜索都先过 ``scrub``，清洗后空了就不搜；清洗依据 ``ScrubPolicy`` 由 ``PolicySource`` 从记忆
与主人资料现取：认识的人名与别名、主人自己的名字、记忆里私事断言的值（关系、联系方式、生日、健康……）。
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from server.contexts.steward.domain.search_terms import ScrubPolicy, ScrubResult, scrub
from server.kernel.connectors.sources import SearchUnavailable
from server.kernel.errors import PlatformError

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence

    from server.contexts.memory.api import MemoryApi
    from server.kernel.connectors.sources import Observation, WebSearch
    from server.kernel.connectors.web import SearchSwitch
    from server.kernel.models.ports import UsagePurpose
    from server.kernel.owner.ports import OwnerProfiles
    from server.kernel.scope import Label, Scope

PRIVATE_PREDICATES = ("rel.", "contact.", "birthday", "health", "family", "finance", "gender",
                      "address")
"""谓词以这些开头的断言是私事，它们的值不进搜索词。"""
_LIMIT = 5000
"""清洗依据一次取多少；取满了就当取不全，宁可不搜（不静默放行）。"""


class ScrubIncomplete(PlatformError):  # noqa: N818 —— 与 SearchUnavailable 同一种说法
    """记忆太多、清洗依据取不全：这次不出网。"""

    code = "scrub_incomplete"
    status = 409


class PolicySource:
    """清洗依据的取法：记忆里的人与私事值、主人自己的名字。"""

    def __init__(self, *, memory: Callable[[], MemoryApi],
                 profiles: Callable[[], OwnerProfiles]) -> None:
        """注入记忆与主人资料。"""
        self._memory = memory
        self._profiles = profiles

    async def people(self, scope: Scope) -> list[str]:
        """记忆里认识的人：名字与别名。

        Raises:
            ScrubIncomplete: 人多到一次取不全。
        """
        entities = await self._memory().entities(scope, kind="person", limit=_LIMIT)
        if len(entities) >= _LIMIT:
            raise ScrubIncomplete("认识的人太多，清洗依据取不全，这次不到外面查")
        found: list[str] = []
        for e in entities:
            found.extend((e.name, *e.aliases))
        return found

    async def policy(self, scope: Scope, owner_text: str,
                     extra_people: Sequence[str] = ()) -> ScrubPolicy:
        """这一次的清洗依据。

        Raises:
            ScrubIncomplete: 记忆多到一次取不全（宁可不搜）。
        """
        profile = await self._profiles().profile(scope)
        assertions = await self._memory().find(scope, limit=_LIMIT)
        if len(assertions) >= _LIMIT:
            raise ScrubIncomplete("记忆太多，清洗依据取不全，这次不到外面查")
        values = [a.value for a in assertions
                  if a.predicate.startswith(PRIVATE_PREDICATES) and len(a.value.strip()) >= 2]
        return ScrubPolicy(owner_text=owner_text,
                           known_people=[*await self.people(scope), *extra_people],
                           owner_names=[profile.display_name] if profile.display_name else [],
                           private_values=values)


class ScrubbedSearch:
    """清洗过才出网的搜索。"""

    def __init__(self, search: Callable[[], WebSearch | None],
                 switch: Callable[[], SearchSwitch | None] = lambda: None) -> None:
        """注入取搜索端口的函数（没接为 None）与主人搜索连接的开关（没有就只看端口在不在）。"""
        self._search = search
        self._switch = switch

    @staticmethod
    def clean(term: str, policy: ScrubPolicy) -> ScrubResult:
        """只清洗、不出网（开查证时存下清洗过的词用）。"""
        return scrub(term, policy)

    async def connected(self, scope: Scope) -> bool:
        """这位主人的搜索接了没有：组合根里有搜索端口，且主人的搜索连接开着。"""
        if self._search() is None:
            return False
        switch = self._switch()
        return switch is None or await switch.is_on(scope)

    async def search(self, scope: Scope, term: str, policy: ScrubPolicy, *,
                     purpose: UsagePurpose, labels: Sequence[Label]
                     ) -> tuple[ScrubResult, list[Observation]]:
        """清洗、出网搜一次；清洗后空了不搜，交回空结果。

        Raises:
            SearchUnavailable: 没接搜索，或搜索那一头用不了。
        """
        cleaned = scrub(term, policy)
        if not cleaned.query:
            return cleaned, []
        port = self._search()
        if port is None:
            raise SearchUnavailable("no_provider")
        return cleaned, await port.search(scope, cleaned.query, purpose=purpose, labels=labels)


__all__ = ["PRIVATE_PREDICATES", "PolicySource", "ScrubIncomplete", "ScrubbedSearch"]
