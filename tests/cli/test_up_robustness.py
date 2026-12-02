"""``xuanpu up`` 终审修正：搬目录后照新目录跑、设置链接经管道即时可见、服务单元的重试与限次、
配置类错误不让服务管理器空转。

全部不绑端口；「设置链接即时可见」起一个真实子进程，经管道读它的输出。
"""

from __future__ import annotations

import os
import queue
import shutil
import stat
import subprocess
import sys
import threading
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest
import yaml

import cli.main
from cli.commands import _up_service, up
from cli.commands._up_init import ensure_initialized
from cli.commands._up_service import install_service, render_launchd, render_systemd
from server.composition import MissingPort
from server.kernel.config import ConfigError, load_config

if TYPE_CHECKING:
    from collections.abc import Sequence

    from server.kernel.config import ServerConfig

ROOT = Path(__file__).resolve().parents[2]


def _no_checks(monkeypatch: pytest.MonkeyPatch) -> list[ServerConfig]:
    """跳过本机检查、不真起服务；返回记下每次要起的配置的列表。"""
    served: list[ServerConfig] = []

    async def fake_serve(config: ServerConfig, **_: Any) -> int:
        """记下要起的配置，不起服务。"""
        served.append(config)
        return 0

    monkeypatch.setattr(up, "run_checks", lambda **_: [])
    monkeypatch.setattr(up, "serve", fake_serve)
    return served


# ---- 搬目录（终审重要问题 1） ----


def test_moved_data_dir_runs_on_given_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
                                          capsys: pytest.CaptureFixture[str]) -> None:
    """在 A 初始化、拷到 B、删掉 A：``--data-dir B`` 照 B 跑，配置改写到 B，不重新初始化。"""
    old, new = tmp_path / "A", tmp_path / "B"
    ensure_initialized(old, host="127.0.0.1", port=8420, public_url=None)
    raw = yaml.safe_load((old / "config.yaml").read_text())
    master_key = raw["master_keys"]["k1"]
    # 控制面库路径也显式写上；主密钥改成占位符，改写后占位符要原样留着
    raw["control_plane"]["sqlite"] = {"path": str(old / "xuanpu.db")}
    raw["master_keys"]["k1"] = "${XP_TEST_MASTER_KEY}"
    (old / "config.yaml").write_text(yaml.safe_dump(raw, sort_keys=False))
    monkeypatch.setenv("XP_TEST_MASTER_KEY", master_key)
    root_key = (old / "root.key").read_text()
    shutil.copytree(old, new)
    shutil.rmtree(old)
    served = _no_checks(monkeypatch)

    assert cli.main.main(["up", "--data-dir", str(new)]) == 0
    out = capsys.readouterr().out
    assert str(old) in out and str(new) in out and "已改写" in out
    config = served[0]
    assert config.data_dir == new
    assert config.v1.core.sqlite_path == new / "xuanpu.db"
    assert config.control_plane.sqlite.resolve(config.data_dir) == new / "xuanpu.db"
    assert config.master_keys["k1"] == master_key
    text = (new / "config.yaml").read_text()
    assert "${XP_TEST_MASTER_KEY}" in text and master_key not in text
    assert stat.S_IMODE((new / "config.yaml").stat().st_mode) == 0o600
    assert (new / "root.key").read_text() == root_key
    assert not old.exists()

    # 再跑一次：已经对上了，不再改写、不再提示
    before = (new / "config.yaml").stat().st_mtime_ns
    assert cli.main.main(["up", "--data-dir", str(new)]) == 0
    assert "已改写" not in capsys.readouterr().out
    assert (new / "config.yaml").stat().st_mtime_ns == before

    installed: list[list[str]] = []

    def fake_install(argv: Sequence[str], **_: Any) -> Path:
        """记下服务命令。"""
        installed.append(list(argv))
        return tmp_path / "unit"

    monkeypatch.setattr(up, "install_service", fake_install)
    assert cli.main.main(["up", "--data-dir", str(new), "--service"]) == 0
    argv = installed[0]
    assert argv[argv.index("--data-dir") + 1] == str(new)
    assert up._service_argv(load_config(new / "config.yaml", variables=dict(os.environ)), None
                            )[argv.index("--data-dir") + 1] == str(new)


# ---- 设置链接即时可见（终审重要问题 2） ----

_CHILD = r"""
import asyncio, sys
from pathlib import Path
from cli.commands import _up_run
from cli.commands._up_init import ensure_initialized
from server.kernel.config import load_config

async def hold(app, config):
    async with app.router.lifespan_context(app):
        await asyncio.sleep(60)

data_dir = Path(sys.argv[1])
ensure_initialized(data_dir, host="127.0.0.1", port=8420, public_url=None)
config = load_config(data_dir / "config.yaml", variables={})
asyncio.run(_up_run.serve(config, modules=["tests.fakes.composition"], run_server=hold))
"""


