"""``xuanpu up --service``：装成开机自启（L2 设计稿第 5.2 节）。

macOS 用 launchd 用户代理（``~/Library/LaunchAgents/ai.xuanpu.up.plist``），日志写到数据目录下的
``logs/``；Linux 用 ``systemd --user``（``~/.config/systemd/user/xuanpu.service``），
日志进 journal。
单元文件只装一条命令：前台跑的 ``xuanpu up``（不含 ``--service``），出错由服务管理器拉起。
"""

from __future__ import annotations

import os
import shlex
from pathlib import Path
from typing import TYPE_CHECKING
from xml.sax.saxutils import escape

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence

__all__ = ["LAUNCHD_LABEL", "SYSTEMD_UNIT", "install_service", "render_launchd",
           "render_systemd"]

LAUNCHD_LABEL = "ai.xuanpu.up"
"""launchd 用户代理的标签。"""

SYSTEMD_UNIT = "xuanpu.service"
"""systemd 用户单元的名字。"""


def render_launchd(argv: Sequence[str], *, log_dir: Path) -> str:
    """launchd 用户代理的 plist：登录即起（``RunAtLoad``），异常退出就再拉起（``KeepAlive``）。"""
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
  <key>StandardOutPath</key><string>{out}</string>
  <key>StandardErrorPath</key><string>{err}</string>
</dict>
</plist>
"""


def render_systemd(argv: Sequence[str]) -> str:
    """systemd 用户单元：随用户会话起，失败重启。"""
    return f"""[Unit]
Description=玄圃（xuanpu）
After=network-online.target

[Service]
Type=simple
ExecStart={shlex.join(argv)}
Restart=on-failure
RestartSec=5

[Install]
WantedBy=default.target
"""


def _data_dir_of(argv: Sequence[str]) -> Path:
    """从命令里取 ``--data-dir`` 的值（launchd 的日志目录放在它下面）。"""
    items = list(argv)
    if "--data-dir" not in items or items.index("--data-dir") + 1 >= len(items):
        raise ValueError(f"服务命令里没有 --data-dir：{shlex.join(items)}")
    return Path(items[items.index("--data-dir") + 1])


def install_service(argv: Sequence[str], *, platform: str, home: Path,
                    run: Callable[[Sequence[str]], None]) -> Path:
    """写单元文件并交给服务管理器，返回单元文件的路径。

    Args:
        argv: 服务要跑的命令（``xuanpu up --data-dir … --host … --port …``，不含 ``--service``）。
        platform: ``sys.platform`` 的取值：``darwin`` 或 ``linux``。
        home: 用户主目录。
        run: 执行一条命令，失败时抛异常。

    Raises:
        ValueError: 不支持的平台，或命令里没有 ``--data-dir``。
    """
    if platform == "darwin":
        log_dir = _data_dir_of(argv) / "logs"
        log_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        path = home / "Library" / "LaunchAgents" / f"{LAUNCHD_LABEL}.plist"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(render_launchd(argv, log_dir=log_dir), encoding="utf-8")
        run(["launchctl", "bootstrap", f"gui/{os.getuid()}", str(path)])
        return path
    if platform.startswith("linux"):
        path = home / ".config" / "systemd" / "user" / SYSTEMD_UNIT
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(render_systemd(argv), encoding="utf-8")
        run(["systemctl", "--user", "daemon-reload"])
        run(["systemctl", "--user", "enable", "--now", SYSTEMD_UNIT])
        return path
    raise ValueError(f"{platform} 上不支持装成开机自启：只支持 macOS（launchd）与 Linux（systemd）")
