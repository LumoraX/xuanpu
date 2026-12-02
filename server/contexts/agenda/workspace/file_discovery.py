"""按主人读取活动文件、当前正文和正式引用的查找投影。"""

from __future__ import annotations

import re
from collections import OrderedDict
from typing import TYPE_CHECKING, Any

import anyio

from server.contexts.agenda.workspace.rules import get_item, public
from server.kernel.errors import ConflictError, InvalidRequestError, NotFoundError

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable, Iterable

    from server.contexts.agenda.workspace.models import WorkspaceState
    from server.contexts.agenda.workspace.service import WorkspaceService
    from server.kernel.owner.tenancy import Principal

_RECENT = "_recent_file_ids"
_MAX_RECENT = 24
_CACHE_BYTES = 24 * 1024 * 1024


def _active_file(item: dict[str, Any]) -> bool:
    """正常查找只展示未回收的文件。"""
    return item["kind"] == "file" and item["trashed_at"] is None


def _file_path(state: WorkspaceState, item: dict[str, Any]) -> list[str]:
    """解析当前层级的名称，兼容旧目录。"""
    parent = item["data"].get("parent_id")
    names: list[str] = []
    seen = {item["id"]}
    while parent is not None and parent not in seen:
        node = state.items.get(parent)
        if node is None or node["trashed_at"] is not None:
            break
        names.append(node["data"]["name"])
        seen.add(parent)
        parent = node["data"].get("parent_id")
    return names[::-1]


def _view(state: WorkspaceState, item: dict[str, Any]) -> dict[str, Any]:
    """只返回定位需要的当前名称和标识。"""
    return {
        "id": item["id"],
        "name": item["data"]["name"],
        "path": _file_path(state, item),
        "revision": item["data"]["current_revision"],
        "butler": bool(item["data"].get("butler_delivery_id")),
    }


def _text_version(state: WorkspaceState, item: dict[str, Any]) -> dict[str, Any] | None:
    """索引和片段只查当前原生 UTF-8 文本版本。"""
    versions = state.versions.get(item["id"], [])
    if not versions:
        return None
    version = versions[-1]
    media = version["mime_type"]
    return version if media.startswith("text/") or media == "application/markdown" else None


def _utf16(text: str) -> int:
    """和写作页使用相同的 UTF-16 选区位置。"""
    return len(text.encode("utf-16-le")) // 2


def _normalized(text: str) -> str:
    """与浏览器文本框统一换行符。"""
    return text.replace("\r\n", "\n").replace("\r", "\n")


def _excerpt(text: str, start: int, end: int, *, utf16: bool = False) -> dict[str, Any]:
    """从当前原文生成可回跳的范围及其前后文字。"""
    if utf16:
        encoded = text.encode("utf-16-le")
        start = len(_normalized(encoded[:2 * start].decode("utf-16-le")))
        end = len(_normalized(encoded[:2 * end].decode("utf-16-le")))
        text = _normalized(text)
    quote = text[start:end]
    position = _utf16(text[:start])
    return {
        "start": position, "end": position + _utf16(quote), "quote": quote,
        "before": text[max(0, start - 55):start], "after": text[end:end + 70],
    }


