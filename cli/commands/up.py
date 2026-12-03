"""``xuanpu up``：单人自托管一条命令起来（L2 设计稿第 5.2 节）。

检查本机 → 首次初始化数据目录 → 迁移 → 前台跑服务；``--service`` 装成开机自启，``--check`` 只检查，
``--reset-password`` 本机找回口令。命令行的 ``--host``/``--port``/``--public-url`` 只在首次初始化时
写进配置；之后给了只覆盖这一次运行，不改文件（``--service`` 时带进服务命令）。数据目录以 ``--data-dir`` 为准：
目录搬过或从备份拷来时，把配置里指向旧目录的路径改过来。配置类的错误（半截初始化、打开了旧功能、缺
端口）与检查没过一样以 3 退出，服务管理器不再空转重启。

这里是进程入口：读 ``HOME`` 与进程环境变量，其余都以参数交给 ``_up_*`` 里的函数。
"""

from __future__ import annotations

import asyncio
import os
import subprocess
import sys
from pathlib import Path
from typing import TYPE_CHECKING, Any
from urllib.parse import urlsplit

from pydantic import ValidationError

from cli.commands._up_checks import EXIT_CHECKS_FAILED, Problem, run_checks
from cli.commands._up_init import (
    CONFIG_FILE,
    ROOT_KEY_FILE,
    ensure_initialized,
    follow_data_dir,
    is_any_address,
)
from cli.commands._up_run import reset_link, serve
from cli.commands._up_service import install_service
from server.composition import MissingPort
from server.kernel.config import ConfigError, ServerConfig, load_config
from server.kernel.errors import NotFoundError
from server.kernel.runtime.instance_guard import InstanceLockHeld

if TYPE_CHECKING:
    import argparse
    from collections.abc import Sequence

__all__ = ["EXIT_CHECKS_FAILED", "cmd_up", "register"]

DEFAULT_HOST = "127.0.0.1"
"""缺省只听本机。"""

DEFAULT_PORT = 8420
"""缺省端口。"""
_LOOPBACK = frozenset({"127.0.0.1", "localhost", "::1"})
"""只有本机能访问的主机名。"""


def register(subparsers: argparse._SubParsersAction[Any]) -> None:
    """登记 ``xuanpu up``。"""
    parser = subparsers.add_parser(
        "up", help="单人自托管：检查、初始化、迁移并起服务",
        epilog=f"退出码：0 正常；检查没过时以 {EXIT_CHECKS_FAILED} 退出（缺什么、怎么装打到标准错误），"
               "配置不对（数据目录半截初始化、库在而密钥文件没了、命令行覆盖不合法、打开了旧功能、"
               f"缺端口）也以 {EXIT_CHECKS_FAILED} 退出；"
               "1 是别的出错")
    parser.add_argument("--data-dir", help="数据目录；缺省 ~/.xuanpu")
    parser.add_argument("--host", help=f"监听地址；首次缺省 {DEFAULT_HOST}")
    parser.add_argument("--port", type=int, help=f"端口；首次缺省 {DEFAULT_PORT}")
    parser.add_argument("--public-url", help="对外地址（浏览器访问用的）；首次缺省 http://<host>:<port>")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--service", action="store_true", help="装成开机自启，不前台跑")
    mode.add_argument("--check", action="store_true", help="只检查本机，不初始化、不起服务")
    mode.add_argument("--reset-password", metavar="邮箱", help="本机找回口令：打出一条重置链接")
    parser.set_defaults(handler=cmd_up)


def _data_dir(args: argparse.Namespace) -> Path:
    """数据目录的绝对路径；没给就是 ``~/.xuanpu``。"""
    raw = Path(args.data_dir).expanduser() if args.data_dir else Path.home() / ".xuanpu"
    return raw.absolute()


def _load(data_dir: Path) -> ServerConfig:
    """读数据目录里的配置，用进程环境变量展开 ``${NAME}``。"""
    return load_config(data_dir / CONFIG_FILE, variables=dict(os.environ))


