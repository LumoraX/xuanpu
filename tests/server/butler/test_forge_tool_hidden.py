"""造匠关着时不给 forge_artisan；开着时给，且描述不提发布。"""

from __future__ import annotations

from typing import Any

from server.kernel.config_sections.baseline import BaselineSection


async def test_forge_tool_hidden_when_closed(butler: dict[str, Any]) -> None:
    """默认关着：工具列表没有 forge_artisan；打开后有，描述与 op 枚举都不含发布。"""
    platform = butler["world"].platform
    tools = platform.butler.tools
    assert "forge_artisan" not in [t.name for t in tools.specs()]
    platform.baseline = BaselineSection(forge_enabled=True)
    spec = next(t for t in tools.specs() if t.name == "forge_artisan")
    assert "publish" not in spec.description and "发布" not in spec.description
    assert "publish" not in spec.input_schema["properties"]["op"]["enum"]
