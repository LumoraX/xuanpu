"""模型供应商：价格预设、接口地址的出口检查、按档位路由的 taifeng 客户端。

玄圃只认两类供应商：``openai`` 与 ``openai_compatible``。地址与密钥都是主人给的，
所以连出去之前先过出口检查：已知的云元数据地址一律拒（自托管也拒），链路本地、未指定、
组播、保留与非公网地址一律拒，回环与私有地址只有自托管才放行。
"""

from __future__ import annotations

import ipaddress
import socket
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import Any, Literal, Protocol, cast
from urllib.parse import urlsplit

import anyio
import taifeng
import yaml

from server.kernel.errors import InvalidRequestError
from server.kernel.models.ports import ModelError
from server.kernel.models.routing import TierBinding, TieredModelClient

ProviderKind = Literal["openai", "openai_compatible"]
TIERS: tuple[str, ...] = ("fast", "balanced", "deep")
_KINDS: tuple[ProviderKind, ...] = ("openai", "openai_compatible")
_PRESETS_PATH = Path(__file__).with_name("presets.yaml")
_PER_MILLION = Decimal(1_000_000)
_PER_THOUSAND = Decimal(1_000)


@dataclass(frozen=True)
class Price:
    """一个模型的单价（美元，每百万 token）。"""

    input_per_million: Decimal
    output_per_million: Decimal


@dataclass(frozen=True)
class ProviderPreset:
    """一类供应商的预设：默认地址、三档模型、估算价格。"""

    kind: ProviderKind
    display_name: str
    base_url: str | None
    models: Mapping[str, str]
    prices: Mapping[str, Price]
    search_per_thousand: Decimal | None
    as_of: date


def _parse_preset(kind: ProviderKind, raw: Any) -> ProviderPreset:
    """把 yaml 里一类供应商的字典变成预设；格式错抛 ``ValueError``。"""
    if not isinstance(raw, dict):
        raise ValueError(f"预设 {kind} 必须是映射")
    try:
        prices = {
            str(model): Price(
                Decimal(str(p["input_per_million"])), Decimal(str(p["output_per_million"]))
            )
            for model, p in (raw.get("prices") or {}).items()
        }
        search = raw.get("search_per_thousand")
        as_of = raw["as_of"]
        if not isinstance(as_of, date):
            raise ValueError("as_of 必须是日期")
        models = {str(k): str(v) for k, v in (raw.get("models") or {}).items()}
        if not set(models) <= set(TIERS):
            raise ValueError(f"档位只能是 {TIERS}")
        if not set(models.values()) <= set(prices):
            raise ValueError("每个模型都要有价格")
        base_url = raw.get("base_url")
        return ProviderPreset(
            kind=kind,
            display_name=str(raw["display_name"]),
            base_url=None if base_url is None else str(base_url),
            models=models,
            prices=prices,
            search_per_thousand=None if search is None else Decimal(str(search)),
            as_of=as_of,
        )
    except (KeyError, ArithmeticError, TypeError, AttributeError, ValueError) as exc:
        raise ValueError(f"预设 {kind} 格式错误：{exc!r}") from exc


