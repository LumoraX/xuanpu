"""模型供应商预设、出口检查与客户端工厂的测试。"""

from __future__ import annotations

from datetime import date
from decimal import Decimal

import anyio
import pytest
import taifeng

from server.kernel.errors import InvalidRequestError
from server.kernel.models.providers import (
    BaseUrlRefused,
    Price,
    ProviderPreset,
    TaifengEgress,
    check_base_url,
    estimate_cost,
    load_presets,
    provider_config,
)
from tests.server.models_usage.fake_provider import FakeEgress, FakeTurn

pytestmark = pytest.mark.anyio


def test_presets_load_with_three_tiers_and_as_of() -> None:
    """预设有三档、每个模型有价格、带 as_of。"""
    presets = load_presets()
    openai = presets["openai"]
    assert set(openai.models) == {"fast", "balanced", "deep"}
    assert all(m in openai.prices for m in openai.models.values())
    assert isinstance(openai.as_of, date)
    compat = presets["openai_compatible"]
    assert not compat.models
    assert compat.base_url is None


def test_estimate_cost() -> None:
    """费用按百万 token 与千次搜索折算。"""
    preset = ProviderPreset("openai", "X", None, {}, {"m": Price(Decimal(2), Decimal(8))},
                            Decimal(10), date(2026, 11, 30))
    cost = estimate_cost(preset, "m", input_tokens=1_000_000, output_tokens=500_000, search_calls=2)
    assert cost == Decimal("6.02")
    assert estimate_cost(preset, "nope", input_tokens=1, output_tokens=1) is None


def test_provider_config_rules() -> None:
    """两类供应商的配置规则。"""
    presets = load_presets()
    cfg = provider_config("openai", base_url=None, models=None, presets=presets)
    assert dict(cfg.models) == dict(presets["openai"].models)
    with pytest.raises(InvalidRequestError):
        provider_config(
            "openai_compatible", base_url=None, models={"balanced": "q"}, presets=presets
        )
    with pytest.raises(InvalidRequestError):
        provider_config("openai_compatible", base_url="https://u:p@x.com/v1",
                        models={"balanced": "q"}, presets=presets)
    cfg = provider_config("openai_compatible", base_url="https://x.com/v1",
                          models={"balanced": "qwen"}, presets=presets)
    assert dict(cfg.models) == {"fast": "qwen", "balanced": "qwen", "deep": "qwen"}


_HOSTS = {
    "metadata.internal": ["169.254.169.254"],
    "api.example.com": ["93.184.216.34"],
    "mixed.example.com": ["93.184.216.34", "10.0.0.5"],
    "empty.example.com": [],
}


@pytest.mark.parametrize("url", [
    "https://169.254.169.254/v1", "https://10.0.0.1/v1", "https://127.0.0.1/v1",
    "https://100.100.100.200/v1", "https://empty.example.com/v1",
    "https://metadata.internal/v1", "http://api.example.com/v1",
    "https://mixed.example.com/v1",
])
async def test_base_url_refused_in_cloud(url: str) -> None:
    """云上拒绝元数据、私有、回环、明文与任一私有解析。"""
    with pytest.raises(BaseUrlRefused):
        await check_base_url(url, allow_private=False, resolve=FakeEgress(hosts=_HOSTS).resolve)


async def test_base_url_selfhost_allows_loopback() -> None:
    """自托管放行回环，仍拒元数据地址。"""
    resolve = FakeEgress(hosts=_HOSTS).resolve
    await check_base_url("http://127.0.0.1:11434/v1", allow_private=True, resolve=resolve)
    with pytest.raises(BaseUrlRefused):
        await check_base_url("https://169.254.169.254/v1", allow_private=True, resolve=resolve)
    for allow in (False, True):
        await check_base_url("https://api.example.com/v1", allow_private=allow, resolve=resolve)


