"""测试用组合模块：把假出口交给组合根（放在模块清单第一个，真组合模块就用它，不打真网）。"""

from __future__ import annotations

from typing import TYPE_CHECKING

from server.kernel.models.providers import ProviderEgress
from tests.server.models_usage.fake_provider import FakeEgress

if TYPE_CHECKING:
    from server.composition import Composer

HOSTS = {"api.openai.com": ["104.18.6.192"], "llm.example": ["104.18.7.1"],
         "127.0.0.1": ["127.0.0.1"]}
"""测试里用到的主机解析结果。"""


def compose(composer: Composer) -> None:
    """交出假出口；``composer.port(ProviderEgress)`` 取回来摆剧本。"""
    composer.provide(ProviderEgress, FakeEgress(hosts=HOSTS))
