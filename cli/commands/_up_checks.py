"""``xuanpu up`` 的第一步：检查本机能不能跑玄圃（L2 设计稿第 5.2 节）。

逐项检查 Python 版本、``sqlite3`` 的 FTS5 与 ``trigram`` 分词、本机沙盒工具（Linux 的 ``bwrap``、
macOS 的 ``sandbox-exec``）、端口能不能绑；缺什么说什么、怎么装，交给调用方打印，不往下走。
"""

from __future__ import annotations

import errno
import shutil
import socket
import sqlite3
import sys
from collections.abc import Callable  # noqa: TC003 —— 默认参数的标注
from dataclasses import dataclass

__all__ = ["EXIT_CHECKS_FAILED", "Problem", "run_checks"]

EXIT_CHECKS_FAILED = 3
"""检查没过（缺工具、端口被占等）时 ``xuanpu up`` 的退出码：与崩溃（Python 未捕获的异常是 1）分开，
开机自启的 systemd 单元据此不重启（``RestartPreventExitStatus``），崩溃照常重启。"""

MIN_PYTHON = (3, 12)
"""最低的 Python 版本。"""


@dataclass(frozen=True)
class Problem:
    """一项没过的检查。

    Attributes:
        name: 检查项，如 ``bwrap``、``端口 8420``。
        detail: 哪里不对。
        fix: 怎么办。
    """

    name: str
    detail: str
    fix: str


def _try_bind(host: str, port: int) -> None:
    """按 uvicorn 的方式（``SO_REUSEADDR``）试绑一下端口，马上放开；绑不上抛 ``OSError``。"""
    infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM, flags=socket.AI_PASSIVE)
    family, kind, proto, _, address = infos[0]
    with socket.socket(family, kind, proto) as sock:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        sock.bind(address)


def _check_python() -> list[Problem]:
    """Python 版本够不够。"""
    if sys.version_info[:2] >= MIN_PYTHON:
        return []
    found = ".".join(str(part) for part in sys.version_info[:3])
    return [Problem("Python", f"当前是 {found}，玄圃要 3.12 或更新",
                    "用 uv 装：uv python install 3.12，再重新安装 xuanpu")]


def _check_sqlite() -> list[Problem]:
    """``sqlite3`` 带不带 FTS5 与 ``trigram`` 分词：在内存库里建一张虚表试一下。"""
    conn = sqlite3.connect(":memory:")
    try:
        conn.execute("CREATE VIRTUAL TABLE probe USING fts5(body, tokenize='trigram')")
    except sqlite3.OperationalError as exc:
        return [Problem("sqlite3 FTS5", f"SQLite {sqlite3.sqlite_version} 建不了全文索引：{exc}",
                        "换一个带 FTS5 的 Python（uv python install 3.12 装的就带；"
                        "SQLite 要 3.34 或更新才有 trigram 分词）")]
    finally:
        conn.close()
    return []


def _check_sandbox(platform: str, which: Callable[[str], str | None]) -> list[Problem]:
    """本机沙盒工具在不在：Linux 用 ``bwrap``，macOS 用系统自带的 ``sandbox-exec``。"""
    if platform.startswith("linux"):
        if which("bwrap") is None:
            return [Problem("bwrap", "找不到 bwrap：匠人在本机沙盒里干活要用它",
                            "Debian/Ubuntu：sudo apt install bubblewrap；"
                            "Fedora：sudo dnf install bubblewrap；Arch：sudo pacman -S bubblewrap")]
        return []
    if platform == "darwin":
        if which("sandbox-exec") is None:
            return [Problem("sandbox-exec", "找不到 macOS 自带的 sandbox-exec（应在 /usr/bin）",
                            "确认 /usr/bin 在 PATH 里；系统被裁剪过的话需要恢复系统自带工具")]
        return []
    return [Problem("本机沙盒", f"{platform} 上没有玄圃支持的本机沙盒",
                    "在 Linux 或 macOS 上装，或用 Docker：docker run -p 8420:8420 -v xuanpu:/data "
                    "<镜像> up --data-dir /data --host 0.0.0.0")]


def _check_port(host: str, port: int, bind: Callable[[str, int], None]) -> list[Problem]:
    """端口能不能绑。"""
    try:
        bind(host, port)
    except OSError as exc:
        reason = exc.strerror or str(exc)
        if exc.errno in (errno.EACCES, errno.EPERM):
            fix = (f"没有权限监听 {host}:{port}：换一个 1024 以上的端口（--port 8421），"
                   "或检查本机的安全策略与防火墙")
        else:
            fix = (f"换一个端口（--port 8421），或停掉占用 {port} 的程序"
                   f"（lsof -i :{port} 看是谁）")
        return [Problem(f"端口 {port}", f"{host}:{port} 绑不上：{reason}", fix)]
    return []


def run_checks(*, host: str, port: int, platform: str = sys.platform,
               which: Callable[[str], str | None] = shutil.which,
               bind: Callable[[str, int], None] = _try_bind,
               check_port: bool = True) -> list[Problem]:
    """跑全部检查，返回没过的项；全过时是空列表。

    Args:
        host: 要监听的地址。
        port: 要监听的端口。
        platform: 平台名（``sys.platform`` 的取值）。
        which: 按名字找可执行文件，找不到返回 None。
        bind: 试绑端口，绑不上抛 ``OSError``。
        check_port: 查不查端口；重装开机自启时服务自己正占着端口，不查。
    """
    port_problems = _check_port(host, port, bind) if check_port else []
    return [*_check_python(), *_check_sqlite(), *_check_sandbox(platform, which), *port_problems]
