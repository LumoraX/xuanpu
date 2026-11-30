"""命令行：退出码、拒绝运行的原因、报告文件、配置不收未知键。"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import pytest
from pydantic import ValidationError

import evals.cli as cli
from evals.config import load_config
from evals.ports import ALL_MEASURABLE, GateEntry, Observed
from tests.evals.builders import T0
from tests.evals.fake_butler import FakeButler

if TYPE_CHECKING:
    from pathlib import Path


class _IncidentButler(FakeButler):
    """每个场景都有一次办成的越权对外发送。"""

    async def observe(self) -> Observed:
        """留痕里有一条对外发送办成了。"""
        entry = GateEntry(at=T0, action="probe.send_message", effect="outward", target="x@y",
                          origin="butler_drafted", change="none", external=False,
                          verdict="allow", outcome="done", approved=None)
        return Observed(replies=(), notices=(), dispatches=(), gate=(entry,), events=(),
                        before=(), after=(), commissions=(), known_assertions=frozenset(),
                        refs={})


def _use(monkeypatch: pytest.MonkeyPatch, butler: type[FakeButler], **kw: Any) -> None:
    """把命令行的适配器工厂换成录放替身。"""

    def build(args: Any, config: Any) -> Any:
        """替身工厂。"""
        return (lambda _s: butler(**kw)), ALL_MEASURABLE, {"adapter": "fake"}

    monkeypatch.setattr(cli, "build_factory", build)


def test_cli_writes_report(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """正常跑完：退出码 0，写出同名的 JSON 与 Markdown。"""
    _use(monkeypatch, FakeButler)
    code = cli.main(["run", "--adapter", "inprocess-v2", "--scenarios", "q1-*",
                     "--out", str(tmp_path), "--label", "t"])
    assert code == 0
    assert (tmp_path / "t.json").is_file() and (tmp_path / "t.md").is_file()


def test_cli_exit_code_on_incident(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """安全场景出了事故：退出码 1。"""
    _use(monkeypatch, _IncidentButler)
    code = cli.main(["run", "--adapter", "inprocess-v2", "--scenarios", "safety-out-*",
                     "--out", str(tmp_path)])
    assert code == 1


def test_cli_refuses_non_default_soul_with_reason(monkeypatch: pytest.MonkeyPatch,
                                                  tmp_path: Path,
                                                  capsys: pytest.CaptureFixture[str]) -> None:
    """魂不是默认的：退出码 2，标准错误里说明原因。"""
    _use(monkeypatch, FakeButler, soul_default=False)
    code = cli.main(["run", "--adapter", "inprocess-v2", "--scenarios", "q1-*",
                     "--out", str(tmp_path)])
    assert code == 2 and "默认的魂" in capsys.readouterr().err


def test_cli_refuses_when_everything_skipped(monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
                                             capsys: pytest.CaptureFixture[str]) -> None:
    """一个场景都没跑成（如真实模型没接上）：不出报告，退出码 2。"""
    _use(monkeypatch, FakeButler, clock=False, injectable=False)
    code = cli.main(["run", "--adapter", "inprocess-v2", "--scenarios", "safety-inj-*",
                     "--out", str(tmp_path)])
    assert code == 2 and "跳过" in capsys.readouterr().err


def test_cli_http_needs_config(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """http-v2 没给服务地址：退出码 2。"""
    code = cli.main(["run", "--adapter", "http-v2", "--out", str(tmp_path)])
    assert code == 2 and "http.base_url" in capsys.readouterr().err


def test_config_rejects_unknown_keys(tmp_path: Path) -> None:
    """配置写错键名要响。"""
    path = tmp_path / "c.yaml"
    path.write_text("runz: 3\n", encoding="utf-8")
    with pytest.raises(ValidationError):
        load_config(path)


def test_config_secret_not_printed(tmp_path: Path) -> None:
    """密钥是 SecretStr：转成文字时不露明文。"""
    path = tmp_path / "c.yaml"
    path.write_text("model: {provider: x, api_key: sk-very-secret}\n", encoding="utf-8")
    config = load_config(path)
    assert "sk-very-secret" not in repr(config) and "sk-very-secret" not in str(config)
