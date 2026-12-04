"""匠人搜索词的清洗依据：记忆里认识的人与私事值、主人自己的名字（同 N4 ``PolicySource`` 的口径）。

取不全（人或断言多到一次取不完）就抛 ``ScrubIncomplete``，宁可这次不搜（N4 的 C14）。
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from server.contexts.workshop.adapters.web_tools import ScrubIncomplete
from server.contexts.workshop.domain.search_terms import ScrubPolicy

if TYPE_CHECKING:
    from collections.abc import Callable

    from server.contexts.memory.api import MemoryApi
    from server.kernel.owner.ports import OwnerProfiles
    from server.kernel.scope import Scope

PRIVATE_PREDICATES = ("rel.", "contact.", "birthday", "health", "family", "finance", "gender",
                      "address")
"""谓词以这些开头的断言是私事，它们的值不进搜索词（与 N4 同一张表）。"""

LIMIT = 5000
"""一次至多取多少人、多少条断言；取到这么多就算取不全。"""


class ScrubPolicySource:
    """按主人取清洗依据；``owner_text`` 是这件派工的交代原文（只有交代里写到的才算「说过」）。"""

    def __init__(self, *, memory: Callable[[], MemoryApi],
                 profiles: Callable[[], OwnerProfiles]) -> None:
        """注入记忆与主人资料（延迟取）。"""
        self._memory = memory
        self._profiles = profiles

    async def __call__(self, scope: Scope, owner_text: str) -> ScrubPolicy:
        """这一次的清洗依据。

        Raises:
            ScrubIncomplete: 认识的人或记忆多到一次取不全。
        """
        memory = self._memory()
        entities = await memory.entities(scope, kind="person", limit=LIMIT)
        if len(entities) >= LIMIT:
            raise ScrubIncomplete("认识的人太多，清洗依据取不全")
        assertions = await memory.find(scope, limit=LIMIT)
        if len(assertions) >= LIMIT:
            raise ScrubIncomplete("记忆太多，清洗依据取不全")
        profile = await self._profiles().profile(scope)
        people = [n for e in entities for n in (e.name, *e.aliases)]
        values = [a.value for a in assertions
                  if a.predicate.startswith(PRIVATE_PREDICATES) and len(a.value.strip()) >= 2]
        return ScrubPolicy(owner_text=owner_text, known_people=people,
                           owner_names=[profile.display_name] if profile.display_name else [],
                           private_values=values)
