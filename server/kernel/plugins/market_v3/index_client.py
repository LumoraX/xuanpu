"""官方市场匿名 HTTPS 索引客户端、缓存回退与隐私/SSRF 防护（M1 设计稿第 2、5.3 节）。

安全与隐私不变量：
1. **隐私零外泄**：发往市场服务器的 HTTP 请求只带匿名最小头（``Accept``、``User-Agent``、可选
   ``If-None-Match``），绝不带 ``owner_id``、Cookie、API Key、``Authorization`` 或搜索词；
   搜索在拉回并验签后的本地索引上过滤；
2. **强制 HTTPS + 主机白名单 + DNS 防内网 IP**：``index_url`` 与 ``download_url`` 必须是
   ``https://``、无 userinfo、主机在白名单内，且字面与 DNS 解析出的每一个 IP 都不得落在
   内网、回环、链路本地（含云元数据 ``169.254.169.254``）、保留或组播段；重定向逐跳复核；
3. **缓存与离线回退**：已验签索引缓存到 ``plugins.market_cache``（带 ETag / 304 复用）；
   远端不可达时回退到已验签缓存与 ``mirror_dirs`` 离线签名镜像；
4. **远端篡改必拒**：远端返回坏签名索引或坏签名归档一律抛 ``SignatureTamperedError``。
"""

from __future__ import annotations

import ipaddress
import json
import logging
import socket
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Protocol
from urllib.parse import urljoin, urlsplit

import anyio
import anyio.to_thread
import httpx

from server.kernel.connectors.web import is_private_address, is_private_host
from server.kernel.errors import InvalidRequestError
from server.kernel.gate.ports import EffectClass, Gate, GateRequest, Origin
from server.kernel.plugins.market_v3.crypto import (
    RevokedEntry,
    SignedMarketIndex,
    verify_index_document,
)
from server.kernel.plugins.market_v3.errors import PluginUnsafeError, SignatureTamperedError
from server.kernel.plugins.market_v3.mirror import ResolvedRelease, scan_mirror_dirs_sync
from server.kernel.plugins.market_v3.scanner import (
    DEFAULT_KERNEL_VERSION,
    DEFAULT_MAX_ARCHIVE_BYTES,
)
from server.kernel.scope import EXTERNAL_LABEL, Scope
from spec.manifest import version_key

if TYPE_CHECKING:
    from collections.abc import Collection
    from datetime import datetime
    from pathlib import Path

    from server.kernel.plugins.ports import MarketListing
    from server.kernel.storage.ports import Storage

logger = logging.getLogger(__name__)

MARKET_CACHE_COLLECTION = "plugins.market_cache"
"""官方市场已验签索引的文档存储集合名（W4-0 契约稿第 10.3 节）。"""

_CACHE_DOC_ID = "official_index"
_MAX_REDIRECTS = 3
_USER_AGENT = "xuanpu-market/1"
_REDIRECT_STATUSES = frozenset({301, 302, 303, 307, 308})


@dataclass(frozen=True)
class HttpResponse:
    """精简的匿名 HTTP 响应对象（便于生产与测试共用同一抽象）。"""

    status_code: int
    headers: Mapping[str, str]
    body: bytes


class MarketHttpClient(Protocol):
    """官方市场匿名只读 HTTP 获取协议。"""

    async def get(
        self,
        url: str,
        *,
        headers: Mapping[str, str],
        timeout_seconds: float,
    ) -> HttpResponse:
        """发送无 Cookie、无身份头的匿名 GET 请求。"""
        ...


HostResolver = Callable[[str, int], Awaitable[Sequence[str]]]
"""主机名 → 解析出的全部 IP 字符串列表。"""


async def default_resolver(host: str, port: int) -> list[str]:
    """经 ``anyio.getaddrinfo`` 解析主机名，交回全部 IP 字串。"""
    infos = await anyio.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    return [str(info[4][0]).split("%", 1)[0] for info in infos]


