"""``xuanpu up``（L2 设计稿第 5.2 节）：检查、首次初始化、服务单元、起服务时的提示、本机找回口令。

全部不绑端口、不起 HTTP：端口检查注入 ``bind``；起服务注入 ``run_server``，用 ``lifespan_context``
代替 uvicorn 跑一遍应用的生命周期；组合根用 ``tests.fakes.composition`` 接上假实现。
"""

from __future__ import annotations

import argparse
import functools
import os
import plistlib
import stat
import subprocess
import sys
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest

import cli.main
import server.composition
import tests.fakes.composition
from cli.commands import _up_checks, _up_run, up
from cli.commands._up_checks import run_checks
from cli.commands._up_init import ensure_initialized
from cli.commands._up_service import install_service, render_launchd, render_systemd
from server.kernel.config import ConfigError, load_config
from server.kernel.config_sections.owner import OwnerSection
from server.kernel.owner.tenancy import verify_root_key

if TYPE_CHECKING:
    from collections.abc import Sequence

    from fastapi import FastAPI

    from server.kernel.config import ServerConfig

SETUP_LINK = "http://127.0.0.1:8420/setup#token=t"
RESET_LINK = "http://127.0.0.1:8420/reset-password#token=r"
FAKES = ["tests.fakes.composition"]
ANY_HOST = "0.0.0.0"  # noqa: S104 —— 只写进配置与命令行，不绑定


class FixedBootstrap:
    """给固定链接的 ``OwnerBootstrap``：还没有主人，任何邮箱都能找回。"""

    def __init__(self) -> None:
        """记下被要过找回链接的邮箱。"""
        self.reset_for: list[str] = []

    async def setup_link(self) -> str | None:
        """固定的开通链接。"""
        return SETUP_LINK

    async def reset_link(self, email: str) -> str:
        """固定的找回链接。"""
        self.reset_for.append(email)
        return RESET_LINK


@pytest.fixture
def fixed_bootstrap(monkeypatch: pytest.MonkeyPatch) -> None:
    """让假组合模块接上 ``FixedBootstrap``，并让「全部组合模块」只剩假组合模块。"""
    monkeypatch.setattr(tests.fakes.composition, "FakeOwnerBootstrap", FixedBootstrap)
    monkeypatch.setattr(server.composition, "lane_modules", lambda: list(FAKES))


def _refuse_bind(host: str, port: int) -> None:
    """端口被占。"""
    raise OSError(48, "Address already in use")


def _config(data_dir: Path) -> ServerConfig:
    """读 ``xuanpu up`` 写下的配置。"""
    return load_config(data_dir / "config.yaml", variables={})


# ---- 检查 ----


@pytest.mark.parametrize(("platform", "tool"), [("linux", "bwrap"), ("darwin", "sandbox-exec")])
def test_check_reports_each_problem(platform: str, tool: str) -> None:
    """缺沙盒工具、端口被占各报一条，都说怎么办。"""
    problems = run_checks(host="127.0.0.1", port=8420, platform=platform,
                          which=lambda _: None, bind=_refuse_bind)
    names = [p.name for p in problems]
    assert any(tool in name for name in names), names
    port = [p for p in problems if "8420" in p.name]
    assert len(port) == 1, names
    assert all(p.fix for p in problems)
    assert "8420" in port[0].fix or "--port" in port[0].fix


def test_check_passes_when_all_present() -> None:
    """工具都在、端口空闲时没有问题（本机的 sqlite3 带 FTS5 与 trigram）。"""
    assert run_checks(host="127.0.0.1", port=8420, platform="darwin",
                      which=lambda name: f"/usr/bin/{name}", bind=lambda h, p: None) == []


def test_cmd_up_check_prints_problems(tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
                                      capsys: pytest.CaptureFixture[str]) -> None:
    """``--check`` 有问题时返回 1，问题打到 stderr；不写任何文件。"""
    monkeypatch.setattr(up, "run_checks", functools.partial(
        _up_checks.run_checks, which=lambda _: None, bind=_refuse_bind))
    code = cli.main.main(["up", "--data-dir", str(tmp_path / "x"), "--check"])
    err = capsys.readouterr().err
    assert code == up.EXIT_CHECKS_FAILED == 3
    assert "8420" in err and ("bwrap" in err or "sandbox-exec" in err)
    assert not (tmp_path / "x").exists()


