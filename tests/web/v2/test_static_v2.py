"""第二版界面的静态验收（N8 稿第 6 节验收 2、21、22）：四样不变的计数、窄屏卡片按钮高度、新文件的语言包与字面量口径。

已有等价断言、这里不重复的：
- 中日韩字面量（含 ``v2/``、``more/people.js``，注释里的中文不算）与 ``innerHTML``：``tests/web/v1/test_static.py``
  的 ``test_no_cjk_literals_in_v1_scripts``、``test_no_cjk_in_v1_html_and_css``、``test_no_inner_html_and_no_conversation_reset_calls``
  扫的是 ``web/static/v1/`` 全部（除 ``locales/``）；
- 第二版语言包两边键一致、与主语言包不重名：``foundation_behavior.cjs``（``test_foundation.py``）；
- 行数与体积：``test_budget.py``；清单与图标：``test_assets.py``；
- 顶栏链接与 ``XV1.shell.routes`` 的运行时计数：``home_behavior.cjs``（``test_home.py``）。
"""

from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
V1 = ROOT / "web" / "static" / "v1"
MOUNTS = ("xv1-topbar", "xv1-stage", "xv1-overview", "xv1-conversation", "xv1-composer", "xv1-page")


def _array(path: Path, name: str) -> list[str]:
    """脚本里 ``const NAME = [...]`` 的字符串项（路由表按 ``name:`` 取）。"""
    text = path.read_text(encoding="utf-8")
    match = re.search(rf"const {name} = \[(.*?)\];", text, flags=re.S)
    assert match, (path.name, name)
    body = re.sub(r"//[^\n]*", "", match.group(1))
    if "{" in body:
        return re.findall(r'name: "([^"]+)"', body)
    return re.findall(r'"([^"]+)"', body)


def test_four_things_unchanged() -> None:
    """验收 2：首页挂载点仍 6 个、路由 9 项、「我」8 页、「更多」10 栏。"""
    html = (V1 / "index.html").read_text(encoding="utf-8")
    ids = re.findall(r'\sid="(xv1-[a-z]+)"', html.split("<script", 1)[0])
    assert tuple(i for i in ids if i in MOUNTS) == MOUNTS
    assert len(MOUNTS) == 6
    routes = _array(V1 / "shell.js", "ROUTES")
    assert routes == ["home", "login", "signup", "setup", "verify", "reset", "space", "more", "me"]
    pages = _array(V1 / "me" / "index.js", "PAGES")
    assert pages == ["soul", "profile", "usage", "model-key", "notifications", "connections",
                     "account", "memory"]
    sections = _array(V1 / "more.js", "SECTIONS")
    assert sections == ["files", "matters", "todos", "calendar", "reminders", "people",
                        "connections", "grants", "records", "settings"]


def _media_blocks(css: str, query: str) -> list[str]:
    """``@media (query)`` 块的内容（按大括号配对）。"""
    blocks = []
    for match in re.finditer(re.escape(f"@media ({query})") + r"\s*\{", css):
        depth, start = 1, match.end()
        i = start
        while depth:
            depth += {"{": 1, "}": -1}.get(css[i], 0)
            i += 1
        blocks.append(css[start:i - 1])
    return blocks


def test_card_buttons_are_44px_on_narrow_screens() -> None:
    """验收 22：``max-width: 600px`` 下 ``.xv1-msg-card .xv1-button`` 的 ``min-height`` 是 44px。"""
    css = re.sub(r"/\*.*?\*/", "", (V1 / "v1.css").read_text(encoding="utf-8"), flags=re.S)
    rules = "".join(_media_blocks(css, "max-width: 600px"))
    match = re.search(r"\.xv1-msg-card \.xv1-button\s*\{([^}]*)\}", rules)
    assert match and re.search(r"min-height:\s*44px", match.group(1))
