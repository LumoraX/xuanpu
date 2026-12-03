"""旧的「一次分流」入口对主人隐藏（I1 第 2 波）。

第一版开关开着时，新注册的主人一律走第一版（``/v2``）；旧的一次分流与旧管家的整个入口——
``server/api/assistant.py``（``/v1/assistant/route``）、``butler.py``（新消息、话题关注、待答、收敛授权、
撤回、文件问答等）、``butler_deliveries.py``（旧管家的后台整理）、``assistant_actions.py``（``/v1/assistant/proposals``）、``groups.py``（旧管家的编组）、
``plugins.py`` 的后端插件分派（``/v1/plugins/ext/*``，含渠道插件 im-outreach 的卡片回调）——对主人的
影子租户当作不存在（404）。飞书事件回调（``/v1/identity/feishu/events/*``，只处理员工离职）与企业微信、
飞书的登录回调靠平台签名或 OAuth state 认证、不进旧管家，不挂这道门。旧租户照旧，到第 4 波迁成组织玄圃时再整体下线；这里不删旧代码。

开关是否打开由 ``create_app`` 写进 ``app.state.v1_enabled``；这些路由在路由级挂同一个依赖，
判定只有这一处。
"""

from __future__ import annotations

from fastapi import Request  # noqa: TC002 —— FastAPI 运行时解析

from server.api.auth import Caller  # noqa: TC001 —— FastAPI 运行时解析
from server.kernel.errors import NotFoundError
from server.kernel.owner.tenancy import is_owner_id


async def closed_to_owners(request: Request, who: Caller) -> None:
    """第一版开着且调用者是主人（影子租户）时 404；其余调用者放行，交给原入口处理。

    Raises:
        NotFoundError: 第一版开着、调用者属于主人的影子租户。
    """
    enabled: bool = request.app.state.v1_enabled
    if enabled and who.tenant_id is not None and is_owner_id(who.tenant_id):
        raise NotFoundError("这个入口已下线：请用第一版的对话")


__all__ = ["closed_to_owners"]