class HttpxMarketHttpClient:
    """基于 ``httpx.AsyncClient`` 的无 Cookie、无环境代理匿名 HTTP 获取器。"""

    async def get(
        self,
        url: str,
        *,
        headers: Mapping[str, str],
        timeout_seconds: float,
    ) -> HttpResponse:
        """发起单次不自动跟重定向的匿名 GET 请求。"""
        with anyio.fail_after(timeout_seconds):
            async with httpx.AsyncClient(
                follow_redirects=False,
                trust_env=False,
                cookies=None,
                timeout=timeout_seconds,
            ) as client:
                resp = await client.get(url, headers=dict(headers))
                return HttpResponse(
                    status_code=resp.status_code,
                    headers={k.lower(): v for k, v in resp.headers.items()},
                    body=resp.content,
                )


@dataclass(frozen=True)
class CatalogSnapshot:
    """合并在线索引与离线镜像后的只读市场快照。"""

    releases: Mapping[tuple[str, str], ResolvedRelease]
    revoked: tuple[RevokedEntry, ...]

    def is_revoked(self, plugin_id: str, version: str, archive_sha256: str = "") -> bool:
        """该版本或归档摘要是否命中官方吊销列表。"""
        for item in self.revoked:
            if item.plugin_id == plugin_id and item.version == version:
                return True
            if archive_sha256 and item.sha256 and item.sha256 == archive_sha256:
                return True
        return False

    def active_releases(self) -> dict[tuple[str, str], ResolvedRelease]:
        """剔除已吊销条目后的可安装版本表。"""
        return {
            key: rel
            for key, rel in self.releases.items()
            if not self.is_revoked(
                rel.listing.plugin_id, rel.listing.version, rel.listing.archive_sha256
            )
        }

    def latest_listings(self) -> list[MarketListing]:
        """每个未吊销插件只保留最新版本，按 ``plugin_id`` 排序。"""
        latest: dict[str, MarketListing] = {}
        for rel in self.active_releases().values():
            listing = rel.listing
            prev = latest.get(listing.plugin_id)
            if prev is None or version_key(listing.version) > version_key(prev.version):
                latest[listing.plugin_id] = listing
        return [latest[pid] for pid in sorted(latest)]


def _host_allowed(host: str, allowed_hosts: Collection[str]) -> bool:
    """主机名是否命中白名单（精确匹配或配置白名单域名的合法子域）。"""
    norm = host.strip().rstrip(".").lower()
    for allowed in allowed_hosts:
        target = allowed.strip().rstrip(".").lower()
        if not target:
            continue
        if norm == target or norm.endswith("." + target):
            return True
    return False


async def validate_market_url(
    url: str,
    *,
    allowed_hosts: Collection[str],
    resolver: HostResolver = default_resolver,
) -> tuple[str, str]:
    """校验市场请求 URL：强制 HTTPS、无凭据、主机白名单、字面及 DNS 解析非内网 IP。"""
    parts = urlsplit(url)
    if parts.scheme.lower() != "https":
        raise InvalidRequestError(f"官方市场地址必须使用 HTTPS：{url!r}")
    if parts.username or parts.password:
        raise InvalidRequestError("官方市场地址禁止包含凭据")
    host = (parts.hostname or "").strip().rstrip(".").lower()
    if not host:
        raise InvalidRequestError(f"官方市场地址缺少主机名：{url!r}")
    if not _host_allowed(host, allowed_hosts):
        raise InvalidRequestError(f"主机 {host!r} 不在官方市场允许白名单内")
    if is_private_host(host):
        raise InvalidRequestError(f"拒绝访问内网或元数据主机：{host!r}")
    port = parts.port or 443
    try:
        addresses = await resolver(host, port)
    except OSError as exc:
        raise InvalidRequestError(f"无法解析官方市场主机 {host!r}：{exc}") from exc
    if not addresses:
        raise InvalidRequestError(f"官方市场主机 {host!r} 没有返回有效地址")
    for raw_addr in addresses:
        try:
            ip = ipaddress.ip_address(raw_addr)
        except ValueError as exc:
            raise InvalidRequestError(f"解析出非法 IP 地址：{raw_addr!r}") from exc
        if is_private_address(ip):
            raise InvalidRequestError(f"拒绝访问解析到内网或元数据地址的主机：{host!r}")
    return url, host


