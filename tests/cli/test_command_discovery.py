"""命令行子命令的自动发现：``cli/commands/*.py`` 里的 ``register(subparsers)``。"""

from __future__ import annotations

import argparse
import sys
from typing import TYPE_CHECKING

import pytest

import cli.commands
from cli.main import build_parser

if TYPE_CHECKING:
    from pathlib import Path

PROBE = '''
from __future__ import annotations


def register(subparsers):
    """登记探针子命令。"""
    probe = subparsers.add_parser("probe-discovered", help="自动发现的探针子命令")
    probe.add_argument("--flag")
    probe.set_defaults(handler=lambda args: 0)
'''


def _choices(parser: argparse.ArgumentParser) -> dict[str, argparse.ArgumentParser]:
    """顶层子命令表。"""
    action = next(a for a in parser._actions if isinstance(a, argparse._SubParsersAction))
    choices: dict[str, argparse.ArgumentParser] = action.choices
    return choices


def _plant(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, name: str, source: str) -> None:
    """把一个模块放进 ``cli.commands`` 的搜索路径；用例结束时撤掉。"""
    (tmp_path / f"{name}.py").write_text(source, encoding="utf-8")
    monkeypatch.setattr(cli.commands, "__path__", [*cli.commands.__path__, str(tmp_path)])
    monkeypatch.delitem(sys.modules, f"cli.commands.{name}", raising=False)


def test_cli_discovers_commands(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """cli/commands 下一个带 register 的模块出现在 --help 里，参数照常解析；内置子命令不变。"""
    before = set(_choices(build_parser()))
    _plant(tmp_path, monkeypatch, "zz_probe", PROBE)
    parser = build_parser()
    assert "probe-discovered" in parser.format_help()
    assert set(_choices(parser)) == before | {"probe-discovered"}
    args = parser.parse_args(["probe-discovered", "--flag", "x"])
    assert args.flag == "x" and args.handler(args) == 0
    monkeypatch.delitem(sys.modules, "cli.commands.zz_probe", raising=False)


def test_module_without_register_fails(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """写了模块却忘了 register：建解析器时报错并说出模块名，不悄悄跳过。"""
    _plant(tmp_path, monkeypatch, "zz_forgot", '"""忘了登记。"""\n')
    with pytest.raises(TypeError, match="zz_forgot"):
        build_parser()
    monkeypatch.delitem(sys.modules, "cli.commands.zz_forgot", raising=False)


def test_builtin_commands_unchanged() -> None:
    """内置子命令都还在。"""
    assert {"validate", "pack", "schema", "keygen", "migrate", "serve", "eval"} <= set(
        _choices(build_parser()))
