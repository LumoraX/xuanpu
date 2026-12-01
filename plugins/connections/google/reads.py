"""Google 的只读来源：通讯录、Gmail、云端硬盘。读来的一律是外部内容，只留摘要与回链。"""

from __future__ import annotations

import re
from typing import TYPE_CHECKING
from urllib.parse import quote

from plugins.connections.google.client import GoogleApi
from plugins.connections.google.mapping import (
    contact_from_google,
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

PEOPLE = "https://people.googleapis.com/v1"
PERSON_FIELDS = "names,emailAddresses,phoneNumbers,organizations"
GMAIL = "https://gmail.googleapis.com/gmail/v1/users/me/messages"
DRIVE = "https://www.googleapis.com/drive/v3/files"
DRIVE_FIELDS = "id,name,owners(displayName,emailAddress),modifiedTime,webViewLink"
_SEARCH_PAGE_MAX = 30  # searchContacts 一页最多 30
_RESOURCE = re.compile(r"^people/[A-Za-z0-9_-]+$")


def _drive_escape(text: str) -> str:
    """Drive 查询串里字符串字面量的转义：先反斜杠，再单引号。"""
    return text.replace("\\", "\\\\").replace("'", "\\'")


class GoogleContacts:
    """Google 通讯录（实现 ``ContactSource``，只读）。"""

    source_id = "google.contact"

    def __init__(self, http: httpx.AsyncClient, grants: GrantSource, *,
                 clock: Callable[[], datetime]) -> None:
        """``http`` 带出口白名单，``grants`` 由宿主注入。"""
        self._api = GoogleApi(http, grants)
        self._clock = clock

    async def list_contacts(self, scope: Scope, *, query: str | None = None,
                            limit: int = 100) -> list[Contact]:
        """不给 ``query`` 列全部；给了按名字、邮箱搜。"""
        session = self._api.session(scope)
        if query:
            # searchContacts 没有翻页，一页最多 30 条（对方的硬上限）
            resp = await session.request(
                "GET", f"{PEOPLE}/people:searchContacts",
                params={"query": query, "readMask": PERSON_FIELDS,
                        "pageSize": min(limit, _SEARCH_PAGE_MAX)})
            people = [r["person"] for r in resp.json().get("results", [])][:limit]
        else:
            people = await session.pages(
                f"{PEOPLE}/people/me/connections", "connections", limit=limit,
                params={"personFields": PERSON_FIELDS, "pageSize": min(limit, 1000)})
        return [contact_from_google(p, source_id=self.source_id) for p in people]

    async def get_contact(self, scope: Scope, external_id: str) -> Contact | None:
        """按 ``resourceName`` 取；对方没有（或不是 resourceName 的形状）返回 None。"""
        if not _RESOURCE.match(external_id):
            return None
        try:
            resp = await self._api.request(scope, "GET", f"{PEOPLE}/{external_id}",
                                           params={"personFields": PERSON_FIELDS})
        except NotFoundError:
            return None
        return contact_from_google(resp.json(), source_id=self.source_id)


class GoogleMail:
    """Gmail（实现 ``MailReader``，只读）。"""

    source_id = "google.mail"

    def __init__(self, http: httpx.AsyncClient, grants: GrantSource, *,
                 clock: Callable[[], datetime]) -> None:
        """``clock`` 给读取时间。"""
        self._api = GoogleApi(http, grants)
        self._clock = clock

    async def search(self, scope: Scope, query: str, *, limit: int = 20) -> list[Observation]:
        """先取 id，再逐封读全文做摘要。"""
        refs = await self._api.session(scope).pages(
            GMAIL, "messages", limit=limit, params={"q": query, "maxResults": min(limit, 500)})
        out: list[Observation] = []
        for ref in refs:
            try:
                out.append(await self.get_summary(scope, ref["id"]))
            except NotFoundError:
                continue  # 列出之后、读取之前被删了：这封不算，不让整次搜索失败
        return out

    async def get_summary(self, scope: Scope, external_id: str) -> Observation:
        """一封邮件的摘要；不存在抛 ``NotFoundError``。"""
        resp = await self._api.request(scope, "GET", f"{GMAIL}/{quote(external_id, safe='')}",
                                       params={"format": "full"})
        return mail_observation(resp.json(), source_id=self.source_id, fetched_at=self._clock())


class GoogleDocs:
    """云端硬盘（实现 ``DocReader``，只读）。"""

    source_id = "google.doc"

    def __init__(self, http: httpx.AsyncClient, grants: GrantSource, *,
                 clock: Callable[[], datetime]) -> None:
        """``clock`` 给读取时间。"""
        self._api = GoogleApi(http, grants)
        self._clock = clock

    async def search(self, scope: Scope, query: str, *, limit: int = 20) -> list[Observation]:
        """按全文搜（不含回收站里的）。"""
        files = await self._api.session(scope).pages(DRIVE, "files", limit=limit, params={
            "q": f"fullText contains '{_drive_escape(query)}' and trashed=false",
            "fields": f"nextPageToken,files({DRIVE_FIELDS})", "pageSize": min(limit, 1000)})
        now = self._clock()
        return [doc_observation(f, source_id=self.source_id, fetched_at=now) for f in files]

    async def get_summary(self, scope: Scope, external_id: str) -> Observation:
        """一个文件的摘要；不存在抛 ``NotFoundError``。"""
        resp = await self._api.request(scope, "GET", f"{DRIVE}/{quote(external_id, safe='')}",
                                       params={"fields": DRIVE_FIELDS})
        return doc_observation(resp.json(), source_id=self.source_id, fetched_at=self._clock())
