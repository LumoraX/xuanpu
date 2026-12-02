"""L14 本线配置段：内置插件按开关登记；三个名单开关是严格名单，启动不再拦空名单。"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

from server.contexts.agenda.task_triggers.models import TriggerConfig
from server.contexts.workshop.work_tasks.activity import ActivityConfig
from server.contexts.workshop.work_tasks.config import DurableExecutionConfig
from server.kernel.config_sections.baseline import (
    BUILTIN_PLUGIN_DEFAULTS,
    BaselineSection,
)

ROOT = Path(__file__).resolve().parents[3]
DEFAULT_ON = {
    "custom-records",
    "topic-watch",
    "proactive-briefing",
    "people-graph",
    "doc-taxonomy",
}


def test_default_section_is_v1_safe_state() -> None:
    """默认值就是第一版的安全状态：造匠、市场关，浏览器与 IM 外推关，其余五个开。"""
    section = BaselineSection()
    assert section.forge_enabled is False
    assert section.marketplace_enabled is False
    assert section.builtin_plugins == BUILTIN_PLUGIN_DEFAULTS
    assert {k for k, v in section.builtin_plugins.items() if v} == DEFAULT_ON


def test_builtin_plugins_partial_override_keeps_defaults() -> None:
    """只写了一部分键时，其余插件取默认值，而不是全部被关掉。"""
    section = BaselineSection(builtin_plugins={"browser-sandbox": True})
    assert section.builtin_plugins["custom-records"] is True
    assert section.builtin_plugins["browser-sandbox"] is True
    assert section.builtin_plugins["im-outreach"] is False
    assert set(section.builtin_plugins) == set(BUILTIN_PLUGIN_DEFAULTS)


def test_default_section_does_not_share_defaults_dict() -> None:
    """默认名单是副本：改不到模块级的默认表。"""
    assert BaselineSection().builtin_plugins is not BUILTIN_PLUGIN_DEFAULTS


def test_unknown_builtin_plugin_name_rejected() -> None:
    """未知插件名直接报错，错误里写出这个名字。"""
    with pytest.raises(ValidationError, match="no-such"):
        BaselineSection(builtin_plugins={"no-such": True})


@pytest.mark.parametrize(
    ("kwarg", "config"),
    [
        ("durable_execution", DurableExecutionConfig(enabled=True)),
        ("task_triggers", TriggerConfig(enabled=True)),
        ("task_activity", ActivityConfig(enabled=True)),
    ],
)
async def test_platform_accepts_open_empty_allowlist_and_admits_nobody(
    world: Any, tmp_path: Path, kwarg: str, config: Any
) -> None:
    """三个开关都是严格名单：打开而名单为空时平台照常构造，但谁都不放。"""
    assert config.allows("acme") is False
    sibling = world.sibling("inst-open", data_dir=tmp_path / "open", **{kwarg: config})
    await sibling.close()


async def test_default_platform_registers_five_plugins(world: Any) -> None:
    """默认平台只登记五个开着的内置插件，不含浏览器与 IM 外推。"""
    ids = {r.plugin_id for r in world.platform.plugins.list_plugins()}
    assert ids == DEFAULT_ON
    assert world.platform.baseline == BaselineSection()


async def test_platform_registers_switched_on_plugins(world: Any, tmp_path: Path) -> None:
    """打开浏览器插件、关掉人物插件后，平台按开关登记（不启动，只看登记表）。"""
    baseline = BaselineSection(
        builtin_plugins={"browser-sandbox": True, "people-graph": False}
    )
    sibling = world.sibling("inst-switch", data_dir=tmp_path / "switch", baseline=baseline)
    try:
        ids = {r.plugin_id for r in sibling.plugins.list_plugins()}
        assert ids == (DEFAULT_ON - {"people-graph"}) | {"browser-sandbox"}
    finally:
        await sibling.close()


def test_default_registration_does_not_import_browser_or_playwright(tmp_path: Path) -> None:
    """默认开关下登记内置插件之后，浏览器插件模块与 playwright 都没有进进程。

    在子进程里跑：同一进程里别的用例可能已经导入过浏览器插件。登记用一个只有 ``plugins``、
    ``trace_artifacts``、``data_dir`` 的替身平台，登记逻辑与真平台相同。
    """
    code = "\n".join([
        "import sys, types",
        "import server.platform, server.api.app",
        "from server.kernel.config_sections.baseline import BaselineSection",
        "from server.kernel.plugins.builtin_registry import register_builtin_plugins",
        "registered = []",
        "fake = types.SimpleNamespace(",
        "    plugins=types.SimpleNamespace(register=registered.append),",
        f"    trace_artifacts=None, data_dir=__import__('pathlib').Path({str(tmp_path)!r}))",
        "ids = register_builtin_plugins(fake, BaselineSection().builtin_plugins, im_transport=None)",
        "assert 'browser-sandbox' not in ids and 'im-outreach' not in ids, ids",
        "assert 'server.kernel.plugins.builtin.browser_plugin' not in sys.modules",
        "assert 'playwright' not in sys.modules",
    ])
    proc = subprocess.run(
        [sys.executable, "-c", code], cwd=ROOT, capture_output=True, text=True, check=False
    )
    assert proc.returncode == 0, proc.stderr