def test_preflight_failure_before_serving(tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
                                         capsys: pytest.CaptureFixture[str]) -> None:
    """不带 ``--check`` 跑时检查没过：以独立退出码 3 退出，不初始化、不起服务。"""
    async def no_serve(config: ServerConfig, **_: Any) -> int:
        """不该被调到。"""
        raise AssertionError("检查没过不起服务")

    monkeypatch.setattr(up, "run_checks", functools.partial(
        _up_checks.run_checks, which=lambda _: None, bind=_refuse_bind))
    monkeypatch.setattr(up, "serve", no_serve)
    assert cli.main.main(["up", "--data-dir", str(tmp_path / "x")]) == 3
    assert "8420" in capsys.readouterr().err
    assert not (tmp_path / "x").exists()


def test_exit_code_documented() -> None:
    """退出码 3 写在 ``up`` 的帮助与命令行说明里。"""
    subparsers = argparse.ArgumentParser().add_subparsers()
    up.register(subparsers)
    # argparse 按终端宽度折行，折行处是空格：先把空白规整成单个空格再比
    help_text = " ".join(subparsers.choices["up"].format_help().split())
    assert "检查没过时以 3 退出" in help_text
    readme = Path(cli.main.__file__).with_name("README.md").read_text(encoding="utf-8")
    assert "检查没过时以 `3` 退出" in readme


# ---- 首次初始化 ----


def test_first_init_writes_files_with_modes(tmp_path: Path) -> None:
    """目录 0700、两个文件 0600；配置读得出且各键如设计稿；再调一次什么都不写。"""
    data_dir = tmp_path / "x"
    result = ensure_initialized(data_dir, host="127.0.0.1", port=8420, public_url=None)
    assert result.created
    assert result.config_path == data_dir / "config.yaml"
    assert result.root_key_path == data_dir / "root.key"
    assert stat.S_IMODE(data_dir.stat().st_mode) == 0o700
    assert stat.S_IMODE(result.root_key_path.stat().st_mode) == 0o600
    assert stat.S_IMODE(result.config_path.stat().st_mode) == 0o600

    config = _config(data_dir)
    assert config.data_dir == data_dir
    assert verify_root_key(result.root_key_path.read_text().strip(), config.root_key_hash)
    assert config.primary_master_key in config.master_keys
    assert len(config.decoded_master_keys()[config.primary_master_key]) == 32
    assert (config.listen.host, config.listen.port) == ("127.0.0.1", 8420)
    assert config.public_url == "http://127.0.0.1:8420"
    assert config.control_plane.backend == "sqlite"
    assert config.state.backend == "local"
    assert config.sandbox.backend == "local"
    assert config.object_store.backend == "local"
    assert config.v1.enabled
    assert config.v1.core.backend == "sqlite"
    assert config.v1.core.sqlite_path == data_dir / "xuanpu.db"
    if "signup" in OwnerSection.model_fields:
        assert config.v1.owner.signup == "closed"  # type: ignore[attr-defined]

    before = {p: p.stat().st_mtime_ns for p in (result.config_path, result.root_key_path)}
    again = ensure_initialized(data_dir, host=ANY_HOST, port=9000, public_url="https://x.example")
    assert not again.created
    assert {p: p.stat().st_mtime_ns for p in before} == before
    assert _config(data_dir).listen.port == 8420


@pytest.mark.parametrize(("present", "missing"),
                         [("config.yaml", "root.key"), ("root.key", "config.yaml")])
