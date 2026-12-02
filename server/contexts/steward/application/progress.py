"""一轮管家的进度：同一条主人的话再跑一轮（重启补办、回复没写下后重来）时不重复动手。

一轮里由代码动手的副作用——挑或建事项、附件进资料库、记事实、记约定、开委托、派工——每办成一样
就把它的引用记进 ``steward.turn``（文档 id 是主人消息 id），再跑时先查进度，已办的直接沿用。
归位整步办完再记一个「归位已办完」的标记：再跑时模型领会出的东西哪怕不一样，也不再归一遍。

进度里只放引用与稳定键（事实、约定按内容算 ``stable_id``），不放主人的原话。以管家执行者写。
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from server.contexts.steward.application.acting import BUTLER

if TYPE_CHECKING:
    from server.contexts.steward.adapters.documents import StewardDocuments
    from server.kernel.scope import Scope

FILING_DONE = "filing_done"
"""归位整步办完的标记。"""


class TurnProgress:
    """一条主人消息那一轮已办成的副作用：（种类，键）→ 引用。"""

    def __init__(self, docs: StewardDocuments, scope: Scope, message_id: str,
                 body: dict[str, Any] | None = None) -> None:
        """注入文档读写、本轮作用域（写时换成管家）、主人消息 id 与已存的进度。"""
        self._docs = docs
        self._scope = scope.as_actor(BUTLER)
        self.message_id = message_id
        self._refs: dict[str, str] = dict((body or {}).get("refs", {}))

    @classmethod
    async def load(cls, docs: StewardDocuments, scope: Scope, message_id: str) -> TurnProgress:
        """读这条消息已有的进度（没有就是空的）。"""
        body = await docs.get_turn(scope.as_actor(BUTLER), message_id)
        return cls(docs, scope, message_id, body)

    def get(self, kind: str, key: str = "") -> str | None:
        """已办成的引用；没办过为 None。"""
        return self._refs.get(f"{kind}:{key}")

    def items(self, kind: str) -> list[str]:
        """某一种已办成的全部引用，按记下的先后。"""
        prefix = f"{kind}:"
        return [ref for k, ref in self._refs.items() if k.startswith(prefix)]

    async def put(self, kind: str, ref: str, key: str = "") -> None:
        """记下办成的一样并立刻存（下一样出错时，这一样也不会再办一遍）。"""
        self._refs[f"{kind}:{key}"] = ref
        await self._docs.put_turn(self._scope, self.message_id, {"refs": self._refs})

    def idempotency_key(self, *parts: str) -> str:
        """交给命令总线的幂等键：主人消息 id 加动作的稳定部分。"""
        return ":".join((self.message_id, *parts))
