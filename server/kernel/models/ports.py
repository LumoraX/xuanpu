"""模型网关与用量的端口（规范第 7.2 节，真实现归 L10）。

管家与匠人调模型都经 ``ModelGateway``（或给 taifeng 引擎用的 ``MeteredModelClients``）；每次调用先
过闸门（R7 问 ``UsageBudget.admit``），结束后记用量。用途（``UsagePurpose``）决定快到上限时停不停：
主动工作与查证先停，主人交代的事永远不停。

``ModelRequest`` 等值类型一律冻结 dataclass；标注里用到的类型都在运行时导入，
``typing.get_type_hints`` 能解析。
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence  # noqa: TC003 —— get_type_hints 运行时解析
from dataclasses import dataclass
from decimal import Decimal  # noqa: TC003 —— get_type_hints 运行时解析
from enum import StrEnum
from typing import TYPE_CHECKING, Any, Literal, Protocol

from server.kernel.errors import PlatformError
from server.kernel.scope import Label  # noqa: TC001 —— get_type_hints 运行时解析

if TYPE_CHECKING:
    import taifeng

    from server.kernel.scope import Scope

BudgetState = Literal["normal", "near_cap", "over_cap"]
"""本月用量的状态：正常、快到上限、已超上限。"""


class UsagePurpose(StrEnum):
    """用途决定快到上限时停不停（产品目标第 5 节）。"""

    OWNER_TASK = "owner_task"
    """主人交代的事，及其回报、对主人承诺的跟进、等主人定的事：永远不停（要带 commission_id）。"""
    PROACTIVE = "proactive"
    """晨报、定时检查：快到上限先停。"""
    VERIFICATION = "verification"
    """查证：快到上限先停。"""
    ARTISAN = "artisan"
    """匠人干活。"""
    ONBOARDING = "onboarding"
    """初次见面的引导。"""
    INDEXING = "indexing"
    """给语义检索建索引、把查询文字向量化：快到上限先停，退回文本检索（契约稿第 8.2 节）。"""


STOPPED_NEAR_CAP: frozenset[UsagePurpose] = frozenset(
    {UsagePurpose.PROACTIVE, UsagePurpose.VERIFICATION, UsagePurpose.INDEXING})
"""从 ``near_cap`` 起不再放行的用途；其余用途永远放行。"""


@dataclass(frozen=True)
class ModelRequest:
    """一次模型调用的请求。

    Attributes:
        tier: 档位：快、均衡、深。
        messages: 对话消息。
        tools: 可用工具的描述。
        web_search: 用模型自带的联网搜索。
        max_output_tokens: 输出上限。
        input_labels: 用到的数据的标签，原样进 ``GateRequest``；有 ``sensitivity="secret"`` 的，
            网关抛 ``SecretInputRefused``，什么都不发。
    """

    tier: Literal["fast", "balanced", "deep"]
    messages: Sequence[Mapping[str, Any]]
    tools: Sequence[Mapping[str, Any]] = ()
    web_search: bool = False
    max_output_tokens: int | None = None
    input_labels: tuple[Label, ...] = ()


@dataclass(frozen=True)
class Usage:
    """一次调用的用量。"""

    input_tokens: int
    output_tokens: int
    cost_estimate: Decimal


@dataclass(frozen=True)
class ModelResponse:
    """一次模型调用的结果。

    Attributes:
        text: 模型的文字回答。
        tool_calls: 模型要调的工具。
        citations: 联网搜索的来源。
        usage: 用量。
    """

    text: str
    tool_calls: list[dict[str, Any]]
    citations: list[str]
    usage: Usage


@dataclass(frozen=True)
class ProviderInfo:
    """主人配的模型服务商；没配密钥时 ``configured=False``，``provider()`` 不抛错。"""

    configured: bool
    provider: str | None
    display_name: str | None
    models: Mapping[str, str]
    """档位 → 模型名。"""
    supports_web_search: bool
    key_hint: str | None
    """如 ``sk-…a1b2``；不回显整把密钥。"""
    base_url_host: str | None


class ModelGateway(Protocol):
    """模型网关：每次调用先过预算与闸门，结束后记用量。"""

    async def complete(self, scope: Scope, request: ModelRequest, *, purpose: UsagePurpose,
                       commission_id: str | None = None) -> ModelResponse:
        """调一次模型。"""
        ...

    async def provider(self, scope: Scope) -> ProviderInfo:
        """主人配的服务商；没配不抛错。"""
        ...


@dataclass(frozen=True)
class BudgetVerdict:
    """预算的放行结论。"""

    allowed: bool
    state: BudgetState
    reason: str


class UsageBudget(Protocol):
    """用量预算：按用途决定放不放行。"""

    async def admit(self, scope: Scope, purpose: UsagePurpose) -> BudgetVerdict:
        """``near_cap`` 起 ``STOPPED_NEAR_CAP`` 里的用途不放行；其余用途永远放行。"""
        ...

    async def state(self, scope: Scope) -> BudgetState:
        """本月用量的状态。"""
        ...


class UsageMeter(Protocol):
    """非模型调用的计量（如独立的搜索服务）。"""

    async def record_search(self, scope: Scope, *, purpose: UsagePurpose, provider: str,
                            calls: int = 1, cost_estimate: Decimal | None,
                            commission_id: str | None = None) -> None:
        """记一次（或几次）搜索。"""
        ...


class MeteredModelClients(Protocol):
    """给 taifeng 引擎用的模型客户端：每次 stream 先过预算与闸门，结束后记用量。"""

    def client(self, scope: Scope, *, tier: str, purpose: UsagePurpose,
               commission_id: str | None = None) -> taifeng.ModelClient:
        """造一个计量过的客户端。"""
        ...


class ModelError(PlatformError):
    """模型调用出错的共同基类。"""

    code = "model_error"
    status = 502


class ModelNotConfigured(ModelError):  # noqa: N818 —— 名字由规范定
    """主人还没配模型密钥。"""

    code = "model_not_configured"
    status = 409


class ModelKeyRejected(ModelError):  # noqa: N818 —— 名字由规范定
    """服务商拒绝了这把密钥。"""

    code = "model_key_rejected"
    status = 401


class ModelProviderUnavailable(ModelError):  # noqa: N818 —— 名字由规范定
    """服务商暂时不可用。"""

    code = "model_provider_unavailable"
    status = 503


class WebSearchUnsupported(ModelError):  # noqa: N818 —— 名字由规范定
    """这个模型不支持联网搜索。"""

    code = "web_search_unsupported"
    status = 409


class SecretInputRefused(ModelError):  # noqa: N818 —— 与规范里其余错误同一套命名
    """请求的 ``input_labels`` 里有 ``sensitivity="secret"``：secret 的数据不发给模型。

    网关在过闸、调用之前就拒绝，什么都不发出去，也不记用量。
    """

    code = "model_secret_input_refused"
    status = 403


def refuse_secret_inputs(request: ModelRequest) -> None:
    """``input_labels`` 里有 secret 就抛 ``SecretInputRefused``；各网关实现在调用前都先调它。"""
    if any(label.sensitivity == "secret" for label in request.input_labels):
        raise SecretInputRefused("这次调用用到了标为 secret 的数据，不能发给模型")


class EmbeddingUnavailable(ModelError):  # noqa: N818 —— 名字由契约稿第 8.2 节定
    """没配模型，或这家服务商不提供向量接口。"""

    code = "embedding_unavailable"
    status = 409


class BudgetExceeded(ModelError):  # noqa: N818 —— 名字由规范定
    """用量预算不放行。"""

    code = "budget_exceeded"
    status = 429

    def __init__(self, state: BudgetState, message: str | None = None) -> None:
        """记下预算状态。"""
        super().__init__(message or f"用量预算不放行（{state}）")
        self.state: BudgetState = state


Vector = tuple[float, ...]
"""一段文字的向量（契约稿第 8.2 节）。"""

EMBED_MAX_TEXTS = 64
"""``Embedder.embed`` 一次至多几段文字；超了是调用方的错，抛 ``ValueError``。"""

EMBED_MAX_CHARS = 2000
"""``Embedder.embed`` 每段至多几个字；超了是调用方的错，抛 ``ValueError``。"""


class Embedder(Protocol):
    """把文字变成向量（契约稿第 8.2 节，真实现归 N5）。

    规则：输入带 secret 标签的文字调用方不传；过闸 ``MODEL_CALL``、``purpose``；一次至多
    ``EMBED_MAX_TEXTS`` 段、每段至多 ``EMBED_MAX_CHARS`` 字，超了抛 ``ValueError``；
    不可用时抛 ``EmbeddingUnavailable``；用量计进 ``UsageMeter``。
    """

    async def available(self, scope: Scope) -> bool:
        """这位主人现在能不能向量化。"""
        ...

    async def model(self, scope: Scope) -> str | None:
        """向量出自哪个模型；不可用为 ``None``。"""
        ...

    async def embed(self, scope: Scope, texts: Sequence[str], *,
                    purpose: UsagePurpose) -> list[Vector]:
        """把每段文字变成一个向量，顺序与输入相同。"""
        ...