async def _fetch_anonymous_bytes(
    url: str,
    *,
    http_client: MarketHttpClient,
    allowed_hosts: Collection[str],
    resolver: HostResolver,
    timeout_seconds: float,
    accept: str,
    etag: str | None = None,
    max_bytes: int | None = None,
) -> HttpResponse:
    """带 SSRF 守卫、逐跳重定向复核与严格匿名头的 HTTP GET。"""
    current_url = url
    headers: dict[str, str] = {"Accept": accept, "User-Agent": _USER_AGENT}
    if etag:
        headers["If-None-Match"] = etag
    for _ in range(_MAX_REDIRECTS + 1):
        await validate_market_url(current_url, allowed_hosts=allowed_hosts, resolver=resolver)
        resp = await http_client.get(
            current_url, headers=headers, timeout_seconds=timeout_seconds
        )
        if resp.status_code in _REDIRECT_STATUSES:
            location = resp.headers.get("location") or resp.headers.get("Location")
            if not location:
                raise InvalidRequestError("市场重定向响应缺少 Location 头")
            current_url = urljoin(current_url, location)
            continue
        if max_bytes is not None and len(resp.body) > max_bytes:
            raise PluginUnsafeError(
                f"下载的归档体积 {len(resp.body)} 字节超过上限 {max_bytes}",
                (f"归档超过上限 {max_bytes} 字节",),
            )
        return resp
    raise InvalidRequestError("官方市场重定向次数过多")


