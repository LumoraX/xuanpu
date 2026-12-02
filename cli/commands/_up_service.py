"""``xuanpu up --service``：装成开机自启（L2 设计稿第 5.2 节）。

macOS 用 launchd 用户代理（``~/Library/LaunchAgents/ai.xuanpu.up.plist``），日志写到数据目录下的
``logs/``；Linux 用 ``systemd --user``（``~/.config/systemd/user/xuanpu.service``），
日志进 journal。
单元文件只装一条命令：前台跑的 ``xuanpu up``（不含 ``--service``），出错由服务管理器拉起。
"""

from __future__ import annotations

import os
import shlex
import subprocess
import time
from collections.abc import Callable, Sequence
from pathlib import Path
from xml.sax.saxutils import escape

from cli.commands._up_checks import EXIT_CHECKS_FAILED

__all__ = ["LAUNCHD_LABEL", "LAUNCHD_NOT_LOADED", "SYSTEMD_UNIT", "install_service",
           "render_launchd", "render_systemd"]

LAUNCHD_LABEL = "ai.xuanpu.up"
"""launchd 用户代理的标签。"""

SYSTEMD_UNIT = "xuanpu.service"
"""systemd 用户单元的名字。"""
LAUNCHD_THROTTLE_SECONDS = 60
"""launchd 两次拉起之间至少隔几秒。"""

LAUNCHD_BOOTSTRAP_TRIES = 5
"""``launchctl bootstrap`` 最多试几次（刚 ``bootout`` 的代理可能还没拆完）。"""

LAUNCHD_BOOTSTRAP_BUSY = frozenset({5, 37})
"""``launchctl bootstrap`` 在代理还没拆完时的退出码：5（Input/output error）、37（Operation
already in progress）；只有这两种才重试。"""

LAUNCHD_BOOTSTRAP_PAUSE = 0.5
"""两次 ``bootstrap`` 之间隔几秒。"""

SYSTEMD_START_LIMIT_SECONDS = 300
"""systemd 限次的时间窗：窗内失败满 ``SYSTEMD_START_LIMIT_BURST`` 次就不再拉起。"""

SYSTEMD_START_LIMIT_BURST = 5
"""systemd 时间窗内最多拉起几次。"""


def render_launchd(argv: Sequence[str], *, log_dir: Path) -> str:
    """launchd 用户代理的 plist：登录即起（``RunAtLoad``），异常退出就再拉起（``KeepAlive``）。

    launchd 只能按「成功退出与否」决定拉不拉起，排除不了某个退出码；检查没过（退出码 3）时
    也会再拉起，所以 ``ThrottleInterval`` 放到 60 秒，不至于每 10 秒（缺省）空转一次。
    ``PYTHONUNBUFFERED=1``：输出写进日志文件时不按块缓冲，首位主人的设置链接立刻看得到。
    """
    args = "\n".join(f"    <string>{escape(item)}</string>" for item in argv)
    out = escape(str(log_dir / "xuanpu.out.log"))
    err = escape(str(log_dir / "xuanpu.err.log"))
    return f"""<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key><string>{LAUNCHD_LABEL}</string>
  <key>ProgramArguments</key>
  <array>
{args}
  </array>
  <key>RunAtLoad</key><true/>
  <key>KeepAlive</key>
  <dict>
    <key>SuccessfulExit</key><false/>
  </dict>
  <key>ThrottleInterval</key><integer>{LAUNCHD_THROTTLE_SECONDS}</integer>
  <key>EnvironmentVariables</key>
  <dict>
    <key>PYTHONUNBUFFERED</key><string>1</string>
  </dict>
  <key>StandardOutPath</key><string>{out}</string>
  <key>StandardErrorPath</key><string>{err}</string>
</dict>
</plist>
"""


_SYSTEMD_SPECIAL = frozenset(' \t\n"\'\\;')
"""ExecStart 里要加引号的字符：空白、引号、反斜杠，以及单独成词时是命令分隔符的分号。"""


def _systemd_word(arg: str) -> str:
    """按 systemd 的规则写一个命令行参数。

    ``%`` 是单元文件的占位符前缀，写成 ``%%``；``$`` 会被当成环境变量展开，写成 ``$$``；带空白、
    引号、反斜杠或分号的（以及空串）放进双引号，里面的 ``\\`` 与 ``"`` 用反斜杠转义。
    """
    text = arg.replace("%", "%%").replace("$", "$$")
    if text and not (_SYSTEMD_SPECIAL & set(text)):
        return text
    return '"' + text.replace("\\", "\\\\").replace('"', '\\"') + '"'


def render_systemd(argv: Sequence[str]) -> str:
    """systemd 用户单元：随用户会话起，被信号杀掉或意外退出就重启。

    ``RestartPreventExitStatus=3``（``EXIT_CHECKS_FAILED``）：``xuanpu up`` 检查没过（缺工具、
    端口被占）时以 3 退出，重启只会原样再失败，所以不重启，留给人看
    ``journalctl --user -u xuanpu``；崩溃（Python 未捕获的异常退出码是 1）、被 OOM 或 ``kill -9``
    杀掉的照样重启。配置类错误也以 3 退出；万一还有别的反复失败，``StartLimitIntervalSec`` 与
    ``StartLimitBurst`` 让它 300 秒内最多拉起 5 次，不会每 5 秒失败一次没有尽头。
    ``PYTHONUNBUFFERED=1``：输出进 journal 时不按块缓冲，首位主人的设置链接立刻看得到。
    """
    command = " ".join(_systemd_word(arg) for arg in argv)
    return f"""[Unit]
Description=玄圃（xuanpu）
After=network-online.target
StartLimitIntervalSec={SYSTEMD_START_LIMIT_SECONDS}
StartLimitBurst={SYSTEMD_START_LIMIT_BURST}

[Service]
Type=simple
Environment=PYTHONUNBUFFERED=1
ExecStart={command}
Restart=on-failure
RestartSec=5
RestartPreventExitStatus={EXIT_CHECKS_FAILED}

[Install]
WantedBy=default.target
"""


