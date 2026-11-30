"""模型网关：按主人自己的密钥调一次模型（规范第 5.2 节）。

一次调用的全过程（``metered_stream``，``complete`` 与给 taifeng 引擎用的计量客户端共用）：

1. ``input_labels`` 里有 secret → ``SecretInputRefused``，什么都不问；
2. 读主人的供应商配置；没有或密钥被服务商拒过 → ``ModelNotConfigured``；
3. 要联网搜索而这类供应商不支持 → ``WebSearchUnsupported``；
4. 问用量预算，不放行 → ``BudgetExceeded``；
5. 问闸门（``MODEL_CALL``），不是 ``allow`` → ``ModelCallDenied``，不调供应商；
6. 出口检查 ``base_url``（每次调用都按此刻的解析结果查），不过 → ``BaseUrlRefused``；
7. 在出口这一刻取密钥、建客户端、按档位调用，逐条交出事件并累计用量；
8. 结束（成功、失败、取消）时先记账，再给闸门留痕；取消时在屏蔽取消的作用域里记。

事件与重试：taifeng 的真客户端在发 HTTP 请求之前就吐 ``created``、``server_model``，非 200 时
先吐 ``error`` 再抛错。所以只有内容事件（前导事件 ``call_parts.PREAMBLE`` 以外的）才算「已经交出」；
一次尝试的前导事件先留着，等第一条内容事件来了再一起交出；这次尝试没出内容就失败且要重试时
丢掉它们，不重试则照样交出后再抛错。限流、服务商内部与传输错误在没交出内容时重试一次。

取消：交给供应商会话的是调用方令牌的子令牌（``models.stream``），网关只取消子令牌，
不会把调用方（例如 taifeng 引擎这一轮）的令牌取消掉；调用方取消照样传到子令牌。

密钥明文只在第 7 步交给客户端，不进日志、异常信息、事件与留痕。
"""

from __future__ import annotations

import functools
import logging
from contextlib import aclosing
from dataclasses import dataclass
from decimal import Decimal
from typing import TYPE_CHECKING

import anyio
import taifeng

from server.kernel.gate.ports import EffectClass, GateRequest, Origin
from server.kernel.models.call_parts import (
    Folded,
    Meter,
    ModelCallDenied,
    ProviderCallFailed,
    api_request_of,
)
from server.kernel.models.ports import (
    BudgetExceeded,
    ModelError,
    ModelKeyRejected,
    ModelNotConfigured,
    ModelResponse,
    SecretInputRefused,
    Usage,
    UsagePurpose,
    WebSearchUnsupported,
    refuse_secret_inputs,
)
from server.kernel.models.providers import TIERS, check_base_url, estimate_cost
from server.kernel.models.usage import CallRecord

if TYPE_CHECKING:
    from collections.abc import AsyncGenerator, AsyncIterator, Awaitable, Callable, Mapping

    from server.kernel.gate.ports import Gate
    from server.kernel.models.keys import ProviderSettings
    from server.kernel.models.ports import ModelRequest, ProviderInfo, UsageBudget
    from server.kernel.models.providers import (
        ProviderConfig,
        ProviderEgress,
        ProviderKind,
        ProviderPreset,
    )
    from server.kernel.models.usage import Outcome, UsageLedger
    from server.kernel.scope import Label, Scope

logger = logging.getLogger(__name__)

_RETRYABLE = frozenset({"provider_rate_limit", "provider_internal", "provider_transport"})
"""还没交出过内容事件时可以重试一次的失败类别。"""

_PROBE_MESSAGES = [{"role": "user", "content": "ping"}]
"""验证密钥用的最小请求。"""

PROBE_MAX_OUTPUT_TOKENS = 16
"""验证密钥时的输出上限：OpenAI Responses 接口不收小于 16 的 ``max_output_tokens``。"""