def _load_here(data_dir: Path) -> ServerConfig:
    """读配置；配置里的路径还指着别的目录（目录搬过、从备份拷来）就改到 ``data_dir`` 再读。"""
    config = _load(data_dir)
    moved_from = follow_data_dir(data_dir, config)
    if moved_from is None:
        return config
    print(f"数据目录从 {moved_from} 换到了 {data_dir}：以这里的数据为准，已改写 "
          f"{data_dir / CONFIG_FILE} 里的路径", flush=True)
    return _load(data_dir)


def _listen(data_dir: Path, args: argparse.Namespace) -> tuple[str, int]:
    """这次要监听的地址与端口：命令行给的优先，其次已有的配置，最后是缺省值。"""
    host, port = DEFAULT_HOST, DEFAULT_PORT
    if (data_dir / CONFIG_FILE).exists():
        listen = _load(data_dir).listen
        host, port = listen.host, listen.port
    return (args.host if args.host is not None else host,
            args.port if args.port is not None else port)


def _override(config: ServerConfig, args: argparse.Namespace) -> ServerConfig:
    """命令行给的 ``--host``/``--port``/``--public-url`` 覆盖这一次运行（重新校验，不改文件）。

    按别名导出再校验：``call_context`` 等段的字段只认别名（``keyId`` 等），按字段名导出会被拒。
    整份重新校验而不是 ``model_copy``：``public_url`` 要规整，``v1.test_auth`` 要看监听地址。

    Raises:
        ConfigError: 覆盖后的配置不合法（如端口越界、对外地址不是合法的源）。
    """
    data = config.model_dump(by_alias=True)
    if args.host is not None:
        data["listen"]["host"] = args.host
    if args.port is not None:
        data["listen"]["port"] = args.port
    if args.public_url is not None:
        data["public_url"] = args.public_url
    try:
        return ServerConfig.model_validate(data)
    except ValidationError as exc:
        # 原样抛出会带调用栈、退出码 1，systemd 会反复重启；转成配置错误以 3 退出
        problems = "".join(
            f"\n  - {'.'.join(str(part) for part in item['loc']) or '<根>'}：{item['msg']}"
            for item in exc.errors())
        raise ConfigError(f"命令行覆盖不合法{problems}") from exc


def _print_problems(problems: Sequence[Problem]) -> None:
    """把没过的检查打到 stderr。"""
    for problem in problems:
        print(f"问题：{problem.name}：{problem.detail}", file=sys.stderr)
        print(f"  怎么办：{problem.fix}", file=sys.stderr)


def _hint_public_url(config: ServerConfig) -> None:
    """监听全部网卡、对外地址却只有本机能访问时提示配 ``--public-url``（Review Focus 4）。"""
    host = urlsplit(config.public_url).hostname if config.public_url else None
    if is_any_address(config.listen.host) and (host is None or host in _LOOPBACK):
        print(f"提醒：现在听全部网卡，打印的链接用的是 {config.public_url}，只有本机打得开；"
              "对外访问请用 --public-url 给出别人能打开的地址（如 https://xuanpu.example.com）")


def _service_argv(config: ServerConfig, public_url: str | None) -> list[str]:
    """服务管理器要跑的命令：用当前的解释器跑 ``xuanpu up``，不依赖服务环境里的 PATH。

    命令行给了 ``--public-url`` 就一起带上（已初始化的目录上它不写进配置，不带就悄悄丢了）。
    """
    argv = [sys.executable, "-m", "cli.main", "up", "--data-dir", str(config.data_dir),
            "--host", config.listen.host, "--port", str(config.listen.port)]
    if public_url is not None:
        argv += ["--public-url", public_url]
    return argv


