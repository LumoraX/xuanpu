"""读网页的真实现 ``GatedWebReader``（设计稿第 5.4 节第 0–7 步；实现 ``WebReader``）。

顺序：

0. ``switch.is_on(scope)`` 为假 → ``off``（不出网、不过闸、不留痕）；
1. ``check_url``（不出网）→ ``scheme`` / ``private_address``；
2. 过闸（``EffectClass.SEARCH``、``action="web.read"``、``change="none"``、``target=None``、``purpose``
   原样；``labels`` 为 ``None`` 时输入标签留空；有外部标签 → ``EXTERNAL_DERIVED``，主人本人 →
   ``OWNER_SAID``，其余 ``BUTLER_DRAFTED``）；不放行 → ``gate_denied``，一次连接都不发；
3. 取页：每读一次新开 ``httpcore.AsyncConnectionPool(network_backend=GuardedBackend(...))``，读完关；
   httpcore 不读环境代理、不存 Cookie；请求头只有 ``Host``、``User-Agent``、``Accept``、``Accept-Encoding``；
4. 重定向自己跟，至多 ``max_redirects`` 跳；``Location`` 按当前网址绝对化（相对、协议相对都算），每跳
   重走 ``check_url``，连接时 ``GuardedBackend`` 复核解析出的地址；超过 → ``http_error``（最后一跳的状态码）；
5. 上限：整次取页（解析、连接、所有跳、收完）``anyio.fail_after(timeout)`` → ``timeout``；
   ``Content-Length`` 超 ``max_bytes`` 不收正文 → ``too_large``；边收边数；``gzip``/``deflate`` 用
   ``zlib.decompressobj`` 分段解、解压后同样封顶；其它编码 → ``not_text``；只收 ``text/html``、
   ``application/xhtml+xml``、``text/plain``；非 2xx → ``http_error``；
6. 抽正文（``extract.py``）：html 正文不足 200 字 → ``needs_script`` / ``not_text``；``text/plain`` 不设
   200 字门槛，只要非空；
7. 交回 ``Observation``，``Gate.record(done)``；第 3–6 步任何拒绝、异常或被取消都记 ``failed``（屏蔽
   取消、限时 5 秒）。

``summary``：没有标题时就是正文前 ``text_chars`` 字；有标题时是「标题、换行、正文」整体截到
``text_chars`` 字（正文本来就以标题开头时不重复）。

连接或解析失败（对方连不上、协议错、解析不出地址）没有专门的原因，记 ``http_error``、不带状态码。
未做：同一主机每秒至多 1 次请求（设计稿第 7 节第 6 问）本层没有做，由调用方（匠人联网代理的每派工
次数上限）兜着；要做时加在第 3 步之前。
"""

from __future__ import annotations

import hashlib
import logging
import zlib
from dataclasses import dataclass
from typing import TYPE_CHECKING, Literal
from urllib.parse import quote, urljoin

import anyio
import httpcore

from plugins.connections.web.addresses import check_url, host_of
from plugins.connections.web.egress import GuardedBackend
from plugins.connections.web.extract import Page, extract_page, judge_text, plain_page
from server.kernel.connectors.sources import Observation
from server.kernel.connectors.web import WebReadRefused
from server.kernel.gate.ports import EffectClass, GateRequest, Origin
from server.kernel.scope import Label

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence
    from datetime import datetime
    from urllib.parse import SplitResult

    from plugins.connections.web.egress import Resolver
    from server.kernel.connectors.web import SearchSwitch
    from server.kernel.gate.ports import Gate
    from server.kernel.models.ports import UsagePurpose
    from server.kernel.scope import Scope

_log = logging.getLogger(__name__)

USER_AGENT = "XuanpuReader/1.0"
ACCEPT = "text/html,application/xhtml+xml,text/plain;q=0.9"
ACCEPT_ENCODING = "gzip, deflate"
_TEXT_TYPES = frozenset({"text/html", "application/xhtml+xml", "text/plain"})
_REDIRECTS = frozenset({301, 302, 303, 307, 308})
_PATH_SAFE = "/%:@!$&'()*+,;=-._~"
_RECORD_SECONDS = 5.0
_NETWORK_ERRORS = (httpcore.NetworkError, httpcore.ProtocolError, httpcore.TimeoutException,
                   httpcore.UnsupportedProtocol)


