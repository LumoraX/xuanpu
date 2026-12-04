"""第二版界面的资源（N8 稿第 5.9 节 N6 请求 5、验收 23）：网页应用清单、两张图标、``<link rel="manifest">`` 与按需脚本清单。"""

from __future__ import annotations

import json
import re
import struct
from pathlib import Path

from web.v1_assets import read_manifest

V1 = Path(__file__).resolve().parents[3] / "web" / "static" / "v1"


def _png_size(path: Path) -> tuple[int, int]:
    """读 PNG 头里 IHDR 的宽高。"""
    head = path.read_bytes()[:24]
    assert head[:8] == b"\x89PNG\r\n\x1a\n" and head[12:16] == b"IHDR", path.name
    width, height = struct.unpack(">II", head[16:24])
    return width, height


def test_web_app_manifest_is_valid_and_points_at_both_icons() -> None:
    """清单是合法 JSON：名字、起始地址与范围是站点根、独立窗口、主色同 v1.css；192 与 512 两张图标都在且像素对。"""
    manifest = json.loads((V1 / "manifest.webmanifest").read_text(encoding="utf-8"))
    assert manifest["name"] == "玄圃" and manifest["short_name"]
    assert manifest["start_url"] == "/" and manifest["scope"] == "/"
    assert manifest["display"] == "standalone"
    accent = re.search(r"--xv1-accent:\s*(#[0-9a-fA-F]{6})", (V1 / "v1.css").read_text(encoding="utf-8"))
    assert accent and manifest["theme_color"].lower() == accent[1].lower()
    assert re.fullmatch(r"#[0-9a-fA-F]{6}", manifest["background_color"])
    sizes = {}
    for icon in manifest["icons"]:
        assert icon["type"] == "image/png"
        path = V1 / icon["src"].removeprefix("/assets/v1/")
        assert icon["src"].startswith("/assets/v1/icons/") and path.is_file(), icon["src"]
        sizes[icon["sizes"]] = _png_size(path)
    assert sizes == {"192x192": (192, 192), "512x512": (512, 512)}


def test_index_links_the_manifest_and_lists_the_people_view() -> None:
    """主壳页面有带指纹的 ``<link rel="manifest">``；按需脚本清单里有「人与关系」。"""
    html = (V1 / "index.html").read_text(encoding="utf-8")
    assert re.search(r'<link rel="manifest" href="/assets/v1/manifest\.webmanifest\?v=[0-9a-f]{16}">', html)
    assert "more/people.js" in read_manifest(html)