def test_setup_link_visible_through_pipe(tmp_path: Path) -> None:
    """标准输出是管道时，设置链接在子进程还在跑时就读得到（不被块缓冲压住）。"""
    env = {k: v for k, v in os.environ.items() if k != "PYTHONUNBUFFERED"}
    proc = subprocess.Popen([sys.executable, "-c", _CHILD, str(tmp_path / "x")],  # noqa: S603
                            cwd=ROOT, env=env, stdout=subprocess.PIPE,
                            stderr=subprocess.DEVNULL, text=True)
    lines: queue.Queue[str] = queue.Queue()

    def pump() -> None:
        """把子进程的输出逐行搬进队列。"""
        assert proc.stdout is not None
        for line in proc.stdout:
            lines.put(line)

    threading.Thread(target=pump, daemon=True).start()
    try:
        seen: list[str] = []
        while not any("设置链接" in line for line in seen):
            seen.append(lines.get(timeout=30))
        assert proc.poll() is None, "子进程退出后才读到，说明被缓冲了"
    finally:
        proc.kill()
        proc.wait(timeout=10)


def test_units_unbuffered_and_rate_limited(tmp_path: Path) -> None:
    """单元里关掉 Python 的输出缓冲；systemd 连续失败 5 次（300 秒内）就不再拉起。"""
    argv = ["/opt/py", "-m", "cli.main", "up", "--data-dir", str(tmp_path)]
    unit = render_systemd(argv)
    head, service = unit.split("[Service]")
    assert "StartLimitIntervalSec=300\n" in head and "StartLimitBurst=5\n" in head
    assert "Environment=PYTHONUNBUFFERED=1\n" in service
    import plistlib

    parsed = plistlib.loads(render_launchd(argv, log_dir=tmp_path / "logs").encode())
    assert parsed["EnvironmentVariables"] == {"PYTHONUNBUFFERED": "1"}


@pytest.mark.parametrize(("platform", "where"),
                         [("darwin", "logs/xuanpu.out.log"), ("linux", "journalctl --user -u xuanpu")])
def test_service_install_says_where_the_link_is(tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
                                                capsys: pytest.CaptureFixture[str],
                                                platform: str, where: str) -> None:
    """装成开机自启后说清设置链接打在哪里。"""
    _no_checks(monkeypatch)
    monkeypatch.setattr(up, "install_service", lambda argv, **_: tmp_path / "unit")
    monkeypatch.setattr(sys, "platform", platform)
    assert cli.main.main(["up", "--data-dir", str(tmp_path / "x"), "--service"]) == 0
    out = capsys.readouterr().out
    assert "设置链接" in out and where in out


# ---- --public-url 随服务命令走（终审次要问题 4） ----


def test_service_argv_keeps_public_url(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """已初始化的目录上 ``--service --public-url``：服务命令里带上它，不悄悄丢掉。"""
    data_dir = tmp_path / "x"
    ensure_initialized(data_dir, host="127.0.0.1", port=8420, public_url=None)
    installed: list[list[str]] = []
    _no_checks(monkeypatch)
    def fake_install(argv: Sequence[str], **_: Any) -> Path:
        """记下服务命令。"""
        installed.append(list(argv))
        return tmp_path / "unit"

    monkeypatch.setattr(up, "install_service", fake_install)
    assert cli.main.main(["up", "--data-dir", str(data_dir), "--service",
                          "--public-url", "https://x.example"]) == 0
    assert cli.main.main(["up", "--data-dir", str(data_dir), "--service"]) == 0
    with_url, without = installed
    assert with_url[with_url.index("--public-url") + 1] == "https://x.example"
    assert "--public-url" not in without


# ---- launchd 卸下后装上的竞态（终审次要问题 1） ----


class Sequenced:
    """假的 ``run``：``launchctl bootstrap`` 依次交回给定的退出码，其余命令交回 0。"""

    def __init__(self, bootstrap_codes: list[int]) -> None:
        """``bootstrap_codes`` 用完后一律交回最后一个。"""
        self.codes = bootstrap_codes
        self.calls: list[list[str]] = []

    def __call__(self, cmd: Sequence[str]) -> int:
        """记下命令，交回退出码。"""
        self.calls.append(list(cmd))
        if list(cmd[:2]) != ["launchctl", "bootstrap"]:
            return 0
        return self.codes.pop(0) if len(self.codes) > 1 else self.codes[0]


def _bootstraps(run: Sequenced) -> int:
    """数 ``launchctl bootstrap`` 调了几次。"""
    return sum(1 for call in run.calls if call[:2] == ["launchctl", "bootstrap"])


def _argv(data_dir: Path) -> list[str]:
    """服务命令。"""
    return ["/opt/py", "-m", "cli.main", "up", "--data-dir", str(data_dir)]


@pytest.mark.parametrize("busy", [5, 37])
def test_launchd_bootstrap_retries_when_busy(tmp_path: Path, busy: int) -> None:
    """``bootstrap`` 报 5 或 37（代理还没拆完）：隔 0.5 秒重试，成功就算装上。"""
    run, slept = Sequenced([busy, busy, 0]), list[float]()
    install_service(_argv(tmp_path / "d"), platform="darwin", home=tmp_path, run=run,
                    sleep=slept.append)
    assert _bootstraps(run) == 3
    assert slept == [0.5, 0.5]


def test_launchd_bootstrap_gives_up(tmp_path: Path) -> None:
    """一直忙：试满 5 次后抛错；别的退出码不重试，立刻抛错。"""
    run, slept = Sequenced([5]), list[float]()
    with pytest.raises(subprocess.CalledProcessError):
        install_service(_argv(tmp_path / "d"), platform="darwin", home=tmp_path, run=run,
                        sleep=slept.append)
    assert _bootstraps(run) == _up_service.LAUNCHD_BOOTSTRAP_TRIES == 5
    assert len(slept) == 4
    run, slept = Sequenced([1]), list[float]()
    with pytest.raises(subprocess.CalledProcessError):
        install_service(_argv(tmp_path / "d"), platform="darwin", home=tmp_path, run=run,
                        sleep=slept.append)
    assert _bootstraps(run) == 1 and slept == []


# ---- 配置类错误不让服务管理器空转（终审次要问题 2） ----


def test_half_initialized_exits_checks_failed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
                                              capsys: pytest.CaptureFixture[str]) -> None:
    """半截初始化：以 3 退出（systemd 不再重启），错误打到 stderr。"""
    data_dir = tmp_path / "x"
    ensure_initialized(data_dir, host="127.0.0.1", port=8420, public_url=None)
    (data_dir / "root.key").unlink()
    _no_checks(monkeypatch)
    assert cli.main.main(["up", "--data-dir", str(data_dir)]) == up.EXIT_CHECKS_FAILED
    assert "root.key" in capsys.readouterr().err