@dataclass(frozen=True)
class _Fetched:
    """取到的一页：最终网址、解码后的正文、是不是 html。"""

    url: str
    body: str
    html: bool


class _Body:
    """边收边数的正文：原始字节与解压后的字节都不超过 ``max_bytes``。"""

    def __init__(self, max_bytes: int, encoding: Literal["gzip", "deflate"] | None) -> None:
        """``encoding`` 为空不解压。"""
        self._max = max_bytes
        self._raw = 0
        self._size = 0
        self._parts: list[bytes] = []
        wbits = {"gzip": 16 + zlib.MAX_WBITS, "deflate": zlib.MAX_WBITS}
        self._zlib = None if encoding is None else zlib.decompressobj(wbits[encoding])

    def feed(self, chunk: bytes) -> None:
        """收一块；超限抛 ``too_large``，压缩数据坏了抛 ``not_text``。"""
        self._raw += len(chunk)
        if self._raw > self._max:
            raise WebReadRefused("too_large")
        if self._zlib is None:
            self._add(chunk)
            return
        data = chunk
        try:
            while data:
                # 每次至多多解 1 字节过上限，压缩炸弹在上限处就停
                self._add(self._zlib.decompress(data, self._max - self._size + 1))
                data = self._zlib.unconsumed_tail
        except zlib.error as exc:
            raise WebReadRefused("not_text", message="压缩数据坏了") from exc

    def finish(self) -> bytes:
        """收完：冲出解压器里剩下的，交回全部字节。"""
        if self._zlib is not None:
            try:
                self._add(self._zlib.flush(self._max - self._size + 1))
            except zlib.error as exc:
                raise WebReadRefused("not_text", message="压缩数据坏了") from exc
            if not self._zlib.eof:
                raise WebReadRefused("not_text", message="压缩数据不完整")
        return b"".join(self._parts)

    def _add(self, data: bytes) -> None:
        """记下一段解出来的字节；超限抛 ``too_large``。"""
        self._size += len(data)
        if self._size > self._max:
            raise WebReadRefused("too_large")
        self._parts.append(data)


def _header(response: httpcore.Response, name: bytes) -> str | None:
    """取一个回应头（同名多个用逗号连起来）；没有交回 ``None``。"""
    values = [v.decode("latin-1") for k, v in response.headers if k.lower() == name]
    return ", ".join(values) if values else None


def _encoding(response: httpcore.Response) -> Literal["gzip", "deflate"] | None:
    """``Content-Encoding``：没有或 identity 不解；gzip、deflate 自己解；其它 → ``not_text``。"""
    value = (_header(response, b"content-encoding") or "").strip().casefold()
    if value in ("", "identity"):
        return None
    if value in ("gzip", "x-gzip"):
        return "gzip"
    if value == "deflate":
        return "deflate"
    raise WebReadRefused("not_text", message=f"不认识的压缩方式 {value}")


def _media(response: httpcore.Response) -> tuple[str, str | None]:
    """``Content-Type`` 的类型与字符集；不是三种文本类型 → ``not_text``。"""
    raw = _header(response, b"content-type") or ""
    media, *params = [p.strip() for p in raw.split(";")]
    media = media.casefold()
    if media not in _TEXT_TYPES:
        raise WebReadRefused("not_text", message=f"不是网页或文本（{media or '没有类型'}）")
    charset = None
    for param in params:
        key, _, value = param.partition("=")
        if key.strip().casefold() == "charset":
            charset = value.strip().strip('"') or None
    return media, charset


def _content_length(response: httpcore.Response, max_bytes: int) -> None:
    """``Content-Length`` 超上限就不收正文 → ``too_large``；写坏了 → ``http_error``。"""
    value = _header(response, b"content-length")
    if value is None:
        return
    try:
        length = int(value.split(",")[0].strip())
    except ValueError as exc:
        raise WebReadRefused("http_error", http_status=response.status,
                             message="Content-Length 写坏了") from exc
    if length > max_bytes:
        raise WebReadRefused("too_large")