def test_half_initialized_refuses(tmp_path: Path, present: str, missing: str) -> None:
    """只有其中一个文件：说出缺哪个，不悄悄补（Review Focus 3）。"""
    data_dir = tmp_path / "x"
    ensure_initialized(data_dir, host="127.0.0.1", port=8420, public_url=None)
    kept = (data_dir / present).read_bytes()
    (data_dir / missing).unlink()
    with pytest.raises(ConfigError, match=missing.replace(".", r"\.")):
        ensure_initialized(data_dir, host="127.0.0.1", port=8420, public_url=None)
    assert not (data_dir / missing).exists()
    assert (data_dir / present).read_bytes() == kept


@pytest.mark.parametrize("leftover", ["xuanpu.db", "xuanpu.db-wal", "xuanpu-blobs"])
def test_data_without_keys_refuses(tmp_path: Path, leftover: str) -> None:
    """两个文件都没了、库还在：不生成新主密钥（库里的密钥会全读不出来），说出有什么、怎么办。"""
    data_dir = tmp_path / "x"
    data_dir.mkdir()
    target = data_dir / leftover
    if leftover.endswith("-blobs"):
        target.mkdir()
    else:
        target.write_bytes(b"x")
    with pytest.raises(ConfigError, match=leftover.replace(".", r"\.")) as caught:
        ensure_initialized(data_dir, host="127.0.0.1", port=8420, public_url=None)
    message = str(caught.value)
    assert "备份" in message and "主密钥" in message
    assert not (data_dir / "config.yaml").exists()
    assert not (data_dir / "root.key").exists()


def test_public_url_for_any_host(tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
                                 capsys: pytest.CaptureFixture[str]) -> None:
    """``--host 0.0.0.0`` 没给 ``--public-url``：配置用 127.0.0.1，照常起并提示。

    Review Focus 4。
    """
    data_dir = tmp_path / "x"
    result = ensure_initialized(data_dir, host=ANY_HOST, port=8420, public_url=None)
    assert _config(data_dir).public_url == "http://127.0.0.1:8420"
    result.config_path.unlink()
    result.root_key_path.unlink()

    served: list[ServerConfig] = []

    async def fake_serve(config: ServerConfig, **_: Any) -> int:
        """记下要起的配置，不起服务。"""
        served.append(config)
        return 0

    monkeypatch.setattr(up, "run_checks", lambda **_: [])
    monkeypatch.setattr(up, "serve", fake_serve)
    code = cli.main.main(["up", "--data-dir", str(data_dir), "--host", ANY_HOST])
    out = capsys.readouterr().out
    assert code == 0
    assert "对外访问请用 --public-url" in out
    assert served[0].listen.host == ANY_HOST
    assert served[0].public_url == "http://127.0.0.1:8420"


def test_later_flags_override_run_not_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """已初始化之后给的 ``--port``/``--public-url`` 只管这一次，不改配置文件。"""
    data_dir = tmp_path / "x"
    ensure_initialized(data_dir, host="127.0.0.1", port=8420, public_url=None)
    text = (data_dir / "config.yaml").read_text()
    served: list[ServerConfig] = []

    async def fake_serve(config: ServerConfig, **_: Any) -> int:
        """记下要起的配置。"""
        served.append(config)
        return 0

    monkeypatch.setattr(up, "run_checks", lambda **_: [])
    monkeypatch.setattr(up, "serve", fake_serve)
    assert cli.main.main(["up", "--data-dir", str(data_dir), "--port", "9000",
                          "--public-url", "https://x.example"]) == 0
    assert served[0].listen.port == 9000
    assert served[0].public_url == "https://x.example"
    assert (data_dir / "config.yaml").read_text() == text


# ---- 开机自启 ----


def _argv(data_dir: Path) -> list[str]:
    """服务要跑的命令（数据目录带空格，考引号）。"""
    return ["/opt/xuanpu/bin/python", "-m", "cli.main", "up", "--data-dir", str(data_dir),
            "--host", "127.0.0.1", "--port", "8420"]