class FileDiscovery:
    """使用文件正本构建当期查找视图，缓存仅重用已校验的不可变版本。"""

    def __init__(self, workspace: WorkspaceService) -> None:
        """绑定现有工作台作用域和文件对象存储。"""
        self._workspace = workspace
        self._cache: OrderedDict[tuple[str, str, str], tuple[str | None, int]] = OrderedDict()
        self._bytes = 0

    async def _text(
        self, owner: tuple[str, str], version: dict[str, Any],
    ) -> str | None:
        """读取已有文本，二进制内容即使标成文本也只支持按标题搜索。"""
        object_key = version["object_key"]
        key = (*owner, object_key)
        cached = self._cache.get(key)
        if cached is not None:
            self._cache.move_to_end(key)
            return cached[0]
        data = await self._workspace.objects.get_limited(object_key, max_bytes=self._workspace.max_file_bytes)
        try:
            charset = "utf-8" if version.get("references") else "utf-8-sig"
            text = data.decode(charset)
        except UnicodeDecodeError:
            text = None
        cost = 128 if text is None else 128 + len(text) * 4
        if cost <= _CACHE_BYTES and key not in self._cache:
            self._cache[key] = (text, cost)
            self._bytes += cost
            while self._bytes > _CACHE_BYTES:
                self._bytes -= self._cache.popitem(last=False)[1][1]
        return text

    async def recent(self, who: Principal) -> list[dict[str, Any]]:
        """按打开顺序返回仍可查看的文件。"""
        async with self._workspace.transaction(who) as state:
            return [
                _view(state, item)
                for identifier in state.settings.get(_RECENT, [])
                if (item := state.items.get(identifier)) is not None and _active_file(item)
            ]

    async def remember(self, who: Principal, identifier: str) -> None:
        """保存已打开文件的标识，不把标题或正文复制到偏好。"""
        async with self._workspace.transaction(who) as state:
            item = get_item(state, identifier, kind="file", active=True)
            recent = state.settings.get(_RECENT, [])
            state.settings[_RECENT] = [item["id"], *[key for key in recent if key != item["id"]]][:_MAX_RECENT]

    async def location(self, who: Principal, identifier: str) -> dict[str, Any]:
        """固定链接每次从正本核验活动状态和归属。"""
        async with self._workspace.transaction(who) as state:
            item = state.items.get(identifier)
            if item is None or not _active_file(item):
                raise NotFoundError("文件不存在或已移入回收站")
            return public(item)

    async def search(
        self, who: Principal, term: str, limit: int, *, disconnected: Callable[[], Awaitable[bool]],
    ) -> list[dict[str, Any]]:
        """优先按名称匹配，再按已保存的原文查找首处命中。"""
        term = term.strip()
        if not term or len(term) > 160:
            raise InvalidRequestError("搜索内容须为 1 至 160 个字符")
        owner = await self._workspace.require_employee(who)
        pattern = re.compile(re.escape(term), re.IGNORECASE)
        async with self._workspace.transaction(who) as state:
            ordered = sorted(
                (item for item in state.items.values() if _active_file(item)),
                key=lambda item: (-item["updated_at"], item["id"]),
            )
            entries = [(item, _text_version(state, item)) for item in ordered]
        hits: list[tuple[dict[str, Any], dict[str, Any] | None]] = []
        remaining = []
        for item, version in entries:
            if pattern.search(item["data"]["name"]):
                hits.append((item, None))
            elif version is not None:
                remaining.append((item, version))
        if len(hits) < limit:
            await self._search_body(owner, remaining, pattern, hits, limit, disconnected)
        return await self._recheck(who, hits[:limit])

    async def _search_body(
        self, owner: tuple[str, str], entries: Iterable[tuple[dict[str, Any], dict[str, Any]]],
        pattern: re.Pattern[str], hits: list[tuple[dict[str, Any], dict[str, Any] | None]], limit: int,
        disconnected: Callable[[], Awaitable[bool]],
    ) -> None:
        """逐批让出事件循环，搜索可以中止且不会阻塞编辑事务。"""
        for item, version in entries:
            await anyio.lowlevel.checkpoint()
            if await disconnected():
                return
            text = await self._text(owner, version)
            if text is None:
                continue
            text = _normalized(text)
            if (match := pattern.search(text)) is not None:
                hits.append((item, _excerpt(text, *match.span())))
                if len(hits) >= limit:
                    return

    async def _recheck(
        self, who: Principal, hits: list[tuple[dict[str, Any], dict[str, Any] | None]],
        target: tuple[str, str] | None = None,
    ) -> list[dict[str, Any]]:
        """在返回私有片段之前复核回收、权限和搜索时的版本。"""
        async with self._workspace.transaction(who) as state:
            if target is not None:
                self._check_target(state, *target)
            return [
                {**_view(state, latest), "anchor": anchor}
                for item, anchor in hits
                if (latest := state.items.get(item["id"])) is not None
                and _active_file(latest) and item["version"] == latest["version"]
            ]

    async def backlinks(self, who: Principal, kind: str, identifier: str) -> list[dict[str, Any]]:
        """活跃来源的最新正文版本中真实存在的显式引用。"""
        owner = await self._workspace.require_employee(who)
        async with self._workspace.transaction(who) as state:
            self._check_target(state, kind, identifier)
            candidates = self._backlink_candidates(state, kind, identifier)
        hits: list[tuple[dict[str, Any], dict[str, Any] | None]] = []
        for item, version, ref in candidates:
            text = await self._text(owner, version)
            if text is not None:
                hits.append((item, _excerpt(text, ref["start"], ref["end"], utf16=True)))
        return await self._recheck(who, hits, (kind, identifier))

    @staticmethod
    def _check_target(state: WorkspaceState, kind: str, identifier: str) -> None:
        """工作台目标与引用来源用同一授权快照。"""
        if kind not in {"file", "todo", "matter"}:
            return
        try:
            get_item(state, identifier, kind=kind, active=True)
        except ConflictError as exc:
            raise NotFoundError("引用对象当前不可用") from exc

    @staticmethod
    def _backlink_candidates(
        state: WorkspaceState, kind: str, identifier: str,
    ) -> list[tuple[dict[str, Any], dict[str, Any], dict[str, Any]]]:
        """从同一授权快照收集匹配引用，不扫描不相关文件正文。"""
        candidates = []
        for source in sorted(state.items.values(), key=lambda item: -item["updated_at"]):
            if not _active_file(source) or not (version := _text_version(state, source)):
                continue
            for ref in version.get("references", []):
                if ref["kind"] == kind and ref["id"] == identifier:
                    candidates.append((source, version, ref))
                    if len(candidates) == 50:
                        return candidates
        return candidates