def _decode(data: bytes, charset: str | None) -> str:
    """按字符集解码；没给字符集按 UTF-8（坏字节换成替换符）；不认识的字符集 → ``not_text``。"""
    try:
        return data.decode(charset or "utf-8", errors="replace")
    except LookupError as exc:
        raise WebReadRefused("not_text", message=f"不认识的字符集 {charset}") from exc


def _origin(scope: Scope, labels: tuple[Label, ...]) -> Origin:
    """标签里有外部内容 → 外来引出；主人本人 → 主人说的；其余 → 管家拟的。"""
    if any(label.trust == "external" for label in labels):
        return Origin.EXTERNAL_DERIVED
    actor = scope.actor
    owner = actor.kind == "owner" and actor.id == scope.owner_id
    return Origin.OWNER_SAID if owner else Origin.BUTLER_DRAFTED


def _summary(page: Page, chars: int) -> str:
    """标题加正文，整体截到 ``chars`` 字；没有标题或正文已以标题开头时只用正文。"""
    if not page.title or page.text.startswith(page.title):
        return page.text[:chars]
    return f"{page.title}\n{page.text}"[:chars]


class GatedWebReader:
    """过闸、防内网、封顶的读网页器（实现 ``WebReader``）。"""

    def __init__(self, *, switch: SearchSwitch, gate: Callable[[], Gate],
                 clock: Callable[[], datetime], max_bytes: int, timeout_seconds: float,
                 ports: tuple[int, ...], max_redirects: int, text_chars: int,
                 resolver: Resolver | None = None,
                 backend: httpcore.AsyncNetworkBackend | None = None) -> None:
        """``gate`` 延迟取；``resolver``、``backend`` 缺省用系统解析与 ``httpcore.AnyIOBackend``。"""
        self._switch = switch
        self._gate = gate
        self._clock = clock
        self._max_bytes = max_bytes
        self._timeout = timeout_seconds
        self._ports = ports
        self._max_redirects = max_redirects
        self._text_chars = text_chars
        self._resolver = resolver
        self._backend = backend

    async def read(self, scope: Scope, url: str, *, purpose: UsagePurpose,
                   labels: Sequence[Label] | None = None) -> Observation:
        """读 ``url``；被拒抛 ``WebReadRefused``。"""
        observation, _links = await self.read_page(scope, url, purpose=purpose, labels=labels)
        return observation

    async def read_page(self, scope: Scope, url: str, *, purpose: UsagePurpose,
                        labels: Sequence[Label] | None = None,
                        ) -> tuple[Observation, tuple[str, ...]]:
        """读 ``url``，多交回页面里的链接（给匠人工具记网址账本）。"""
        if not await self._switch.is_on(scope):
            raise WebReadRefused("off")
        parts = check_url(url, ports=self._ports)
        gate = self._gate()
        decision_id = await self._admit(gate, scope, parts, purpose, labels)
        try:
            fetched = await self._fetch(url)
            page = await self._page(fetched)
        except BaseException:
            await self._record_failed(gate, scope, decision_id)
            raise
        observation = Observation(
            source="web", external_id=hashlib.sha256(fetched.url.encode()).hexdigest()[:16],
            kind="page", summary=_summary(page, self._text_chars), ref=fetched.url,
            fetched_at=self._clock(), label=Label(scope.compartment, "external"))
        await gate.record(scope, decision_id, outcome="done", receipt_ref=None)
        return observation, page.links

    async def _admit(self, gate: Gate, scope: Scope, parts: SplitResult,
                     purpose: UsagePurpose, labels: Sequence[Label] | None) -> str:
        """过闸；不放行抛 ``gate_denied``。留痕摘要只有主机，不含路径与查询串。"""
        input_labels = () if labels is None else tuple(labels)
        decision = await gate.decide(GateRequest(
            scope=scope, effect=EffectClass.SEARCH, action="web.read", target=None,
            input_labels=input_labels, origin=_origin(scope, input_labels),
            summary=f"读一个网页（主机 {parts.hostname or ''}）", change="none",
            purpose=purpose))
        if decision.verdict != "allow":
            raise WebReadRefused("gate_denied", message=decision.reason)
        return decision.decision_id

    async def _record_failed(self, gate: Gate, scope: Scope, decision_id: str) -> None:
        """记 ``failed``：屏蔽取消、至多等 5 秒；记不上写日志（原异常照抛）。"""
        with anyio.move_on_after(_RECORD_SECONDS, shield=True) as cancel:
            await gate.record(scope, decision_id, outcome="failed", receipt_ref=None)
        if cancel.cancelled_caught:
            _log.warning("读网页失败后 %s 秒内没记上判定 %s 的结果", _RECORD_SECONDS, decision_id)

    async def _fetch(self, url: str) -> _Fetched:
        """整次取页（解析、连接、所有跳、收完）限时；新开连接池，读完关。"""
        backend = GuardedBackend(resolver=self._resolver, inner=self._backend)
        try:
            with anyio.fail_after(self._timeout):
                async with httpcore.AsyncConnectionPool(network_backend=backend,
                                                        retries=0) as pool:
                    return await self._follow(pool, url)
        except TimeoutError as exc:
            raise WebReadRefused("timeout") from exc
        except _NETWORK_ERRORS as exc:
            raise WebReadRefused("http_error", message="网页连不上或回应坏了") from exc

    async def _follow(self, pool: httpcore.AsyncConnectionPool, url: str) -> _Fetched:
        """自己跟重定向：每跳重走网址检查，至多 ``max_redirects`` 跳。"""
        current = url
        status = 0
        for _hop in range(self._max_redirects + 1):
            parts = check_url(current, ports=self._ports)
            async with pool.stream("GET", _request_url(parts),
                                   headers=_request_headers(parts)) as response:
                status = response.status
                if status not in _REDIRECTS:
                    return await self._take(response, current)
                location = _header(response, b"location")
                if not location:
                    raise WebReadRefused("http_error", http_status=status,
                                         message="重定向没有给去处")
                # 相对路径、协议相对（//host/）都按当前网址绝对化，下一轮整套复核
                current = urljoin(current, location.strip())
        raise WebReadRefused("http_error", http_status=status, message="重定向太多")

    async def _take(self, response: httpcore.Response, url: str) -> _Fetched:
        """收一个最终回应：状态码、类型、编码、长度都过了才边收边数。"""
        if not 200 <= response.status < 300:
            raise WebReadRefused("http_error", http_status=response.status)
        media, charset = _media(response)
        encoding = _encoding(response)
        _content_length(response, self._max_bytes)
        body = _Body(self._max_bytes, encoding)
        async for chunk in response.aiter_stream():
            body.feed(chunk)
        text = _decode(body.finish(), charset)
        return _Fetched(url=url, body=text, html=media != "text/plain")

    async def _page(self, fetched: _Fetched) -> Page:
        """抽正文并判够不够。"""
        page = (await extract_page(fetched.body, fetched.url) if fetched.html
                else plain_page(fetched.body))
        judge_text(page, html=fetched.html)
        return page


def _request_url(parts: SplitResult) -> httpcore.URL:
    """拼 httpcore 的请求网址：主机是规范化后的 IDNA 或 IP，目标是转义过的路径加查询串。"""
    path = quote(parts.path or "/", safe=_PATH_SAFE)
    query = quote(parts.query, safe=_PATH_SAFE + "?") if parts.query else ""
    target = path + (f"?{query}" if query else "")
    return httpcore.URL(scheme=parts.scheme.casefold(), host=host_of(parts),
                        port=parts.port, target=target)


def _request_headers(parts: SplitResult) -> list[tuple[str, str]]:
    """固定的请求头：不带任何主人信息、不带 Cookie。"""
    host = host_of(parts)
    if ":" in host:
        host = f"[{host}]"
    if parts.port is not None:
        host = f"{host}:{parts.port}"
    return [("Host", host), ("User-Agent", USER_AGENT), ("Accept", ACCEPT),
            ("Accept-Encoding", ACCEPT_ENCODING)]