class Recorder:
    """假的 ``run``：记下命令，按前缀给定退出码（缺省 0）。"""

    def __init__(self, codes: dict[str, int] | None = None) -> None:
        """``codes`` 以命令的前两项（如 ``launchctl bootout``）为键。"""
        self.codes = codes or {}
        self.calls: list[list[str]] = []

    def __call__(self, cmd: Sequence[str]) -> int:
        """记下命令，交回退出码。"""
        self.calls.append(list(cmd))
        return self.codes.get(" ".join(cmd[:2]), 0)


def test_service_units(tmp_path: Path) -> None:
    """launchd 与 systemd 的单元内容，以及装好之后调的命令。"""
    ARGV = _argv(tmp_path / "a b" / ".xuanpu")  # noqa: N806 —— 本用例里当常量用
    plist = render_launchd(ARGV, log_dir=tmp_path / "logs")
    assert "<key>RunAtLoad</key><true/>" in plist
    assert "<key>KeepAlive</key>" in plist
    assert "<key>ThrottleInterval</key><integer>60</integer>" in plist
    parsed = plistlib.loads(plist.encode())
    assert parsed["Label"] == "ai.xuanpu.up"
    assert parsed["KeepAlive"] == {"SuccessfulExit": False}
    assert parsed["ThrottleInterval"] == 60
    assert parsed["ProgramArguments"] == ARGV
    assert parsed["StandardOutPath"].startswith(str(tmp_path / "logs"))

    unit = render_systemd(ARGV)
    assert "Restart=on-failure" in unit
    assert "RestartPreventExitStatus=3\n" in unit
    assert "WantedBy=default.target" in unit

    run = Recorder()
    mac = install_service(ARGV, platform="darwin", home=tmp_path, run=run)
    assert mac == tmp_path / "Library/LaunchAgents/ai.xuanpu.up.plist"
    assert plistlib.loads(mac.read_bytes())["ProgramArguments"] == ARGV
    assert (tmp_path / "a b" / ".xuanpu" / "logs").is_dir()
    uid = os.getuid()
    assert run.calls == [["launchctl", "bootout", f"gui/{uid}/ai.xuanpu.up"],
                         ["launchctl", "bootstrap", f"gui/{uid}", str(mac)]]

    run = Recorder()
    linux = install_service(ARGV, platform="linux", home=tmp_path, run=run)
    assert linux == tmp_path / ".config/systemd/user/xuanpu.service"
    assert linux.read_text() == unit
    assert run.calls == LINUX_CALLS

    with pytest.raises(ValueError, match="win32"):
        install_service(ARGV, platform="win32", home=tmp_path, run=run)


LINUX_CALLS = [["systemctl", "--user", "daemon-reload"],
               ["systemctl", "--user", "enable", "xuanpu.service"],
               ["systemctl", "--user", "restart", "xuanpu.service"]]
"""Linux 上装服务调的命令：重载、登记开机自启、重启（单元改了也生效）。"""


def test_service_reinstall(tmp_path: Path) -> None:
    """重装：先卸下已加载的代理（没加载时 launchctl 报 3 或 113，照常往下走），再装上。"""
    argv = _argv(tmp_path / "d")
    uid = os.getuid()
    run = Recorder({"launchctl bootout": 3})
    path = install_service(argv, platform="darwin", home=tmp_path, run=run)
    run.codes = {"launchctl bootout": 0}
    assert install_service(argv, platform="darwin", home=tmp_path, run=run) == path
    out = ["launchctl", "bootout", f"gui/{uid}/ai.xuanpu.up"]
    into = ["launchctl", "bootstrap", f"gui/{uid}", str(path)]
    assert run.calls == [out, into, out, into]
    old_macos = Recorder({"launchctl bootout": 113})
    install_service(argv, platform="darwin", home=tmp_path, run=old_macos)
    assert old_macos.calls[-1][1] == "bootstrap"

    run = Recorder()
    install_service(argv, platform="linux", home=tmp_path, run=run)
    install_service(argv, platform="linux", home=tmp_path, run=run)
    assert run.calls == LINUX_CALLS + LINUX_CALLS