class MarketIndexClient:
    """官方市场目录与归档获取器：匿名 HTTPS + 缓存回退 + 离线镜像合并。"""

    def __init__(
        self,
        *,
        index_url: str,
        official_public_keys: Sequence[str],
        mirror_dirs: Sequence[Path] = (),
        fetch_timeout_seconds: int = 15,
        max_archive_bytes: int = DEFAULT_MAX_ARCHIVE_BYTES,
        kernel_version: str = DEFAULT_KERNEL_VERSION,
        storage: Callable[[], Storage] | None = None,
        clock: Callable[[], datetime] | None = None,
        gate: Callable[[], Gate] | None = None,
        http_client: MarketHttpClient | None = None,
        resolver: HostResolver | None = None,
        allowed_hosts: Sequence[str] | None = None,
    ) -> None:
        """注入配置、存储、时钟、闸门与可选测试替身（零环境变量读取）。"""
        self._index_url = index_url.strip()
        self._official_keys = tuple(official_public_keys)
        self._mirror_dirs = tuple(mirror_dirs)
        self._timeout = float(fetch_timeout_seconds)
        self._max_archive_bytes = max_archive_bytes
        self._kernel_version = kernel_version
        self._storage = storage
        self._clock = clock
        self._gate = gate
        self._http: MarketHttpClient = http_client or HttpxMarketHttpClient()
        self._resolver: HostResolver = resolver or default_resolver
        self._allowed_hosts = self._derive_allowed_hosts(allowed_hosts)
        self._last_remote_index: SignedMarketIndex | None = None

    def _derive_allowed_hosts(self, explicit: Sequence[str] | None) -> tuple[str, ...]:
        """从显式配置或 ``index_url`` 推导允许访问的市场主机白名单。"""
        hosts: list[str] = [h.strip().lower() for h in (explicit or ()) if h.strip()]
        if self._index_url:
            parsed_host = (urlsplit(self._index_url).hostname or "").strip().lower()
            if parsed_host and parsed_host not in hosts:
                hosts.append(parsed_host)
        if "market.lumorax.ai" not in hosts:
            hosts.append("market.lumorax.ai")
        return tuple(hosts)

    async def _load_cached(
        self, scope: Scope | None
    ) -> tuple[str | None, SignedMarketIndex | None]:
        """从 ``plugins.market_cache`` 读出该主人的已验签缓存与 ETag。"""
        if scope is None or self._storage is None:
            return None, self._last_remote_index
        doc = await self._storage().documents.get(scope, MARKET_CACHE_COLLECTION, _CACHE_DOC_ID)
        if doc is None:
            return None, self._last_remote_index
        etag = doc.body.get("etag")
        raw_index = doc.body.get("index_doc")
        if not isinstance(raw_index, dict):
            return (str(etag) if isinstance(etag, str) else None), None
        try:
            verified = verify_index_document(raw_index, official_keys=self._official_keys)
        except SignatureTamperedError:
            return None, None
        return (str(etag) if isinstance(etag, str) else None), verified

    async def _save_cached(
        self,
        scope: Scope | None,
        *,
        etag: str | None,
        raw_doc: dict[str, Any],
    ) -> None:
        """把通过验签的索引字典存入 ``plugins.market_cache``。"""
        if scope is None or self._storage is None:
            return
        storage = self._storage()
        fetched_at = self._clock().isoformat() if self._clock is not None else ""
        body = {"etag": etag, "fetched_at": fetched_at, "index_doc": raw_doc}
        async with storage.unit_of_work(scope) as uow:
            existing = await uow.documents.get(scope, MARKET_CACHE_COLLECTION, _CACHE_DOC_ID)
            expected = None if existing is None else existing.version
            await uow.documents.put(
                scope,
                MARKET_CACHE_COLLECTION,
                _CACHE_DOC_ID,
                body,
                label=EXTERNAL_LABEL,
                expected_version=expected,
            )

    async def _gate_read_external(self, scope: Scope | None, target: str) -> str | None:
        """若存在闸门与作用域，按 ``READ_EXTERNAL`` 过闸；被拒返回 ``None``，放行返回判定号。"""
        if scope is None or self._gate is None:
            return ""
        origin = Origin.OWNER_SAID if scope.actor.kind == "owner" else Origin.BUTLER_DRAFTED
        decision = await self._gate().decide(
            GateRequest(
                scope=scope,
                effect=EffectClass.READ_EXTERNAL,
                action="market.fetch_index",
                target=target,
                input_labels=(),
                origin=origin,
                summary="刷新官方市场索引",
                change="none",
            )
        )
        if decision.verdict != "allow":
            return None
        return decision.decision_id

    async def _record_gate(self, scope: Scope | None, decision_id: str | None, *, ok: bool) -> None:
        """记录 ``READ_EXTERNAL`` 过闸结局。"""
        if scope is None or self._gate is None or not decision_id:
            return
        await self._gate().record(
            scope,
            decision_id,
            outcome="done" if ok else "failed",
            receipt_ref=None,
        )

    async def _fetch_remote_index(self, scope: Scope | None) -> SignedMarketIndex | None:
        """匿名拉取并验签远端 ``index.json``；304 复用缓存，网络不可达回退缓存，篡改必抛错。"""
        if not self._index_url:
            return self._last_remote_index
        etag, cached = await self._load_cached(scope)
        _, host = await validate_market_url(
            self._index_url, allowed_hosts=self._allowed_hosts, resolver=self._resolver
        )
        decision_id = await self._gate_read_external(scope, host)
        if decision_id is None:
            return cached
        try:
            resp = await _fetch_anonymous_bytes(
                self._index_url,
                http_client=self._http,
                allowed_hosts=self._allowed_hosts,
                resolver=self._resolver,
                timeout_seconds=self._timeout,
                accept="application/json",
                etag=etag,
                max_bytes=self._max_archive_bytes,
            )
        except (httpx.HTTPError, OSError, TimeoutError) as exc:
            await self._record_gate(scope, decision_id, ok=False)
            logger.warning("拉取官方市场索引失败，回退至本地缓存与离线镜像：%s", exc)
            return cached
        if resp.status_code == 304 and cached is not None:
            await self._record_gate(scope, decision_id, ok=True)
            self._last_remote_index = cached
            return cached
        if resp.status_code != 200:
            await self._record_gate(scope, decision_id, ok=False)
            logger.warning("官方市场返回状态码 %s，回退至本地缓存与离线镜像", resp.status_code)
            return cached
        try:
            raw_doc = json.loads(resp.body.decode("utf-8"))
        except (UnicodeDecodeError, ValueError) as exc:
            await self._record_gate(scope, decision_id, ok=False)
            raise SignatureTamperedError(f"市场索引不是合法 JSON：{exc}") from exc
        if not isinstance(raw_doc, dict):
            await self._record_gate(scope, decision_id, ok=False)
            raise SignatureTamperedError("市场索引顶层必须是 JSON 对象")
        try:
            verified = verify_index_document(raw_doc, official_keys=self._official_keys)
        except SignatureTamperedError:
            await self._record_gate(scope, decision_id, ok=False)
            raise
        await self._record_gate(scope, decision_id, ok=True)
        new_etag = resp.headers.get("etag")
        self._last_remote_index = verified
        await self._save_cached(scope, etag=new_etag, raw_doc=raw_doc)
        return verified

    async def load_snapshot(self, scope: Scope | None = None) -> CatalogSnapshot:
        """合并远端已验签索引与离线 ``mirror_dirs``，返回完整市场快照。"""
        releases: dict[tuple[str, str], ResolvedRelease] = {}
        revoked: list[RevokedEntry] = []
        if self._mirror_dirs:
            mirror_releases, mirror_revoked = await anyio.to_thread.run_sync(
                lambda: scan_mirror_dirs_sync(
                    self._mirror_dirs,
                    official_keys=self._official_keys,
                    max_archive_bytes=self._max_archive_bytes,
                    kernel_version=self._kernel_version,
                )
            )
            releases.update(mirror_releases)
            revoked.extend(mirror_revoked)
        remote = await self._fetch_remote_index(scope)
        if remote is not None:
            revoked.extend(remote.revoked)
            for entry in remote.entries:
                key = (entry.listing.plugin_id, entry.listing.version)
                local_path = releases[key].local_path if key in releases else None
                releases[key] = ResolvedRelease(
                    listing=entry.listing,
                    signature=entry.signature,
                    uses=entry.uses,
                    local_path=local_path,
                )
        return CatalogSnapshot(releases=releases, revoked=tuple(revoked))

    async def download_archive(self, release: ResolvedRelease) -> bytes:
        """获取官方归档字节：有本地镜像优先读盘，否则走匿名 HTTPS 下载。"""
        if release.local_path is not None and release.local_path.is_file():
            data = await anyio.to_thread.run_sync(release.local_path.read_bytes)
            if len(data) > self._max_archive_bytes:
                raise PluginUnsafeError(
                    f"离线镜像归档超过上限 {self._max_archive_bytes} 字节",
                    ("归档体积超过上限",),
                )
            return data
        resp = await _fetch_anonymous_bytes(
            release.listing.download_url,
            http_client=self._http,
            allowed_hosts=self._allowed_hosts,
            resolver=self._resolver,
            timeout_seconds=self._timeout,
            accept="application/zip, application/octet-stream",
            max_bytes=self._max_archive_bytes,
        )
        if resp.status_code != 200:
            raise InvalidRequestError(
                f"下载官方插件归档失败（HTTP {resp.status_code}）：{release.listing.plugin_id}"
            )
        return resp.body


__all__ = [
    "MARKET_CACHE_COLLECTION",
    "CatalogSnapshot",
    "HostResolver",
    "HttpResponse",
    "HttpxMarketHttpClient",
    "MarketHttpClient",
    "MarketIndexClient",
    "ResolvedRelease",
    "default_resolver",
    "validate_market_url",
]
