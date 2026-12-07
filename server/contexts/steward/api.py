"""管家对话的进程内协议：别的上下文与评测经它和管家说话；只依赖 ``domain/``。"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Literal, Protocol

from server.contexts.steward.domain.reorganize import ReorganizeAction, ReorganizePlan

if TYPE_CHECKING:
    from collections.abc import Sequence

    from server.contexts.steward.domain.claims import Claim
    from server.contexts.steward.domain.messages import Message, MessagePage
    from server.kernel.scope import Scope


@dataclass(frozen=True)
class UploadedFile:
    """主人随话上传的一个文件。"""

    name: str
    content_type: str
    data: bytes


@dataclass(frozen=True)
class ConversationReply:
    """一轮对话的结果：主人的话、管家的回复，以及核对过的主张。"""

    owner_message: Message
    reply: Message
    state: Literal["done", "working"]
    claims: tuple[Claim, ...]
    asks_owner: bool


class ConversationApi(Protocol):
    """进程内的对话入口。"""

    async def receive(self, scope: Scope, *, request_id: str, text: str,
                      files: Sequence[UploadedFile] = ()) -> ConversationReply:
        """收下一句话，至多等回执窗口：办完交回回复（``done``），没办完交回「在办」回执（``working``）。

        同一 ``request_id`` 重发交回同一轮的结果；不合格（空话、文件太多太大、request_id 不对）抛
        ``InvalidRequestError``。给 ``/v2/conversation/messages`` 用。
        """
        ...

    async def say(self, scope: Scope, text: str, *, request_id: str,
                  files: Sequence[UploadedFile] = ()) -> ConversationReply:
        """说一句话；进程内一律等这一轮办完（``state="done"``），给评测用。"""
        ...

    async def soul_is_default(self, scope: Scope) -> bool:
        """魂是否还是缺省（没被主人改过）。"""
        ...

    async def history(self, scope: Scope, *, before: str | None, limit: int) -> MessagePage:
        """翻以前的对话：``before`` 这条之前最近的 ``limit`` 条（正序）；不认识的 ``before`` 抛
        ``NotFoundError``。"""
        ...


class ReorganizeApi(Protocol):
    """信息重新整理的公开入口：基于模型理解生成预览方案，并按确认动作逐条可撤回执行。"""

    async def plan_view(self, scope: Scope, *, instruction: str = "",
                        entity_id: str | None = None) -> dict[str, Any]:
        """生成带实体当前快照信息的整理预览（可限定单个 ``entity_id``，供 UI 与对话共同使用）。"""
        ...

    async def apply(self, scope: Scope,
                    actions: Sequence[ReorganizeAction]) -> dict[str, Any]:
        """按确认后的动作列表逐条经命令总线执行，返回成功/失败列表与撤回句柄。"""
        ...


__all__ = [
    "ConversationApi", "ConversationReply", "ReorganizeAction", "ReorganizeApi",
    "ReorganizePlan", "UploadedFile",
]