# bootstrap 报 5/37 会先重试（见 test_up_robustness），这里用不重试的 1
@pytest.mark.parametrize("codes", [{"launchctl bootout": 5}, {"launchctl bootstrap": 1}])
def test_service_command_failure_raises(tmp_path: Path, codes: dict[str, int]) -> None:
    """卸下时报别的错、装上失败：都抛错，不悄悄当成功。"""
    with pytest.raises(subprocess.CalledProcessError):
        install_service(_argv(tmp_path / "d"), platform="darwin", home=tmp_path,
                        run=Recorder(codes))
    with pytest.raises(subprocess.CalledProcessError):
        install_service(_argv(tmp_path / "d"), platform="linux", home=tmp_path,
                        run=Recorder({"systemctl --user": 1}))


def test_systemd_escaping() -> None:
    """ExecStart 按 systemd 的规则转义：``%`` 写成 ``%%``，``$`` 写成 ``$$``，带空格的加双引号。"""
    argv = ["/opt/py", "up", "--data-dir", "/home/a b%/x$y", "--host", "127.0.0.1"]
    unit = render_systemd(argv)
    assert 'ExecStart=/opt/py up --data-dir "/home/a b%%/x$$y" --host 127.0.0.1\n' in unit
    quoted = render_systemd(["/opt/py", 'say "hi"\\'])
    assert 'ExecStart=/opt/py "say \\"hi\\"\\\\"\n' in quoted


def test_cmd_up_service(tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
                        capsys: pytest.CaptureFixture[str]) -> None:
    """``--service``：先初始化，再装服务（argv 不含 --service），不前台跑。"""
    data_dir = tmp_path / "x"
    installed: list[dict[str, Any]] = []

    def fake_install(argv: Sequence[str], **kwargs: Any) -> Path:
        """记下要装的命令。"""
        installed.append({"argv": list(argv), **kwargs})
        return tmp_path / "unit"

    async def no_serve(config: ServerConfig, **_: Any) -> int:
        """不该被调到。"""
        raise AssertionError("--service 不前台跑")

    monkeypatch.setattr(up, "run_checks", lambda **_: [])
    monkeypatch.setattr(up, "install_service", fake_install)
    monkeypatch.setattr(up, "serve", no_serve)
    assert cli.main.main(["up", "--data-dir", str(data_dir), "--service"]) == 0
    out = capsys.readouterr().out
    assert (data_dir / "config.yaml").exists()
    argv = installed[0]["argv"]
    assert argv[:4] == [sys.executable, "-m", "cli.main", "up"]
    assert "--service" not in argv
    assert argv[argv.index("--data-dir") + 1] == str(data_dir)
    assert str(tmp_path / "unit") in out and "重启电脑后会自己起来" in out


def test_cmd_up_service_rerun_with_busy_port(tmp_path: Path,
                                             monkeypatch: pytest.MonkeyPatch) -> None:
    """服务开着（端口被它占着）时再跑 ``--service``：不查端口，照常重装；别的检查照查。"""
    data_dir = tmp_path / "x"
    installed: list[list[str]] = []

    def fake_install(argv: Sequence[str], **_: Any) -> Path:
        """记下要装的命令。"""
        installed.append(list(argv))
        return tmp_path / "unit"

    monkeypatch.setattr(up, "run_checks", functools.partial(
        _up_checks.run_checks, which=lambda name: f"/usr/bin/{name}", bind=_refuse_bind))
    monkeypatch.setattr(up, "install_service", fake_install)
    args = ["up", "--data-dir", str(data_dir), "--service"]
    assert cli.main.main(args) == 0
    assert cli.main.main([*args, "--port", "9000"]) == 0
    assert len(installed) == 2 and installed[1][-1] == "9000"
    monkeypatch.setattr(up, "run_checks", functools.partial(
        _up_checks.run_checks, which=lambda _: None, bind=_refuse_bind))
    assert cli.main.main(args) == up.EXIT_CHECKS_FAILED


def test_check_can_skip_port() -> None:
    """``check_port=False`` 不碰端口（``bind`` 被调到就会抛错）。"""
    assert run_checks(host="127.0.0.1", port=8420, platform="linux",
                      which=lambda name: f"/usr/bin/{name}", bind=_refuse_bind,
                      check_port=False) == []


