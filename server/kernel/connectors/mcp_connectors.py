"""MCP 类连接器：``stdio`` 与 ``remote`` 两种传输的启动、列工具与调用。

- ``stdio``：平台启动业务包声明的 MCP server 进程。只用内核稳定层的 ``McpStdioClient``；
  进程经执行器起在这个运行时的连接器沙盒里（只读业务包目录、只写连接器自己的工作目录、
  可出网，见 ``sandbox.py``），不会退回到在平台节点上直接起。
- ``remote``：部署在别处、经 MCP Streamable HTTP 访问的 MCP server（``remote_mcp.py``）。
  不进沙盒，它本来就是一次网络调用。

两者共用一套启动流程（``open_mcp``）：建连、列工具、核对清单声明的工具都在、按白名单筛出
工具。失败统一归为运行时不可用：返回的提示只带异常类型（异常文本可能含有凭据），日志里记
按值脱敏后的排障线索。闸门与分派在 ``connectors.py``。
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Protocol

import taifeng

from server.kernel.connectors.http_api import ConnectorCallError
from server.kernel.connectors.package_secrets import package_secret
from server.kernel.errors import (
    PackageInvalidError,
    PlatformError,
    RuntimeUnavailableError,
    SecretMissingError,
)
from server.kernel.redaction import head, redact, tail
from spec.localization import display_name_for

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

    from server.kernel.connectors.connector_process import ObservingExecutor
    from server.kernel.secrets import SecretVault
    from spec.manifest import ConnectorSpec

logger = logging.getLogger(__name__)

# 动态链接器读取的变量前缀，不分大小写。纵深防御：这类变量可能影响沙盒外的启动程序（视后端
# 而定），一律拒绝。规范校验里有同一道检查；这里再拦一次，挡住规范加上这道检查之前发布的包，
# 以及绕过规范构造出来的清单
_LOADER_ENV_PREFIXES = ("LD_", "DYLD_")

_MAX_OUTPUT_CHARS = 64 * 1024

# 排障日志里记连接器 stderr 的末尾多少字符（脱敏之后再截）
_LOGGED_STDERR_CHARS = 2048
# 排障日志里记异常文本的开头多少字符（脱敏之后再截）
_LOGGED_ERROR_CHARS = 2048
# 交给模型与审计的错误文本上限（脱敏之后再截）
MAX_ERROR_CHARS = 4096
# 启动失败时等进程退出片刻，让退出码与最后的 stderr 落定
_SETTLE_SECONDS = 1.0
# 内核在连接断开（多半是进程退出）时抛的 McpToolError 码；见 taifeng stdio 客户端
_DISCONNECTED_CODE = -32000

# 一次调用的实现：参数 → (给模型看的文本, 是否出错)
Invoke = Callable[[dict[str, Any]], Awaitable[tuple[str, bool]]]


def truncate(text: str) -> str:
    """给模型看的文本有上限，超出部分截掉并说明。要脱敏的文本须先脱敏再截。"""
    if len(text) > _MAX_OUTPUT_CHARS:
        return text[:_MAX_OUTPUT_CHARS] + f"\n…[共 {len(text)} 字符，已截断]"
    return text


def described(exc: BaseException, text: str) -> str:
    """一段排障线索：异常类型加（已脱敏的）文本的 repr，文本截到前约 2 KiB。

    用 repr 写出，外部输出里的换行不会在日志里伪造出新的一行；截取在脱敏之后。
    """
    if not text:
        return type(exc).__name__
    return f"{type(exc).__name__}: {head(text, _LOGGED_ERROR_CHARS)!r}"


def unexpected_failure(exc: BaseException) -> str:
    """没预料到的调用失败交给模型与审计的文本：只有异常类型，异常文本里是什么说不准。"""
    return f"连接器的响应无法处理：{type(exc).__name__}"


def render_text(result: Mapping[str, Any]) -> tuple[str, bool]:
    """把 MCP 调用结果拼成文本（不截断），返回 ``(文本, 是否出错)``。

    非文本内容给出占位，不静默丢弃。要脱敏的调用方先拿全文脱敏，再 ``truncate``：先截再换，
    截断处正好切开一个密钥时，前半截就认不出来了。
    """
    parts: list[str] = []
    content = result.get("content")
    for block in content if isinstance(content, list) else []:
        if not isinstance(block, dict):
            continue
        kind = block.get("type")
        if kind == "text" and isinstance(block.get("text"), str):
            parts.append(block["text"])
        else:
            parts.append(f"[{kind or '未知'} 内容，未展示]")
    structured = result.get("structuredContent")
    if structured is not None and not parts:
        parts.append(json.dumps(structured, ensure_ascii=False))
    return "\n".join(parts), bool(result.get("isError"))


def render_result(result: Mapping[str, Any]) -> tuple[str, bool]:
    """把 MCP 调用结果整理成给模型看的文本（拼好再截到上限）。"""
    text, is_error = render_text(result)
    return truncate(text), is_error


@dataclass(frozen=True)
class McpTool:
    """MCP server 列出的、在白名单内的一个工具。"""

    name: str
    description: str
    input_schema: dict[str, Any]
    invoke: Invoke


class McpRun(Protocol):
    """一个 MCP 类连接器的运行实例：排障线索、调用、关闭。建连由 ``open_mcp`` 的参数给出。"""

    name: str

    async def diagnostics(self, exc: BaseException | None, *, settle: bool = False) -> str:
        """脱敏后的排障线索。``settle`` 表示先等底层进程退出片刻（对没有进程的实现无意义）。"""
        ...

    def invoker(self, tool: str) -> Invoke:
        """调用某个工具的函数。须在建连成功之后调用。"""
        ...

    async def close(self) -> None:
        """关闭连接器；启动没走完的也要收拾干净。"""
        ...


async def _list_mcp_tools(
    connect: Callable[[], Awaitable[taifeng.McpClient]],
) -> dict[str, dict[str, Any]]:
    """建连并列出全部工具：工具名 → 元数据。"""
    client = await connect()
    return {str(tool["name"]): tool for tool in await client.list_tools() if "name" in tool}


async def open_mcp(
    run: McpRun,
    spec: ConnectorSpec,
    connect: Callable[[], Awaitable[taifeng.McpClient]],
    *,
    timeout: float,
    observe: Callable[[dict[str, dict[str, Any]]], None] | None = None,
) -> list[McpTool]:
    """建连、列工具、核对清单声明的工具都在，返回白名单内的工具。

    ``run`` 须在调用之前登记到收尾列表里：启动到一半失败（含超过启动时限被取消），
    已经起来的进程或连接都由那里的 ``close()`` 收拾。

    Raises:
        PlatformError: 平台侧的失败（例如建连途中密钥被删掉），原样上抛。
        RuntimeUnavailableError: 起不来、握手或列工具失败、超过启动时限，或 server 没有提供
            清单里声明的工具。
    """
    try:
        listed = await asyncio.wait_for(_list_mcp_tools(connect), timeout=timeout)
    except PlatformError:
        raise
    except Exception as exc:
        # 外部 server 的失败方式不可穷举（起不来、握手超时、协议版本不符、列不出工具……），
        # 统一归为运行时不可用。返回的提示只带异常类型：异常文本可能含有注入进去的凭据。
        # 日志里记按值脱敏后的排障线索；不带原异常（from None），免得别处打印堆栈时
        # 把未脱敏的异常文本带出去
        logger.error("连接器 %s 启动失败：%s", run.name, await run.diagnostics(exc, settle=True))
        raise RuntimeUnavailableError(
            f"连接器 {spec.name!r} 启动失败：{type(exc).__name__}"
        ) from None
    if observe is not None:
        observe(listed)
    missing = [tool.name for tool in spec.tools if tool.name not in listed]
    if missing:
        logger.error(
            "连接器 %s 缺少声明的工具 %s：%s",
            run.name,
            ", ".join(missing),
            await run.diagnostics(None),
        )
        raise RuntimeUnavailableError(
            f"连接器 {spec.name!r} 没有提供清单里声明的工具：{', '.join(missing)}"
        )
    found: list[McpTool] = []
    for name, meta in listed.items():
        if not spec.allows(name):
            continue
        schema = meta.get("inputSchema")
        found.append(
            McpTool(
                name=name,
                description=str(meta.get("description") or f"{spec.name} / {name}"),
                input_schema=schema if isinstance(schema, dict) else {"type": "object"},
                invoke=run.invoker(name),
            )
        )
    return found


def format_missing_secret_error(
    exc: SecretMissingError, spec: ConnectorSpec,
) -> SecretMissingError:
    """按连接器清单构造含密钥名、所属连接器与可解锁能力名的结构化缺失密钥反馈。"""
    marker = f"（连接器 {spec.name}）"
    if marker in exc.message:
        return exc
    unlocks = [
        display_name_for(tool.display_name, "zh-CN") or tool.name
        for tool in spec.tools
    ]
    unlock_note = f"（配置后可解锁：{'、'.join(unlocks[:6])}）" if unlocks else ""
    return SecretMissingError(
        f"{exc.message}{marker}{unlock_note}；可在工作台配置该密钥后获得完整能力。"
    )


async def stdio_environment(
    spec: ConnectorSpec, *, base_env: Mapping[str, str], tenant_id: str, vault: SecretVault
) -> tuple[dict[str, str], tuple[str, ...]]:
    """stdio 连接器进程的完整环境：基础环境加清单声明的变量，密钥在此解析成明文。

    Returns:
        完整环境，以及其中的密钥明文（排障日志按它们脱敏）。

    Raises:
        PackageInvalidError: 清单要设置动态链接器变量（``LD_*``、``DYLD_*``）。
        SecretMissingError: 引用的密钥尚未配置。
    """
    blocked = sorted(name for name in spec.env if name.upper().startswith(_LOADER_ENV_PREFIXES))
    if blocked:
        raise PackageInvalidError(
            f"连接器 {spec.name!r} 的 env 不能设置动态链接器变量（LD_*、DYLD_*）："
            f"{', '.join(blocked)}；这类变量可能影响沙盒外的启动程序（视后端而定），一律拒绝"
        )
    env = dict(base_env)
    secrets: list[str] = []
    for name, item in spec.env.items():
        if item.secret is not None:
            try:
                env[name] = await package_secret(vault, tenant_id, item.secret)
            except SecretMissingError as exc:
                raise format_missing_secret_error(exc, spec) from exc
            secrets.append(env[name])
        else:
            assert item.value is not None
            env[name] = item.value
    return env, tuple(secrets)


@dataclass
class StdioRun:
    """一个 stdio 连接器的进程、客户端与排障线索。

    Attributes:
        name: 连接器名。
        secrets: 这次注入给它的密钥明文，日志与错误文本按它们脱敏。
        observer: 起它的执行器（记下进程与 stderr 末尾）。
        client: 握手成功后的客户端；启动没走完时为 None（进程可能已经起来了）。
    """

    name: str
    secrets: tuple[str, ...]
    observer: ObservingExecutor
    client: taifeng.McpStdioClient | None = None

    def redact(self, text: str) -> str:
        """按这个连接器的密钥脱敏。"""
        return redact(text, self.secrets)

    async def spawn(
        self, command: Sequence[str], *, env: dict[str, str], cwd: str, request_timeout: float
    ) -> taifeng.McpStdioClient:
        """起进程、握手。握手一成功就把客户端记下来，之后的失败由 ``close()`` 关掉它。"""
        self.client = await taifeng.McpStdioClient.spawn(
            list(command),
            env=env,
            cwd=cwd,
            executor=self.observer,
            request_timeout_seconds=request_timeout,
        )
        return self.client

    async def diagnostics(self, exc: BaseException | None, *, settle: bool = False) -> str:
        """脱敏后的排障线索：异常文本、退出码（拿得到的话）、stderr 末尾约 2 KiB。

        各段都用 repr 写出，连接器输出里的换行不会在日志里伪造出新的一行。

        Args:
            exc: 这次失败的异常。
            settle: 先等进程退出片刻（至多 ``_SETTLE_SECONDS``）再取退出码与 stderr。
        """
        parts: list[str] = []
        if exc is not None:
            parts.append(described(exc, self.redact(str(exc))))
        process = self.observer.process
        if process is None:
            return "；".join([*parts, "进程没有起来"])
        if settle and process.returncode is None:
            # 进程还没退出（例如卡在握手上）就不再等：退出码记「未退出」，这不是错误
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(asyncio.shield(process.wait()), timeout=_SETTLE_SECONDS)
        code = process.returncode
        parts.append("退出码 " + ("未退出" if code is None else str(code)))
        stderr = tail(self.redact(process.stderr_text()), _LOGGED_STDERR_CHARS)
        parts.append(f"stderr 末尾 {stderr!r}")
        return "；".join(parts)

    def invoker(self, tool: str) -> Invoke:
        """调用这个连接器的某个工具。须在握手成功之后调用。

        调用失败（工具报错、请求超时、进程退出断开……）时，日志记脱敏后的排障线索；交给
        模型与审计的文本同样按值脱敏（``ConnectorCallError``）。没预料到的异常（内核解析
        响应时冒出的 ValueError 之类）也在这里接住，交出去的只有异常类型。
        """
        client = self.client
        assert client is not None

        async def invoke(args: dict[str, Any]) -> tuple[str, bool]:
            try:
                result = await client.call_tool(tool, args)
            except (taifeng.McpToolError, RuntimeError, OSError) as exc:
                # 连接断开多半是进程退出了：等它片刻，好记下退出码与遗言。内核把断开报成
                # McpToolError(-32000)，也要等；否则能否记到退出码取决于进程退得快不快
                # （CI 的 Python 3.13 上偶发「退出码 未退出」）。服务端自己回的业务错误不等。
                settle = (not isinstance(exc, taifeng.McpToolError)
                          or exc.code == _DISCONNECTED_CODE)
                logger.warning(
                    "连接器 %s 的工具 %s 调用失败：%s",
                    self.name,
                    tool,
                    await self.diagnostics(exc, settle=settle),
                )
                raise ConnectorCallError(head(self.redact(str(exc)), MAX_ERROR_CHARS)) from None
            except Exception as exc:
                logger.warning(
                    "连接器 %s 的工具 %s 调用失败：%s", self.name, tool, await self.diagnostics(exc)
                )
                raise ConnectorCallError(unexpected_failure(exc)) from None
            return render_result(result)

        return invoke

    async def close(self) -> None:
        """关闭连接器：有客户端就关客户端（它会等进程退出）；启动没走完的直接强杀进程。

        启动被取消（例如启动时限到了）时内核不会关掉已经起来的进程，只能在这里强杀。
        """
        if self.client is not None:
            await self.client.close()
        else:
            await self.observer.kill()


__all__ = [
    "MAX_ERROR_CHARS",
    "Invoke",
    "McpRun",
    "McpTool",
    "StdioRun",
    "described",
    "format_missing_secret_error",
    "open_mcp",
    "render_result",
    "render_text",
    "stdio_environment",
    "truncate",
    "unexpected_failure",
]
