"""审计记录的写入。

审计来自三处（ADR 0004 决策 4）：内核事件总线、效应面闸门、控制面操作。三处都经
``AuditLog`` 落到控制面存储；记录只追加。飞书登录流程的记录也算控制面操作，因为那时调用者还没有
身份，单独经 ``login`` 写入。

记录的 ``user_id`` 是它归到哪名员工名下，``actor`` 是谁触发的，两者分开：

- 会话里的一切记录，``user_id`` 都是会话主人，不论是谁触发的：内核事件（事件枢纽按会话记录填）、
  过闸记录（闸门经 ``SubmissionIndex`` 查到，人工拒绝的补记取自会话记录），以及会话上的控制面
  操作——建会话、发消息、送审批结果、停止生成、关闭会话（``control`` 给 ``session``）。管理员或系统
  key 在员工的会话里做的事，``actor`` 是管理员或那把 key，``user_id`` 仍是这名员工；要查「某个
  管理员在别人会话里做了什么」，按 ``actor`` 查；
- 针对某名员工的身份操作——改角色、停用、启用、停用后的收尾失败（``control`` 给 ``user_id``）——
  ``user_id`` 是被操作的这名员工，``actor`` 是谁做的（管理员、API key，或 ``system:<名字>`` 这样的
  平台内部调用者）。按 ``user_id`` 查一名员工，能看到他何时被谁停用；
- 其余与会话无关的控制面操作，``user_id`` 取调用者代表的员工（浏览器登录或代员工调用），API key、
  根凭据与系统调用者为空。

设计 8.2 原写「控制面操作取调用者」，会话上的控制面操作改为取会话主人，见实现计划的对齐表。

写审计不允许悄悄失败：闸门与控制面的记录同步写入，写不进去则操作本身失败；引擎事件
在后台成批写入，写不进去时记错误日志并保留在缓冲里等下一次重试。例外是人工拒绝的补记
（``runtime.gate_audit``）：它在内核确认核销之后才写，那时送回已经交给内核，写不进去记错误
日志并计入补记失败的指标，不让送回失败。

旧审计不留外部内容（规划总览第 1 节第 6 条）：``AuditLog._append`` 对每条记录
再经 ``for_record`` 整理（摘要按原文算，随后统一 ``sanitize``）——

- 来源为 ``engine``、``gate`` 的记录，任意深度的内容键（``CONTENT_KEYS``：output、result、
  content、body、arguments、input、response、snippet、page）的值换成摘要 ``{"sha256", "chars"}``；
- 所有来源超过 ``MAX_PLAIN``（256）字的字符串换成摘要；``control``、``login`` 的 ``result`` 等
  是平台状态，不当内容键；
- 对话例外（``CONVERSATION_EXCEPTIONS``：``message_sent.text``、``turn_text.text``、
  ``assistant_citations.citations``）顶层原样保留，仍受 ``sanitize`` 的 8000 字上限；
- ``turn_suspended`` 是旧 /v1 路径的运行状态（待办详情、续跑要读回），只做 ``sanitize``；
  第 2 波旧路径下线时删掉这个例外。

给了指标（``PlatformMetrics``）时，这里也是两项指标的打点处：每次写失败计一次
``audit_write_failures``；每条过闸记录（闸门的放行与拒绝、人工拒绝的补记都经 ``gate``）按
传输与决定计一次 ``connector_calls``——不论记录写没写成，调用（或拒绝）都已经发生了。
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
import time
from dataclasses import replace
from typing import TYPE_CHECKING, Any

from server.kernel.storage.controlplane.models import AuditRecord

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping

    from server.kernel.owner.tenancy import Principal
    from server.kernel.storage.controlplane.models import SessionRecord
    from server.kernel.storage.controlplane.store import ControlPlaneStore
    from server.kernel.telemetry.metrics import PlatformMetrics

logger = logging.getLogger(__name__)

# 流式增量事件：量大，而且其内容在随后的完成事件与消息记录里都有
STREAMING_KINDS: frozenset[str] = frozenset({"assistant_text", "assistant_reasoning"})
# 含完整提示词与对话正文的事件：只在租户显式开启留痕时写入
SENSITIVE_KINDS: frozenset[str] = frozenset({"llm_request_recorded"})

ANONYMOUS_ACTOR = "anonymous"
"""还没认出是谁的调用者在审计里的 ``actor``（飞书登录失败、还不知道是哪名员工时）。"""

_REDACTED = "[已脱敏]"
# 键名里出现这些整词就当作凭据（按 _ - . 与大小写切词；"input_tokens" 切出的是 "tokens"，不算）
_SENSITIVE_WORDS = frozenset(
    {
        "secret",
        "secrets",
        "password",
        "passwd",
        "token",
        "apikey",
        "authorization",
        "credential",
        "credentials",
    }
)
_MAX_STRING = 8000
_MAX_DEPTH = 8
_WORD_SPLIT = re.compile(r"[^a-z0-9]+")


def _looks_sensitive(key: str) -> bool:
    """键名看起来像是装凭据的。"""
    words = [word for word in _WORD_SPLIT.split(key.lower()) if word]
    if any(word in _SENSITIVE_WORDS for word in words):
        return True
    # api_key / apiKey 切出来是 api + key
    return any(a == "api" and b == "key" for a, b in zip(words, words[1:], strict=False))


def sanitize(value: Any, *, depth: int = 0) -> Any:
    """把事件内容整理成可以落库的 JSON：脱敏、截断、去掉不可序列化的对象。

    按键名脱敏是兜底手段，不是密钥不外泄的依据——依据是明文只在效应面出口解析
    （``server.kernel.secrets``），根本不经过事件。
    """
    if depth > _MAX_DEPTH:
        return "[嵌套过深，已截断]"
    if isinstance(value, dict):
        return {
            # 只脱敏字符串：数字（如 token 用量）不是凭据
            str(key): _REDACTED
            if isinstance(item, str) and _looks_sensitive(str(key))
            else sanitize(item, depth=depth + 1)
            for key, item in value.items()
        }
    if isinstance(value, list | tuple):
        return [sanitize(item, depth=depth + 1) for item in value]
    if isinstance(value, str):
        if len(value) > _MAX_STRING:
            return value[:_MAX_STRING] + f"…[共 {len(value)} 字符，已截断]"
        return value
    if value is None or isinstance(value, bool | int | float):
        return value
    return str(value)


def digest_arguments(arguments: Any) -> str:
    """调用参数的摘要：审计里默认只记摘要，既能对账又不留存参数里的个人信息。"""
    canonical = json.dumps(arguments, ensure_ascii=False, sort_keys=True, default=str)
    return "sha256:" + hashlib.sha256(canonical.encode("utf-8")).hexdigest()


CONTENT_KEYS: frozenset[str] = frozenset(
    {"output", "result", "content", "body", "arguments", "input", "response", "snippet", "page"}
)
"""引擎与过闸记录里装外部内容的键：任意深度，值只留摘要。"""
MAX_PLAIN = 256
"""其余字符串的字数上限：超过的换成摘要。"""
CONVERSATION_EXCEPTIONS: Mapping[str, frozenset[str]] = {
    "message_sent": frozenset({"text"}),
    "turn_text": frozenset({"text"}),
    "assistant_citations": frozenset({"citations"}),
}
"""对话本身：按记录种类列出顶层原样保留的键。"""
_CONTENT_SOURCES: frozenset[str] = frozenset({"engine", "gate"})
_SANITIZE_ONLY_KINDS: frozenset[str] = frozenset({"turn_suspended"})


def digest(value: Any) -> dict[str, Any]:
    """内容的摘要：``sha256`` 与字符数。字符串按 UTF-8 算，其余先规范化成 JSON。"""
    text = (
        value
        if isinstance(value, str)
        else json.dumps(value, ensure_ascii=False, sort_keys=True, default=str)
    )
    return {"sha256": hashlib.sha256(text.encode("utf-8")).hexdigest(), "chars": len(text)}


def _has_string(value: Any) -> bool:
    """容器里（任意深度）有没有字符串叶子；数字与布尔不是凭据。"""
    if isinstance(value, str):
        return True
    if isinstance(value, dict):
        return any(_has_string(item) for item in value.values())
    if isinstance(value, list | tuple):
        return any(_has_string(item) for item in value)
    return False


def _reduce_item(key: str, item: Any, *, content_keys: bool, depth: int) -> Any:
    """一个键值对的整理：敏感键下的字符串与带字符串的容器脱敏、内容键换摘要、其余递归。"""
    if _looks_sensitive(key) and _has_string(item):
        return _REDACTED  # 凭据不进摘要：摘要也能被撞库
    if content_keys and key in CONTENT_KEYS:
        # 非字符串内容先脱敏再算摘要，摘要里不混进任何凭据明文
        return digest(item if isinstance(item, str) else sanitize(item))
    return _reduce(item, content_keys=content_keys, depth=depth)


def _reduce(value: Any, *, content_keys: bool, depth: int = 0) -> Any:
    """递归：内容键的值与超长字符串换成摘要；超过 ``_MAX_DEPTH`` 层的剩余部分整体换成摘要。"""
    if isinstance(value, dict | list | tuple) and depth > _MAX_DEPTH:
        return digest(sanitize(value))
    if isinstance(value, dict):
        return {
            str(key): _reduce_item(str(key), item, content_keys=content_keys, depth=depth + 1)
            for key, item in value.items()
        }
    if isinstance(value, list | tuple):
        return [_reduce(item, content_keys=content_keys, depth=depth + 1) for item in value]
    if isinstance(value, str) and len(value) > MAX_PLAIN:
        return digest(value)
    return value


def for_record(kind: str, data: Mapping[str, Any], *, source: str) -> dict[str, Any]:
    """把一条审计记录的内容整理成落库的样子：先 ``sanitize``，再把外部内容换成摘要。

    Args:
        kind: 记录种类，决定对话例外与整条例外。
        data: 记录内容。
        source: 记录来源；只有 ``engine``、``gate`` 按内容键换摘要。

    敏感键（``api_key``、``password`` 等）下的字符串一律是 ``[已脱敏]``，不算摘要。引擎记录经
    事件枢纽（``runtime/events.py``）已先按 8000 字截断，所以那里的 ``chars`` 是截断后文本的
    长度；原文仍然不落库。
    """
    if kind in _SANITIZE_ONLY_KINDS:
        return dict(sanitize(dict(data)))
    keep = CONVERSATION_EXCEPTIONS.get(kind, frozenset())
    content_keys = source in _CONTENT_SOURCES
    # 先按原文算摘要（字符数是原文的），再 sanitize：摘要里没有可脱敏的内容
    reduced = {
        key: item if key in keep
        else _reduce_item(key, item, content_keys=content_keys, depth=1)
        for key, item in data.items()
    }
    return dict(sanitize(reduced))


class AuditLog:
    """审计写入口。"""

    def __init__(
        self,
        store: ControlPlaneStore,
        *,
        now: Callable[[], float] = time.time,
        metrics: PlatformMetrics | None = None,
    ) -> None:
        """
        Args:
            store: 控制面存储。
            now: 取当前时间的函数，测试时可替换。
            metrics: 平台指标；None 不打点。
        """
        self._store = store
        self._now = now
        self._metrics = metrics

    async def _append(self, records: list[AuditRecord]) -> int:
        """写入记录。写失败计一次指标，异常原样上抛。"""
        try:
            return await self._store.append_audit(
                [
                    replace(r, data=for_record(r.kind, r.data, source=r.source))
                    for r in records
                ]
            )
        except Exception:
            if self._metrics is not None:
                self._metrics.audit_write_failed()
            raise

    async def control(
        self,
        principal: Principal,
        tenant_id: str,
        kind: str,
        data: dict[str, Any] | None = None,
        *,
        session: SessionRecord | None = None,
        user_id: str | None = None,
    ) -> None:
        """记一条控制面操作。``actor`` 总是调用者。

        Args:
            session: 操作所在的会话。给了就是会话上的操作：``session_id`` 取它，``user_id`` 取会话
                主人（API key 直接建的会话没有主人，为空），不论是谁触发的。
            user_id: 操作针对的员工（改角色、停用、启用这类身份操作）：给了就是 ``user_id`` 取它，
                不论是谁触发的。两者都不给就是一般的控制面操作，``user_id`` 取调用者代表的员工。

        Raises:
            RuntimeError: ``session`` 不属于 ``tenant_id``，或 ``session`` 与 ``user_id`` 同时给了。
                这是调用方的编程错误（会把记录写进别的租户、归错员工），按内部错误处理，不当作
                请求不合法。
        """
        if session is not None and session.tenant_id != tenant_id:
            raise RuntimeError(
                f"会话 {session.session_id!r} 属于租户 {session.tenant_id!r}，"
                f"不能记进租户 {tenant_id!r} 的审计"
            )
        if session is not None and user_id is not None:
            raise RuntimeError("session 与 user_id 只能给一个：会话上的记录归会话主人")
        owner = session.user_id if session is not None else user_id or principal.user_id
        await self._append(
            [
                AuditRecord(
                    tenant_id=tenant_id,
                    source="control",
                    kind=kind,
                    at=self._now(),
                    actor=principal.actor,
                    session_id=session.session_id if session is not None else None,
                    data=data or {},
                    user_id=owner,
                )
            ]
        )

    async def login(
        self, tenant_id: str, kind: str, data: dict[str, Any], *, user_id: str | None
    ) -> None:
        """记一条飞书登录流程里的事件（``login_succeeded``、``login_failed``、``user_created``）。

        登录走完之前调用者还没有身份（没有 ``Principal``），所以单独一个入口：认出了员工的，
        ``actor`` 是 ``user:<user_id>``、``user_id`` 列填他；还没认出是谁的（比如飞书报错、企业
        不符），``actor`` 是 ``anonymous``。来源记为 ``control``。
        """
        await self._append(
            [
                AuditRecord(
                    tenant_id=tenant_id,
                    source="control",
                    kind=kind,
                    at=self._now(),
                    actor=f"user:{user_id}" if user_id is not None else ANONYMOUS_ACTOR,
                    data=data,
                    user_id=user_id,
                )
            ]
        )

    async def gate(
        self,
        tenant_id: str,
        kind: str,
        data: dict[str, Any],
        *,
        session_id: str | None = None,
        user_id: str | None = None,
    ) -> None:
        """记一次过闸。``connector_call`` 先按 ``data`` 里的传输与决定计一次调用，再写。

        Args:
            session_id: 调用归属的会话；闸门查不到时为空。
            user_id: 会话主人（闸门经 ``SubmissionIndex``、人工拒绝的补记经会话记录拿到）。
        """
        if kind == "connector_call" and self._metrics is not None:
            self._metrics.connector_call(str(data["transport"]), str(data["decision"]))
        await self._append(
            [
                AuditRecord(
                    tenant_id=tenant_id,
                    source="gate",
                    kind=kind,
                    at=self._now(),
                    actor="engine",
                    session_id=session_id,
                    data=data,
                    user_id=user_id,
                )
            ]
        )

    async def engine(self, records: list[AuditRecord]) -> int:
        """成批写入引擎事件。"""
        return await self._append(records)


__all__ = [
    "ANONYMOUS_ACTOR",
    "CONTENT_KEYS",
    "CONVERSATION_EXCEPTIONS",
    "MAX_PLAIN",
    "SENSITIVE_KINDS",
    "STREAMING_KINDS",
    "AuditLog",
    "digest",
    "digest_arguments",
    "for_record",
    "sanitize",
]