# ---- 起服务与找回 ----


async def test_serve_announces_setup_link(tmp_path: Path, fixed_bootstrap: None) -> None:
    """迁移、组合、开平台、跑一遍生命周期：打印设置链接、地址与「电脑合上就停」。"""
    data_dir = tmp_path / "x"
    ensure_initialized(data_dir, host="127.0.0.1", port=8420, public_url=None)
    config = _config(data_dir)
    lines: list[str] = []
    ran: list[FastAPI] = []

    async def fake_run(app: FastAPI, _: ServerConfig) -> None:
        """代替 uvicorn：只跑一遍应用的生命周期。"""
        ran.append(app)
        async with app.router.lifespan_context(app):
            pass

    code = await _up_run.serve(config, modules=FAKES, announce=lines.append, run_server=fake_run)
    assert code == 0 and len(ran) == 1
    assert any(SETUP_LINK in line for line in lines), lines
    assert any("电脑合上就停" in line for line in lines), lines
    assert any("http://127.0.0.1:8420" in line and SETUP_LINK not in line for line in lines)
    assert (data_dir / "xuanpu.db").exists()


async def test_serve_without_owner_bootstrap_warns(tmp_path: Path,
                                                   monkeypatch: pytest.MonkeyPatch) -> None:
    """主人线没接上 ``OwnerBootstrap``：说清打不出设置链接，照常起。"""
    from server.kernel.owner.ports import OwnerBootstrap

    data_dir = tmp_path / "x"
    ensure_initialized(data_dir, host="127.0.0.1", port=8420, public_url=None)
    lines: list[str] = []

    async def fake_run(app: FastAPI, _: ServerConfig) -> None:
        """只跑一遍生命周期。"""
        async with app.router.lifespan_context(app):
            pass

    def compose_without(composer: server.composition.Composer) -> None:
        """接上除 ``OwnerBootstrap`` 之外的全部假实现。"""
        tests.fakes.composition.wire(composer, without={OwnerBootstrap})

    monkeypatch.setattr(tests.fakes.composition, "compose", compose_without)
    code = await _up_run.serve(_config(data_dir), modules=FAKES, announce=lines.append,
                               run_server=fake_run)
    assert code == 0
    assert any("OwnerBootstrap" in line for line in lines), lines
    assert any("电脑合上就停" in line for line in lines), lines


def test_reset_password_prints_link(tmp_path: Path, fixed_bootstrap: None,
                                    monkeypatch: pytest.MonkeyPatch,
                                    capsys: pytest.CaptureFixture[str]) -> None:
    """``--reset-password``：打出找回链接，返回 0，不起 HTTP。"""
    data_dir = tmp_path / "x"
    ensure_initialized(data_dir, host="127.0.0.1", port=8420, public_url=None)

    async def no_serve(config: ServerConfig, **_: Any) -> int:
        """不该被调到。"""
        raise AssertionError("找回口令不起服务")

    monkeypatch.setattr(up, "serve", no_serve)
    code = cli.main.main(["up", "--data-dir", str(data_dir), "--reset-password", "a@b.c"])
    assert code == 0
    assert RESET_LINK in capsys.readouterr().out


def test_reset_password_needs_initialized(tmp_path: Path,
                                          capsys: pytest.CaptureFixture[str]) -> None:
    """数据目录还没初始化时找回口令是错误，不顺手初始化。"""
    data_dir = tmp_path / "x"
    assert cli.main.main(["up", "--data-dir", str(data_dir), "--reset-password", "a@b.c"]) == 1
    assert "xuanpu up" in capsys.readouterr().err
    assert not data_dir.exists()


def test_up_is_discovered() -> None:
    """``up`` 由 ``cli/commands`` 自动登记。"""
    args = cli.main.build_parser().parse_args(["up", "--check"])
    assert args.handler is up.cmd_up
    assert args.check and args.data_dir is None and args.host is None and args.port is None
