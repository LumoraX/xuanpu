"""个人工作台后端的原子员工事务协议。"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, Protocol

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable
    from contextlib import AbstractAsyncContextManager

    from server.contexts.agenda.workspace.material_events import MaterialRow, MaterialWindow
    from server.contexts.agenda.workspace.models import WorkspaceState
    from server.contexts.workshop.work_tasks.activity import ActivityConfig


class WorkspaceStore(Protocol):
    """领域在员工锁内检查关系、配额、版本并原子提交审计。"""

    async def material_page(self, tenant: str, user: str, window: MaterialWindow) -> list[MaterialRow]:
        """按时间区间和唯一锚点分页读取当前本人可见原始资料。"""
        ...

    async def material_message(self, tenant: str, user: str, message_id: int) -> dict[str, Any] | None:
        """读取尚可在本人主对话查看的原始消息。"""
        ...

    async def material_attachments(self, tenant: str, user: str, file_ids: set[str]) -> dict[str, dict[str, Any]]:
        """批量读取资料所关联的本人活动附件。"""
        ...

    async def file_source(self, tenant: str, user: str, item_id: str, revision: int) -> tuple[dict[str, Any], dict[str, Any]] | None:
        """内部只读固定版本；调用者负责当前身份和显式发布授权。"""
        ...

    async def file_answer_records(self, tenant: str, user: str, file_id: str, prefix: str) -> list[dict[str, Any]]:
        """列出本人一个文件的问答请求及已完成回执。"""
        ...

    async def delivery_records(
        self, tenant: str, user: str, prefix: str, source: dict[str, Any] | None, *,
        limit: int, before: tuple[float, str] | None,
    ) -> list[dict[str, Any]]:
        """按本人及明确来源读取整理作业与回执。"""
        ...

    def transaction(
        self,
        tenant: str,
        user: str,
        guard: Callable[[], Awaitable[None]],
        request_id: str | None = None,
        *, allow_inactive: bool = False,
    ) -> AbstractAsyncContextManager[WorkspaceState]:
        """同一员工串行写入；异常回滚元数据与审计。"""
        ...

    def configure_activity(self, config: ActivityConfig) -> None:
        """仅平台启动配置工作动态开关与灰度范围。"""
        ...

    async def trigger_backlog(self) -> dict[str, int | float | None]:
        """内部汇总未结算投递数量与最老时间，不返回员工或材料内容。"""
        ...

    async def trigger_candidates(self,kind: str, *, after: tuple[str,str,str] | None=None,limit: int=100,now: float) -> list[tuple[str,str,str]]:
        """只查询有界due定义或逐条未结算投递。"""
        ...

    async def trigger_occurrences(self,tenant: str,user: str,identifier: str, *, after: str | None=None,limit: int=100) -> list[dict[str,Any]]:
        """本人发生历史分页。"""
        ...

    async def durable_candidates(self, *, after: tuple[str, str] | None = None,
                                 limit: int = 100, now: float) -> list[tuple[str, str, str]]:
        """按员工轮转读取有界due候选，不返回任务正文。"""
        ...

    async def task_owners(self, after: tuple[str, str] | None = None,
                          limit: int = 100, *, legacy_only: bool = False) -> list[tuple[str, str]]:
        """仅供进程生命周期恢复枚举任务所有者，含已停用员工。"""
        ...

    async def owners(
        self,
        after: tuple[str, str] | None = None,
        limit: int = 100,
    ) -> list[tuple[str, str]]:
        """稳定分页枚举已有工作区，后台仍须在提交前复查员工权限。"""
        ...

    async def messages(
        self,
        tenant: str,
        user: str,
        after_id: int,
        limit: int,
        *,
        matter_id: str | None = None,
        before_id: int | None = None,
        latest: bool = False,
        private_only: bool = False,
        source_context_id: str | None = None,
    ) -> list[dict[str, Any]]:
        """按本人持久游标分页读取主对话。"""
        ...

    async def stale_routes(self, tenant: str, prefix: str, now: float, *,
                           limit: int = 50) -> list[tuple[str, str, dict[str, Any]]]:
        """认领中但租约已过期（持有进程已退出）的路由认领：(员工, 请求键, 认领记录)。
        失败后已释放的认领租约为 0，不在其中。"""
        ...

    async def find_message(self, tenant: str, user: str, request_id: str) -> dict[str, Any] | None:
        """按本人请求唯一索引读取缓存结果。"""
        ...

    async def pending_proposals(self, tenant: str, user: str) -> list[dict[str, Any]]:
        """先排除同请求终态，再读最近一百条助手建议。"""
        ...

    async def proposal_result(
        self, tenant: str, user: str, request_id: str
    ) -> dict[str, Any] | None:
        """读取创建或取消与领域同事务保存的回执。"""
        ...

    async def chat_cleared_after_id(self, tenant: str, user: str) -> int:
        """读取本人主对话清空游标（不加写锁，0 表示未清空）。"""
        ...