def load_presets(path: Path | None = None) -> Mapping[ProviderKind, ProviderPreset]:
    """读价格预设；缺省读同目录 ``presets.yaml``，格式错抛 ``ValueError``。"""
    data = yaml.safe_load((path or _PRESETS_PATH).read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError("预设文件顶层必须是映射")
    missing = [k for k in _KINDS if k not in data]
    if missing:
        raise ValueError(f"预设缺少供应商：{missing}")
    return {kind: _parse_preset(kind, data[kind]) for kind in _KINDS}


def estimate_cost(
    preset: ProviderPreset,
    model: str,
    *,
    input_tokens: int,
    output_tokens: int,
    search_calls: int = 0,
) -> Decimal | None:
    """按预设估算一次调用的费用；模型不在价格表里返回 ``None``。"""
    price = preset.prices.get(model)
    if price is None:
        return None
    total = (
        price.input_per_million * input_tokens / _PER_MILLION
        + price.output_per_million * output_tokens / _PER_MILLION
    )
    if search_calls and preset.search_per_thousand is not None:
        total += preset.search_per_thousand * search_calls / _PER_THOUSAND
    return total


def is_free_local(config: ProviderConfig) -> bool:
    """回环上的兼容接口（本机模型）：花费按 0 算，不算「没价格」。"""
    return config.kind == "openai_compatible" and config.is_loopback()


def has_unpriced_model(
    config: ProviderConfig, presets: Mapping[ProviderKind, ProviderPreset]
) -> bool:
    """某档模型在预设里没有价格（记账时花费为 null）；本机模型不算。"""
    if is_free_local(config):
        return False
    prices = presets[config.kind].prices
    return any(name not in prices for name in config.models.values())


@dataclass(frozen=True)
class ProviderConfig:
    """主人选定的供应商：种类、地址、三档模型。"""

    kind: ProviderKind
    base_url: str
    models: Mapping[str, str]

    @property
    def host(self) -> str:
        """接口地址的主机名。"""
        return urlsplit(self.base_url).hostname or ""

    def is_loopback(self) -> bool:
        """主机是回环 IP 字面量或 ``localhost``。"""
        host = self.host
        if host == "localhost":
            return True
        try:
            return ipaddress.ip_address(host).is_loopback
        except ValueError:
            return False


def provider_config(
    kind: ProviderKind,
    *,
    base_url: str | None,
    models: Mapping[str, str] | None,
    presets: Mapping[ProviderKind, ProviderPreset],
) -> ProviderConfig:
    """合成供应商配置；不合法抛 ``InvalidRequestError``。"""
    preset = presets.get(kind)
    if preset is None:
        raise InvalidRequestError(f"未知供应商：{kind!r}")
    given = dict(models or {})
    if not set(given) <= set(TIERS):
        raise InvalidRequestError(f"档位只能是 {TIERS}")
    url = base_url or preset.base_url
    if kind == "openai_compatible":
        if not url:
            raise InvalidRequestError("兼容接口必须给 base_url")
        if "balanced" not in given:
            raise InvalidRequestError("兼容接口至少要给 balanced 档的模型")
        full = {tier: given.get(tier, given["balanced"]) for tier in TIERS}
    else:
        if not url:
            raise InvalidRequestError("预设缺少默认 base_url")
        full = {tier: given.get(tier, preset.models[tier]) for tier in TIERS}
    try:
        parts = urlsplit(url)
        userinfo = parts.username is not None or parts.password is not None
    except ValueError as exc:
        raise InvalidRequestError("base_url 格式不对") from exc
    if userinfo:
        raise InvalidRequestError("base_url 不能带用户名或密码")
    if "?" in url or "#" in url:
        # 查询参数常被拿来夹带密钥（?api-key=…），会随配置存进文档、进导出包
        raise InvalidRequestError("base_url 不能带查询参数或片段")
    return ProviderConfig(kind=kind, base_url=url, models=full)


class BaseUrlRefused(ModelError):  # noqa: N818 —— 名字由规范定
    """接口地址没过出口检查。"""

    code = "model_base_url_refused"
    status = 422


Resolver = Callable[[str], Awaitable[list[str]]]

_METADATA_ADDRESSES = frozenset(ipaddress.ip_address(addr) for addr in (
    "169.254.169.254",  # AWS、GCP、Azure 等的 IPv4 元数据
    "fd00:ec2::254",  # AWS IPv6 元数据：唯一本地地址，算「私有」，要单独拒
    "100.100.100.200",  # 阿里云元数据
    "169.254.170.2",  # AWS ECS 任务凭据
))
"""已知的云元数据地址：放行私有地址（自托管）时也一律拒绝。"""


async def system_resolve(host: str) -> list[str]:
    """用系统解析器取主机的全部地址。"""
    try:
        infos = await anyio.getaddrinfo(host, None, type=socket.SOCK_STREAM)
    except OSError as exc:  # socket.gaierror 是 OSError 的子类
        raise BaseUrlRefused("无法解析主机") from exc
    return sorted({str(info[4][0]) for info in infos})


def _judge(addr: str, *, allow_private: bool) -> None:
    """判一个 IP；不许就抛 ``BaseUrlRefused``。"""
    try:
        ip = ipaddress.ip_address(addr.split("%")[0])
    except ValueError as exc:
        raise BaseUrlRefused(f"无法识别的地址：{addr}") from exc
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped  # ::ffff:a.b.c.d 按其中的 IPv4 地址判
    if ip in _METADATA_ADDRESSES:
        raise BaseUrlRefused(f"地址 {addr} 是云元数据地址，一律不许")
    if ip.is_link_local or ip.is_unspecified or ip.is_multicast or ip.is_reserved:
        raise BaseUrlRefused(f"地址 {addr} 不允许（链路本地、未指定、组播或保留）")
    if ip.is_loopback or ip.is_private:
        if not allow_private:
            raise BaseUrlRefused(f"地址 {addr} 是回环或私有地址，只有自托管才放行")
    elif not ip.is_global:
        # 共享地址段（100.64.0.0/10，含部分云元数据地址）等非全局地址一律拒
        raise BaseUrlRefused(f"地址 {addr} 不是公网地址")


async def check_base_url(base_url: str, *, allow_private: bool, resolve: Resolver) -> None:
    """连出去之前检查接口地址；不许就抛 ``BaseUrlRefused``。"""
    try:
        parts = urlsplit(base_url)
        host = parts.hostname
    except ValueError as exc:
        raise BaseUrlRefused("base_url 格式不对") from exc
    allowed = ("https", "http") if allow_private else ("https",)
    if parts.scheme not in allowed:
        raise BaseUrlRefused(f"不允许的协议：{parts.scheme!r}")
    if not host:
        raise BaseUrlRefused("base_url 缺主机名")
    try:
        ipaddress.ip_address(host)
        is_literal = True
    except ValueError:
        is_literal = False
    if is_literal:
        _judge(host, allow_private=allow_private)
        return
    addrs = await resolve(host)
    if not addrs:
        raise BaseUrlRefused("无法解析主机")
    for addr in addrs:
        _judge(addr, allow_private=allow_private)


class ProviderEgress(Protocol):
    """连供应商的出口：解析主机、造客户端、问能力。"""

    async def resolve(self, host: str) -> list[str]:
        """解析主机的地址。"""
        ...

    def build(self, config: ProviderConfig, api_key: str) -> taifeng.ModelClient:
        """返回按档位路由的客户端。"""
        ...

    def supports_web_search(self, kind: ProviderKind) -> bool:
        """这类供应商的客户端是否支持联网搜索。"""
        ...


_ClientType = type[taifeng.OpenAIResponsesClient] | type[taifeng.OpenAIChatClient]
_CLIENT_TYPES: Mapping[ProviderKind, _ClientType] = {
    "openai": taifeng.OpenAIResponsesClient,
    "openai_compatible": taifeng.OpenAIChatClient,
}


class TaifengEgress:
    """真出口：taifeng 的 OpenAI 客户端。"""

    def __init__(
        self, *, resolve: Resolver = system_resolve, timeout_seconds: float = 300.0
    ) -> None:
        """
        Args:
            resolve: 主机名解析（测试注入）。
            timeout_seconds: 单次调用超时。
        """
        self._resolve = resolve
        self._timeout = timeout_seconds

    async def resolve(self, host: str) -> list[str]:
        """解析主机的地址。"""
        return await self._resolve(host)

    def build(self, config: ProviderConfig, api_key: str) -> taifeng.ModelClient:
        """按档位建客户端；不发任何网络请求。"""
        client_type = _CLIENT_TYPES[config.kind]
        tiers = {
            tier: TierBinding(
                client=cast(
                    "taifeng.ModelClient",
                    client_type(
                        api_key=api_key,
                        model=model,
                        base_url=config.base_url,
                        timeout_seconds=self._timeout,
                    ),
                ),
                model=model,
            )
            for tier, model in config.models.items()
        }
        return cast("taifeng.ModelClient", TieredModelClient(tiers, default_tier="balanced"))

    def supports_web_search(self, kind: ProviderKind) -> bool:
        """只读客户端类声明的能力，不看模型名或域名。"""
        return bool(_CLIENT_TYPES[kind].capabilities.supports_web_search)


__all__ = [
    "TIERS",
    "BaseUrlRefused",
    "Price",
    "ProviderConfig",
    "ProviderEgress",
    "ProviderKind",
    "ProviderPreset",
    "Resolver",
    "TaifengEgress",
    "check_base_url",
    "estimate_cost",
    "has_unpriced_model",
    "is_free_local",
    "load_presets",
    "provider_config",
    "system_resolve",
]
