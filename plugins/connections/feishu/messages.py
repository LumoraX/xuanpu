"""飞书消息：只读最近的消息，以及只发给主人自己。"""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any
from urllib.parse import quote

import httpx

from plugins.connections._common.errors import SourceUnavailable, call_with_grant
from plugins.connections.feishu.client import API, FeishuApi, check_feishu, data_of
from plugins.connections.feishu.mapping import from_millis, message_observation
from server.kernel.errors import NotFoundError

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable
    from datetime import datetime

    from plugins.connections._common.grants import Grant, GrantSource
    from plugins.connections._common.oauth import OAuthApp
    from server.kernel.connectors.sources import Observation
    from server.kernel.scope import Scope

MAX_CHATS = 20
"""一次最多看多少个会话。"""
TENANT_TOKEN_URL = f"{API}/auth/v3/tenant_access_token/internal"
SEND_URL = f"{API}/im/v1/messages"


class FeishuMessages:
    """飞书消息（实现 ``MessageReader``，只读）。"""

    source_id = "feishu.message"

    def __init__(self, http: httpx.AsyncClient, grants: GrantSource, *,
                 clock: Callable[[], datetime]) -> None:
        """``clock`` 给读取时间。"""
        self._api = FeishuApi(http, grants)
        self._clock = clock

    async def list_recent(self, scope: Scope, *, since: datetime,
                          limit: int = 50) -> list[Observation]:
        """``since`` 之后的消息：最近 ``MAX_CHATS`` 个会话各取一遍，合并后最新在前截 ``limit``。"""
        if since.tzinfo is None:
            raise ValueError("起始时间必须带时区")
        session = self._api.session(scope)
        chats = (await session.request("GET", "/im/v1/chats",
                                       params={"page_size": MAX_CHATS})).get("items") or []
        found: list[tuple[str, dict[str, Any]]] = []
        for chat in chats[:MAX_CHATS]:
            items = await session.pages("/im/v1/messages", "items", limit=limit, params={
                "container_id_type": "chat", "container_id": chat["chat_id"],
                "start_time": str(int(since.timestamp())), "sort_type": "ByCreateTimeDesc",
                "page_size": min(limit, 50)})
            found.extend((chat.get("name", ""), m) for m in items)
        found.sort(key=lambda pair: from_millis(pair[1]["create_time"]), reverse=True)
        now = self._clock()
        return [message_observation(m, source_id=self.source_id, chat_name=name, fetched_at=now)
                for name, m in found[:limit]]

    async def get_summary(self, scope: Scope, external_id: str) -> Observation:
        """一条消息的摘要；不存在抛 ``NotFoundError``。"""
        session = self._api.session(scope)
        data = await session.request("GET", f"/im/v1/messages/{quote(external_id, safe='')}")
        items = data.get("items") or []
        if not items:
            raise NotFoundError("对方没有这条消息")
        chat = await session.request("GET", f"/im/v1/chats/{quote(items[0]['chat_id'], safe='')}")
        return message_observation(items[0], source_id=self.source_id,
                                   chat_name=chat.get("name", ""), fetched_at=self._clock())


class FeishuSelfMessenger:
    """给主人自己发飞书消息（实现 ``SelfMessenger``）：用应用身份发，收件人固定是主人的 open_id。"""

    source_id = "feishu.self_message"

    def __init__(self, http: httpx.AsyncClient, grants: GrantSource,
                 app: Callable[[], Awaitable[OAuthApp]], *,
                 clock: Callable[[], datetime]) -> None:
        """``app`` 按次给出平台应用的凭据（client_id 即 app_id）；不在这里缓存。"""
        self._http = http
        self._api = FeishuApi(http, grants)
        self._app = app
        self._clock = clock

    async def _tenant_token(self) -> str:
        """向飞书取应用令牌；每次发送现取，不缓存。这一步没有副作用，失败按读失败报。"""
        app = await self._app()
        try:
            resp = await self._http.post(TENANT_TOKEN_URL, json={
                "app_id": app.client_id, "app_secret": app.client_secret})
        except httpx.TimeoutException as exc:
            raise SourceUnavailable("飞书超时", retryable=True) from exc
        except httpx.TransportError as exc:
            raise SourceUnavailable("连不上飞书", retryable=True) from exc
        token = check_feishu(resp, write=False).get("tenant_access_token")
        if not isinstance(token, str) or not token:
            raise SourceUnavailable("飞书的应用令牌响应格式不对", retryable=False)
        return token

    async def send_to_self(self, scope: Scope, text: str) -> str:
        """只发给主人自己（``grant.owner_ids[0]``）；返回消息 id；空文本抛 ``ValueError``。"""
        if not text.strip():
            raise ValueError("消息不能为空")
        session = self._api.session(scope)

        async def send(grant: Grant) -> str:
            """取应用令牌、发一条文本。"""
            tenant = await self._tenant_token()
            resp = await self._http.post(
                SEND_URL, params={"receive_id_type": "open_id"},
                headers={"Authorization": f"Bearer {tenant}"},
                json={"receive_id": grant.owner_ids[0], "msg_type": "text",
                      "content": json.dumps({"text": text}, ensure_ascii=False)})
            message_id = data_of(check_feishu(resp, write=True)).get("message_id")
            if not isinstance(message_id, str) or not message_id:
                raise SourceUnavailable("飞书没有返回消息 id", retryable=False, uncertain=True)
            return message_id

        return await call_with_grant(session, scope, send, write=True)