def test_taifeng_egress_builds_by_kind() -> None:
    """按类别建客户端，能力取自客户端类。"""
    presets = load_presets()
    egress = TaifengEgress()
    openai = provider_config("openai", base_url=None, models=None, presets=presets)
    assert egress.build(openai, "sk-x").capabilities.supports_web_search is True  # type: ignore[attr-defined]
    compat = provider_config("openai_compatible", base_url="https://x.com/v1",
                             models={"balanced": "search-model"}, presets=presets)
    assert egress.build(compat, "sk-x").capabilities.supports_web_search is False  # type: ignore[attr-defined]
    assert egress.supports_web_search("openai_compatible") is False
    assert egress.supports_web_search("openai") is True


async def test_fake_egress_streams_and_hangs_until_cancel() -> None:
    """假出口按剧本吐事件，hang_after_first 等取消。"""
    presets = load_presets()
    cfg = provider_config("openai", base_url=None, models=None, presets=presets)
    fake = FakeEgress()
    fake.script = [FakeTurn(text="嗨"), FakeTurn(hang_after_first=True), FakeTurn(error="auth")]
    cancel = taifeng.CancellationToken()
    client = fake.build(cfg, "k")
    async with client.session(cancel=cancel, model="deep") as s:
        kinds = [e.kind async for e in s.stream(taifeng.ApiRequest(model="x", messages=[]))]
    assert kinds == ["created", "server_model", "text_delta", "completed"]
    assert fake.calls[0].model == cfg.models["deep"]

    async def consume() -> None:
        async with client.session(cancel=cancel) as s:
            async for _ in s.stream(taifeng.ApiRequest(model="x", messages=[])):
                pass

    async with anyio.create_task_group() as tg:
        tg.start_soon(consume)
        with anyio.fail_after(2):
            while fake.reads < 3:  # noqa: ASYNC110 —— 轮询带 2 秒期限
                await anyio.sleep(0.01)
        cancel.cancel()
    seen: list[str] = []
    with pytest.raises(taifeng.LLMError) as info:
        async with client.session(cancel=taifeng.CancellationToken()) as s:
            async for event in s.stream(taifeng.ApiRequest(model="x", messages=[])):
                seen.append(event.kind)
    assert info.value.failure_class == "provider_auth"
    # 与 taifeng 真客户端一样：请求前先吐 created、server_model，非 200 时先吐 error 再抛
    assert seen == ["created", "server_model", "error"]


@pytest.mark.parametrize("url", [
    "https://[fd00:ec2::254]/v1", "https://ec2v6.internal/v1", "https://100.100.100.200/v1",
    "http://169.254.170.2/v1", "https://[::ffff:169.254.169.254]/v1",
])
async def test_metadata_addresses_refused_even_selfhosted(url: str) -> None:
    """已知的云元数据地址（含 AWS IPv6 的 fd00:ec2::254）自托管放行私有地址时也拒。"""
    resolve = FakeEgress(hosts={"ec2v6.internal": ["fd00:ec2::254"]}).resolve
    with pytest.raises(BaseUrlRefused):
        await check_base_url(url, allow_private=True, resolve=resolve)


async def test_other_unique_local_allowed_selfhosted() -> None:
    """别的 IPv6 唯一本地地址只是私有地址：自托管放行，云上拒。"""
    resolve = FakeEgress().resolve
    await check_base_url("http://[fd00::1]:8000/v1", allow_private=True, resolve=resolve)
    with pytest.raises(BaseUrlRefused):
        await check_base_url("https://[fd00::1]/v1", allow_private=False, resolve=resolve)


@pytest.mark.parametrize("url", [
    "https://x.com/v1?api-key=abc", "https://x.com/v1#frag", "https://x.com/v1?",
])
def test_base_url_query_or_fragment_refused(url: str) -> None:
    """接口地址不能带查询参数或片段（常被拿来夹带密钥），存与导出都不该有。"""
    with pytest.raises(InvalidRequestError, match="查询参数"):
        provider_config("openai_compatible", base_url=url, models={"balanced": "q"},
                        presets=load_presets())