def _link_location(config: ServerConfig) -> str:
    """装成开机自启后，首位主人的设置链接打在哪里。"""
    if sys.platform == "darwin":
        return f"日志 {config.data_dir / 'logs' / 'xuanpu.out.log'}"
    return "journalctl --user -u xuanpu"


def _run_command(cmd: Sequence[str]) -> int:
    """执行一条命令，交回退出码（失败与否由 ``install_service`` 按命令判断）。"""
    # 命令由 install_service 拼出，不含外来输入
    return subprocess.run(list(cmd), check=False).returncode  # noqa: S603


def _install(config: ServerConfig, public_url: str | None) -> int:
    """装成开机自启，打印单元文件路径与设置链接在哪里看。"""
    try:
        path = install_service(_service_argv(config, public_url), platform=sys.platform,
                               home=Path.home(), run=_run_command)
    except (ValueError, subprocess.CalledProcessError) as exc:
        print(f"错误：装开机自启失败：{exc}", file=sys.stderr)
        return 1
    print(f"已装成开机自启：{path}")
    print("重启电脑后会自己起来")
    print(f"首位主人的设置链接（还没有主人时）与运行输出在：{_link_location(config)}")
    if sys.platform.startswith("linux"):
        print("提醒：没登录时也要起来的话，运行一次 loginctl enable-linger $USER")
    return 0


def _reset(data_dir: Path, email: str) -> int:
    """本机找回口令：数据目录必须已初始化。"""
    if not ((data_dir / CONFIG_FILE).exists() and (data_dir / ROOT_KEY_FILE).exists()):
        print(f"错误：数据目录 {data_dir} 还没初始化完，先运行 xuanpu up", file=sys.stderr)
        return 1
    try:
        link = asyncio.run(reset_link(_load_here(data_dir), email))
    except MissingPort as exc:
        print(f"错误：{exc}（找回口令要主人线 L1 的 OwnerBootstrap）", file=sys.stderr)
        return 1
    except InstanceLockHeld as exc:
        print(f"错误：{exc}（找回口令要先停掉正在跑的服务）", file=sys.stderr)
        return 1
    except NotFoundError as exc:
        print(f"错误：{exc}", file=sys.stderr)
        return 1
    print(f"找回链接（只能用一次，尽快打开）：{link}")
    return 0


def _start(data_dir: Path, args: argparse.Namespace) -> int:
    """检查、初始化、对齐数据目录，再装服务或前台跑。

    Raises:
        ConfigError: 配置不合法、数据目录半截初始化、打开了旧功能。
        MissingPort: 组合根缺端口。
    """
    host, port = _listen(data_dir, args)
    # 重装开机自启时服务自己正占着端口：只查别的
    problems = run_checks(host=host, port=port, check_port=not args.service)
    if problems:
        _print_problems(problems)
        return EXIT_CHECKS_FAILED
    if args.check:
        print(f"检查通过：本机能跑玄圃，{host}:{port} 空着")
        return 0
    created = ensure_initialized(data_dir, host=host, port=port, public_url=args.public_url)
    if created.created:
        print(f"已初始化 {data_dir}：配置在 {created.config_path}，"
              f"根凭据在 {created.root_key_path}（只有你能读）", flush=True)
    config = _override(_load_here(data_dir), args)
    _hint_public_url(config)
    if args.service:
        return _install(config, args.public_url)
    return asyncio.run(serve(config))


def cmd_up(args: argparse.Namespace) -> int:
    """``xuanpu up`` 的入口。

    配置类的错误（``ConfigError``、``MissingPort``）重跑也一样失败，以 ``EXIT_CHECKS_FAILED`` 退出：
    systemd 的 ``RestartPreventExitStatus`` 据此不再重启。
    """
    data_dir = _data_dir(args)
    if args.reset_password:
        return _reset(data_dir, args.reset_password)
    try:
        return _start(data_dir, args)
    except (ConfigError, MissingPort) as exc:
        print(f"错误：{exc}", file=sys.stderr)
        return EXIT_CHECKS_FAILED
