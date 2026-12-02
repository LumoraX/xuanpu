"""飞书的只读来源：通讯录、邮箱、云文档。读来的一律是外部内容，只留摘要与回链。"""

from __future__ import annotations

import re
from typing import TYPE_CHECKING, Any
from urllib.parse import quote

from plugins.connections._common.errors import SourceUnavailable
from plugins.connections.feishu.client import MAX_PAGES, FeishuApi
from plugins.connections.feishu.mapping import (
    contact_from_feishu,
    doc_observation,
    mail_observation,
)
from server.kernel.errors import NotFoundError

if TYPE_CHECKING:
    from collections.abc import Callable
    from datetime import datetime

    import httpx

    from plugins.connections._common.grants import GrantSource
    from server.kernel.connectors.sources import Contact, Observation
    from server.kernel.scope import Scope

_OPEN_ID = {"user_id_type": "open_id"}
_USER_ID = re.compile(r"^ou_[A-Za-z0-9_-]+$")
_DOC_ID = re.compile(r"^[a-z_]+:[A-Za-z0-9_-]+$")
MAILBOX = "/mail/v1/user_mailboxes/me/messages"
_DOC_PAGE = 50  # 搜索接口一页最多 50


class FeishuContacts:
    """飞书通讯录（实现 ``ContactSource``，只读）。"""

    source_id = "feishu.contact"

    def __init__(self, http: httpx.AsyncClient, grants: GrantSource, *,
                 clock: Callable[[], datetime]) -> None:
        """``http`` 带出口白名单，``grants`` 由宿主注入。"""
        self._api = FeishuApi(http, grants)
        self._clock = clock

    async def list_contacts(self, scope: Scope, *, query: str | None = None,
                            limit: int = 100) -> list[Contact]:
        """不给 ``query`` 列全部（根部门）；给了按搜索接口查。"""
        session = self._api.session(scope)
        size = max(1, min(limit, 50))
        if query:
            people = await session.pages("/search/v1/user", "users", limit=limit,
                                         params={"query": query, "page_size": size})
        else:
            people = await session.pages(
                "/contact/v3/users/find_by_department", "items", limit=limit,
                params={"department_id": "0", "page_size": size, **_OPEN_ID})
        return [contact_from_feishu(p, source_id=self.source_id) for p in people]

    async def get_contact(self, scope: Scope, external_id: str) -> Contact | None:
        """按 open_id 取；对方没有（或不是 open_id 的形状）返回 None。"""
        if not _USER_ID.match(external_id):
            return None
        try:
            data = await self._api.request(scope, "GET", f"/contact/v3/users/{external_id}",
                                           params=_OPEN_ID)
        except NotFoundError:
            return None
        return contact_from_feishu(data["user"], source_id=self.source_id)


class FeishuMail:
    """飞书邮箱（实现 ``MailReader``，只读）。"""

    source_id = "feishu.mail"

    def __init__(self, http: httpx.AsyncClient, grants: GrantSource, *,
                 clock: Callable[[], datetime]) -> None:
        """``clock`` 给读取时间。"""
        self._api = FeishuApi(http, grants)
        self._clock = clock

    async def search(self, scope: Scope, query: str, *, limit: int = 20) -> list[Observation]:
        """先取 id，再逐封读全文做摘要。"""
        refs = await self._api.session(scope).pages(
            MAILBOX, "items", limit=limit, params={"query": query, "page_size": min(limit, 20)})
        out: list[Observation] = []
        for ref in refs:
            mid = ref if isinstance(ref, str) else ref["message_id"]
            try:
                out.append(await self.get_summary(scope, mid))
            except NotFoundError:
                continue  # 列出之后、读取之前被删了：这封不算，不让整次搜索失败
        return out

    async def get_summary(self, scope: Scope, external_id: str) -> Observation:
        """一封邮件的摘要；不存在抛 ``NotFoundError``。"""
        data = await self._api.request(scope, "GET", f"{MAILBOX}/{quote(external_id, safe='')}")
        return mail_observation(data["message"], source_id=self.source_id,
                                fetched_at=self._clock())


class FeishuDocs:
    """飞书云文档（实现 ``DocReader``，只读）；外部 id 是 ``类型:token``。"""

    source_id = "feishu.doc"

    def __init__(self, http: httpx.AsyncClient, grants: GrantSource, *,
                 clock: Callable[[], datetime]) -> None:
        """``clock`` 给读取时间。"""
        self._api = FeishuApi(http, grants)
        self._clock = clock

    async def search(self, scope: Scope, query: str, *, limit: int = 20) -> list[Observation]:
        """按关键词搜；搜索接口按偏移（已收条数）翻页，至多翻 ``MAX_PAGES`` 页，超过报错不截断。"""
        session = self._api.session(scope)
        found: list[dict[str, Any]] = []
        for _ in range(MAX_PAGES):
            data = await session.request("POST", "/suite/docs-api/search/object", body={
                "search_key": query, "count": _DOC_PAGE, "offset": len(found)})
            found.extend(data.get("docs_entities") or [])
            if not data.get("has_more") or len(found) >= limit:
                now = self._clock()
                return [doc_observation(f, source_id=self.source_id, fetched_at=now)
                        for f in found[:limit]]
        raise SourceUnavailable(f"飞书的搜索结果超过 {MAX_PAGES} 页，拒绝继续翻",
                                retryable=False)

    async def get_summary(self, scope: Scope, external_id: str) -> Observation:
        """一篇文档的摘要（元信息）；不存在抛 ``NotFoundError``。"""
        if not _DOC_ID.match(external_id):
            raise NotFoundError("对方没有这篇文档")
        kind, token = external_id.split(":", 1)
        data = await self._api.request(scope, "POST", "/drive/v1/metas/batch_query", body={
            "request_docs": [{"doc_token": token, "doc_type": kind}], "with_url": True})
        metas = data.get("metas") or []
        if not metas:
            raise NotFoundError("对方没有这篇文档")
        return doc_observation(metas[0], source_id=self.source_id, fetched_at=self._clock())