def _data_dir_of(argv: Sequence[str]) -> Path:
    """从命令里取 ``--data-dir`` 的值（launchd 的日志目录放在它下面）。"""
    items = list(argv)
    if "--data-dir" not in items or items.index("--data-dir") + 1 >= len(items):
        raise ValueError(f"服务命令里没有 --data-dir：{shlex.join(items)}")
    return Path(items[items.index("--data-dir") + 1])


Run = Callable[[Sequence[str]], int]
"""执行一条命令、交回退出码的函数。"""

Sleep = Callable[[float], None]
"""等若干秒的函数（测试换成只记下秒数的）。"""

LAUNCHD_NOT_LOADED = frozenset({3, 113})
"""``launchctl bootout`` 在代理没加载时的退出码：3（No such process）、113（找不到服务，
旧系统）。"""


def _check(run: Run, cmd: Sequence[str], *, tolerated: frozenset[int] = frozenset()) -> None:
    """执行命令；退出码不是 0 也不在 ``tolerated`` 里就抛 ``CalledProcessError``。"""
    code = run(cmd)
    if code != 0 and code not in tolerated:
        raise subprocess.CalledProcessError(code, list(cmd))


def _bootstrap(run: Run, cmd: Sequence[str], *, sleep: Sleep) -> None:
    """装上代理：刚卸下的代理可能还没拆完（退出码 5 或 37），隔 0.5 秒重试，最多试 5 次。

    Raises:
        subprocess.CalledProcessError: 别的退出码立刻抛；试满次数仍忙也抛。
    """
    for attempt in range(1, LAUNCHD_BOOTSTRAP_TRIES + 1):
        code = run(cmd)
        if code == 0:
            return
        if code not in LAUNCHD_BOOTSTRAP_BUSY or attempt == LAUNCHD_BOOTSTRAP_TRIES:
            raise subprocess.CalledProcessError(code, list(cmd))
        sleep(LAUNCHD_BOOTSTRAP_PAUSE)


def _install_launchd(argv: Sequence[str], *, home: Path, run: Run, sleep: Sleep) -> Path:
    """先卸下已加载的代理（重装时；没加载就照常往下），写 plist，再装上。"""
    log_dir = _data_dir_of(argv) / "logs"
    log_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    path = home / "Library" / "LaunchAgents" / f"{LAUNCHD_LABEL}.plist"
    domain = f"gui/{os.getuid()}"
    # 只容忍「没加载」这一种失败：别的退出码照样抛
    _check(run, ["launchctl", "bootout", f"{domain}/{LAUNCHD_LABEL}"],
           tolerated=LAUNCHD_NOT_LOADED)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(render_launchd(argv, log_dir=log_dir), encoding="utf-8")
    _bootstrap(run, ["launchctl", "bootstrap", domain, str(path)], sleep=sleep)
    return path


def _install_systemd(argv: Sequence[str], *, home: Path, run: Run) -> Path:
    """写单元，重载，登记开机自启，再重启（没在跑就是启动；单元改了也立刻生效）。"""
    path = home / ".config" / "systemd" / "user" / SYSTEMD_UNIT
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(render_systemd(argv), encoding="utf-8")
    _check(run, ["systemctl", "--user", "daemon-reload"])
    _check(run, ["systemctl", "--user", "enable", SYSTEMD_UNIT])
    _check(run, ["systemctl", "--user", "restart", SYSTEMD_UNIT])
    return path


def install_service(argv: Sequence[str], *, platform: str, home: Path, run: Run,
                    sleep: Sleep = time.sleep) -> Path:
    """写单元文件并交给服务管理器，返回单元文件的路径；可以重复跑（改地址、升级之后重装）。

    Args:
        argv: 服务要跑的命令（``xuanpu up --data-dir … --host … --port …``，不含 ``--service``）。
        platform: ``sys.platform`` 的取值：``darwin`` 或 ``linux``。
        home: 用户主目录。
        run: 执行一条命令，交回退出码。
        sleep: 重试 ``launchctl bootstrap`` 前等待用。

    Raises:
        ValueError: 不支持的平台，或命令里没有 ``--data-dir``。
        subprocess.CalledProcessError: 服务管理器的命令失败（卸下时「没加载」除外；装上时代理还没
            拆完会先重试几次）。
    """
    if platform == "darwin":
        return _install_launchd(argv, home=home, run=run, sleep=sleep)
    if platform.startswith("linux"):
        return _install_systemd(argv, home=home, run=run)
    raise ValueError(f"{platform} 上不支持装成开机自启：只支持 macOS（launchd）与 Linux（systemd）")