_ACCEPTED_PROBE_FAILURES = frozenset({"context_window"})
"""验证时算通过的失败类别：输出被上限截断（``response.incomplete``），说明密钥已通过鉴权。"""


@dataclass(frozen=True)
class _Call:
    """一次调用的参数：档位、用途、委托号、数据标签与取消令牌。"""

    tier: str
    purpose: UsagePurpose
    commission_id: str | None
    labels: tuple[Label, ...]
    cancel: taifeng.CancellationToken


@dataclass(frozen=True)
class _Target:
    """这次连哪家：供应商配置、在出口时刻取密钥的办法、401 时要不要标记密钥失效。"""

    config: ProviderConfig
    key: Callable[[], Awaitable[str]]
    mark_rejected: bool


class OwnerModelGateway:
    """``ModelGateway`` 的真实现：每位主人用自己的密钥，每次调用过预算与闸门并记用量。"""

    def __init__(self, *, settings: ProviderSettings, ledger: UsageLedger, budget: UsageBudget,
                 gate: Gate, egress: ProviderEgress,
                 presets: Mapping[ProviderKind, ProviderPreset], allow_private_base_url: bool,
                 retry_delay_seconds: float = 1.0) -> None:
        """
        Args:
            settings: 主人的供应商配置与密钥。
            ledger: 用量账本。
            budget: 用量预算。
            gate: 闸门。
            egress: 连供应商的出口。
            presets: 供应商预设（估算花费）。
            allow_private_base_url: 自托管时为真，允许回环与私有地址。
            retry_delay_seconds: 限流或服务商出错后重试前等多久。
        """
        self._settings = settings
        self._ledger = ledger
        self._budget = budget
        self._gate = gate
        self._egress = egress
        self._presets = presets
        self._allow_private = allow_private_base_url
        self._retry_delay = retry_delay_seconds

    # ---- 对外 ----

    async def provider(self, scope: Scope) -> ProviderInfo:
        """主人配的服务商；先清掉过了撤回窗口的旧配置；没配不抛错。"""
        await self._settings.purge_expired(scope)
        return await self._settings.info(scope,
                                         supports_web_search=self._egress.supports_web_search)

    async def complete(self, scope: Scope, request: ModelRequest, *, purpose: UsagePurpose,
                       commission_id: str | None = None) -> ModelResponse:
        """调一次模型，把事件流折叠成回答；上层取消时置位取消令牌，记一条 cancelled 用量。"""
        refuse_secret_inputs(request)
        call = _Call(request.tier, purpose, commission_id, request.input_labels,
                     taifeng.CancellationToken(name="models.complete"))
        return await self._collect(scope, api_request_of(request), call, None)

    async def verify(self, scope: Scope, config: ProviderConfig, api_key: str) -> None:
        """用这把（还没存的）密钥在 ``fast`` 档发一次很小的调用；照样过闸、记 owner_task 用量。

        输出上限是 ``PROBE_MAX_OUTPUT_TOKENS``。只有 ``provider_auth`` 算密钥无效
        （抛 ``ModelKeyRejected``，但不标记、不发 ``KeyRejected``：还没存）；探测被截断
        （``context_window``）或服务商受理之后才出错、没正常收尾，都算通过（密钥已过鉴权）；
        其余失败抛 ``ProviderCallFailed``（``invalid_request`` 是请求填错了，限流、服务商内部、
        传输错误是暂时不可用）。
        """

        async def given_key() -> str:
            """就是调用方给的那把。"""
            return api_key

        api_request = taifeng.ApiRequest.model_validate(
            {"model": "fast", "messages": _PROBE_MESSAGES,
             "max_output_tokens": PROBE_MAX_OUTPUT_TOKENS})
        call = _Call("fast", UsagePurpose.OWNER_TASK, None, (),
                     taifeng.CancellationToken(name="models.verify"))
        try:
            await self._collect(scope, api_request, call,
                                _Target(config, given_key, mark_rejected=False))
        except ProviderCallFailed as exc:
            if exc.failure_class in _ACCEPTED_PROBE_FAILURES or exc.accepted:
                # 服务商已受理（鉴权已过），只是探测被截断或没正常收尾：密钥是好的
                logger.info("验证调用没正常收尾但已被受理，算通过：owner=%s failure=%s",
                            scope.owner_id, exc.failure_class)
                return
            raise

    def metered_stream(self, scope: Scope, api_request: taifeng.ApiRequest, *, tier: str,
                       purpose: UsagePurpose, commission_id: str | None,
                       labels: tuple[Label, ...],
                       cancel: taifeng.CancellationToken) -> AsyncIterator[taifeng.ResponseEvent]:
        """一次调用的全过程（见模块说明），逐条交出供应商的事件；未知档位抛 ``ValueError``。"""
        call = _Call(tier, purpose, commission_id, labels, cancel)
        return self._run(scope, api_request, call, None, None)

    # ---- 一次调用 ----

    async def _collect(self, scope: Scope, api_request: taifeng.ApiRequest, call: _Call,
                       target: _Target | None) -> ModelResponse:
        """跑完一次调用并折叠事件；``usage`` 取账本记下的那一条。"""
        sink: list[CallRecord] = []
        folded = Folded()
        meter = Meter()
        async with aclosing(self._run(scope, api_request, call, target, sink,
                                      meter)) as events:
            async for event in events:
                folded.add(event)
        record = sink[-1]
        if record.outcome != "ok":
            # 流里报了错，或没收到 completed 就结束：已记 failed，不把半截回答当成功交出去
            raise ProviderCallFailed("模型服务商没有正常收尾，请稍后再试",
                                     failure_class="unfinished", accepted=meter.accepted)
        # 冻结的 Usage.cost_estimate 不可空：没价格时给 0，账本里仍记 null（第 8 节契约变更请求 2）
        cost = Decimal(0) if record.cost_estimate is None else record.cost_estimate
        return ModelResponse(text="".join(folded.text), tool_calls=folded.tool_calls,
                             citations=folded.citations,
                             usage=Usage(record.input_tokens, record.output_tokens, cost))

    async def _run(self, scope: Scope, api_request: taifeng.ApiRequest, call: _Call,
                   target: _Target | None,
                   sink: list[CallRecord] | None, meter: Meter | None = None,
                   ) -> AsyncGenerator[taifeng.ResponseEvent, None]:
        """准入之后连供应商、交出事件；无论怎样结束都记账并留痕。

        ``meter`` 由调用方给时，结束后调用方能看到计量（``_collect`` 用它判断是否已被受理）。
        """
        target, decision_id = await self._admit(scope, api_request, call, target)
        meter = Meter() if meter is None else meter
        # 只取消这次调用自己的子令牌，不碰调用方的令牌；调用方取消会传下来
        cancel = call.cancel.child("models.stream")
        outcome: Outcome = "failed"
        # 是否有异常（含取消、提前关流）正在往上抛；正常走完才置假
        in_flight = True
        try:
            await check_base_url(target.config.base_url, allow_private=self._allow_private,
                                 resolve=self._egress.resolve)
            client = self._egress.build(target.config, await target.key())
            meter.started = True
            async with aclosing(self._attempts(client, api_request, call.tier, cancel,
                                               meter)) as events:
                async for event in events:
                    yield event
            outcome = "ok" if meter.completed and not meter.errored else "failed"
            in_flight = False
        except anyio.get_cancelled_exc_class():
            # 上层取消：先让供应商那边停下来，再把取消往上抛
            cancel.cancel()
            outcome = "cancelled"
            raise
        except GeneratorExit:
            # 消费方提前关了流：没收完就当取消
            if not meter.completed:
                cancel.cancel()
            outcome = "ok" if meter.completed and not meter.errored else "cancelled"
            raise
        except taifeng.LLMError as exc:
            raise await self._translate(scope, exc, target, meter) from exc
        finally:
            await self._settle(scope, api_request, call, target, meter, outcome, decision_id,
                               sink, in_flight=in_flight)

    async def _admit(self, scope: Scope, api_request: taifeng.ApiRequest, call: _Call,
                     target: _Target | None) -> tuple[_Target, str]:
        """第 1–5 步：secret、档位、配置、搜索能力、预算、闸门；返回连谁与判定号。"""
        if any(label.sensitivity == "secret" for label in call.labels):
            raise SecretInputRefused("这次调用用到了标为 secret 的数据，不能发给模型")
        if call.tier not in TIERS:
            raise ValueError(f"未知档位：{call.tier!r}，只能是 {TIERS}")
        if target is None:
            target = await self._stored_target(scope)
        if (api_request.web_search is not None
                and not self._egress.supports_web_search(target.config.kind)):
            raise WebSearchUnsupported("这个模型服务商不支持联网搜索，请另接一家")
        verdict = await self._budget.admit(scope, call.purpose)
        if not verdict.allowed:
            raise BudgetExceeded(verdict.state, verdict.reason)
        origin = Origin.OWNER_SAID if scope.actor.kind == "owner" else Origin.BUTLER_DRAFTED
        decision = await self._gate.decide(GateRequest(
            scope=scope, effect=EffectClass.MODEL_CALL, action="models.complete",
            target="self", input_labels=call.labels, origin=origin,
            summary=f"调用模型（{call.tier}）", change="none", purpose=call.purpose))
        if decision.verdict != "allow":
            raise ModelCallDenied(decision.reason)
        return target, decision.decision_id

    async def _stored_target(self, scope: Scope) -> _Target:
        """读主人存的配置并顺手清过期的上一把密钥；没配或密钥被拒过抛 ``ModelNotConfigured``。

        密钥在出口时刻取（``ProviderSettings.api_key``），并比对文档里的密钥指纹。
        """
        stored = await self._settings.current(scope)
        await self._purge_expired(scope)
        if stored is None:
            raise ModelNotConfigured("还没配模型密钥")
        if stored.key_state == "rejected":
            raise ModelNotConfigured("模型密钥被服务商拒绝，请重新填")
        return _Target(stored.config, functools.partial(self._settings.api_key, scope, stored),
                       mark_rejected=True)

    async def _purge_expired(self, scope: Scope) -> None:
        """撤回窗口过了就清上一把密钥（每次调用读一份文档）；清理失败记错误日志，不挡这次调用。

        清理是顺带的维护，失败时什么都没改，下一次调用或查询配置时会再清。
        """
        try:
            await self._settings.purge_expired(scope)
        except Exception as exc:
            logger.error("清理过期的上一把模型密钥失败，下次再清：owner=%s error=%s",
                         scope.owner_id, type(exc).__name__)

    async def _attempts(self, client: taifeng.ModelClient, api_request: taifeng.ApiRequest,
                        tier: str, cancel: taifeng.CancellationToken,
                        meter: Meter) -> AsyncGenerator[taifeng.ResponseEvent, None]:
        """按档位调用；限流、服务商内部或传输错误且还没交出内容时，等一会儿重试一次。

        每次尝试的前导事件先留在 ``held``：第一条内容事件来时一起交出；要重试就丢掉；
        不重试（成功没内容、或失败）就在结束或抛错之前交出。
        """
        for attempt in range(2):
            held: list[taifeng.ResponseEvent] = []
            failure: taifeng.LLMError | None = None
            meter.next_attempt()
            try:
                async with client.session(cancel=cancel, model=tier) as session:
                    async for event in session.stream(api_request):
                        meter.observe(event)
                        if not meter.emitted:
                            held.append(event)
                            continue
                        while held:
                            yield held.pop(0)
                        yield event
            except taifeng.LLMError as exc:
                if attempt == 0 and not meter.emitted and exc.failure_class in _RETRYABLE:
                    logger.info("模型服务商暂时出错，重试一次：failure=%s", exc.failure_class)
                    await anyio.sleep(self._retry_delay)
                    continue
                failure = exc
            for early in held:
                yield early
            if failure is not None:
                raise failure
            return

    async def _translate(self, scope: Scope, exc: taifeng.LLMError, target: _Target,
                         meter: Meter) -> ModelError:
        """把供应商错误换成网关错误；401 时（存过的密钥）标记失效。信息里不带密钥与地址。

        其余失败给 ``ProviderCallFailed``，带失败类别与这次尝试是否已被受理。
        """
        failure = exc.failure_class
        logger.warning("模型调用失败：owner=%s provider=%s failure=%s", scope.owner_id,
                       target.config.kind, failure)
        if failure == "provider_auth":
            if target.mark_rejected:
                await self._settings.mark_rejected(scope)
            return ModelKeyRejected("模型服务商拒绝了这把密钥，请重新填")
        return ProviderCallFailed(f"模型服务商暂时不可用（{failure}），请稍后再试",
                                  failure_class=failure, accepted=meter.accepted)

    async def _settle(self, scope: Scope, api_request: taifeng.ApiRequest, call: _Call,
                      target: _Target, meter: Meter, outcome: Outcome, decision_id: str,
                      sink: list[CallRecord] | None, *, in_flight: bool) -> None:
        """第 8 步：连过供应商就记账，然后闸门留痕；屏蔽取消，保证取消时也记得下。

        ``in_flight`` 为真（调用本身已在出错或被取消）时，记账失败只记错误日志，让原来的异常
        继续往上抛，不被记账异常顶替；正常结束时记账失败照常抛出。
        """
        with anyio.CancelScope(shield=True):
            try:
                if meter.started:
                    record = self._record(api_request, call, target, meter, outcome)
                    await self._ledger.record_call(scope, record)
                    if sink is not None:
                        sink.append(record)
            except Exception as exc:
                if not in_flight:
                    raise
                logger.error("用量记账失败（调用本身已失败或取消）：owner=%s error=%s",
                             scope.owner_id, type(exc).__name__)
            finally:
                await self._gate.record(scope, decision_id,
                                        outcome="done" if outcome == "ok" else "failed",
                                        receipt_ref=None)
        logger.debug("模型调用结束：owner=%s tier=%s outcome=%s", scope.owner_id, call.tier,
                     outcome)

    def _record(self, api_request: taifeng.ApiRequest, call: _Call, target: _Target,
                meter: Meter, outcome: Outcome) -> CallRecord:
        """算这次调用的记账内容：没收到用量按请求大小估输入、输出记 0；本机模型花费记 0。"""
        config = target.config
        model = config.models[call.tier]
        if meter.usage is None:
            input_tokens, output_tokens = len(api_request.model_dump_json()) // 4, 0
        else:
            input_tokens, output_tokens = meter.usage.input_tokens, meter.usage.output_tokens
        search_calls = len(meter.search_ids)
        cost: Decimal | None
        if config.kind == "openai_compatible" and config.is_loopback():
            cost = Decimal(0)
        else:
            cost = estimate_cost(self._presets[config.kind], model, input_tokens=input_tokens,
                                 output_tokens=output_tokens, search_calls=search_calls)
        return CallRecord(purpose=call.purpose, tier=call.tier, provider=config.kind,
                          model=model, input_tokens=input_tokens, output_tokens=output_tokens,
                          search_calls=search_calls, cost_estimate=cost, outcome=outcome,
                          estimated=meter.usage is None, commission_id=call.commission_id)


__all__ = ["PROBE_MAX_OUTPUT_TOKENS", "ModelCallDenied", "OwnerModelGateway",
           "ProviderCallFailed"]