@pytest.mark.parametrize("error", [ConfigError("打开了旧功能 butler"), MissingPort([object])])
def test_startup_config_errors_exit_checks_failed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
                                                  capsys: pytest.CaptureFixture[str],
                                                  error: Exception) -> None:
    """起服务时的配置错误（打开了旧功能、缺端口）：以 3 退出，说出原因。"""
    async def failing_serve(config: ServerConfig, **_: Any) -> int:
        """起服务时报配置错误。"""
        raise error

    monkeypatch.setattr(up, "run_checks", lambda **_: [])
    monkeypatch.setattr(up, "serve", failing_serve)
    assert cli.main.main(["up", "--data-dir", str(tmp_path / "x")]) == up.EXIT_CHECKS_FAILED
    assert str(error) in capsys.readouterr().err


# ---- 命令行覆盖保留别名、校验失败以 3 退出（合并评审第 3 项） ----


_CALL_CONTEXT = {"issuer": "xuanpu", "keyId": "platform-ed25519-1",
                 "privateKeySecret": "platform-signing-key",
                 "allowedAudiences": {"https://finance.example": ["xuanpu-finance"]}}
"""一段合法的 ``call_context``（形状同 examples/xuanpu.yaml），键用别名写。"""


def _with_call_context(data_dir: Path) -> None:
    """初始化数据目录，再往 config.yaml 里加一段带别名的 ``call_context``。"""
    ensure_initialized(data_dir, host="127.0.0.1", port=8420, public_url=None)
    path = data_dir / "config.yaml"
    raw = yaml.safe_load(path.read_text())
    raw["call_context"] = _CALL_CONTEXT
    path.write_text(yaml.safe_dump(raw, allow_unicode=True))


def test_override_keeps_aliased_sections(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """配置里有带别名的 ``call_context`` 时 ``--port`` 覆盖照常生效，别名段原样保留。"""
    data_dir = tmp_path / "x"
    _with_call_context(data_dir)
    served = _no_checks(monkeypatch)
    assert cli.main.main(["up", "--data-dir", str(data_dir), "--port", "9001"]) == 0
    config = served[0]
    assert config.listen.port == 9001
    assert config.call_context is not None
    assert config.call_context.key_id == "platform-ed25519-1"
    assert config.call_context.private_key_secret == "platform-signing-key"


@pytest.mark.parametrize("extra", [["--port", "0"], ["--public-url", "not a url"]])
def test_invalid_override_exits_checks_failed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
                                              capsys: pytest.CaptureFixture[str],
                                              extra: list[str]) -> None:
    """命令行覆盖不合法：以 3 退出（服务管理器不再重启），说出哪项不对，不打调用栈。"""
    data_dir = tmp_path / "x"
    _with_call_context(data_dir)
    _no_checks(monkeypatch)
    assert cli.main.main(["up", "--data-dir", str(data_dir), *extra]) == up.EXIT_CHECKS_FAILED
    err = capsys.readouterr().err
    assert "命令行覆盖不合法" in err
    assert "Traceback" not in err
