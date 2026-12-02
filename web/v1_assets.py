"""第一版主壳的资源指纹：按实际字节刷新 v1/index.html 里 /assets/... 的 ?v= 与按需脚本清单，重复执行幂等。

清单是 index.html 里的 ``<script type="application/json" id="xv1-manifest">``，键是相对 v1/ 的脚本路径
（如 ``more.js``、``me/index.js``），值是该文件字节的 sha256 前 16 位。新增按需脚本时先在清单里加一个键，
再运行 ``python -m web.v1_assets``；本模块只刷新值，不增删键。
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
from pathlib import Path

from web import static_dir

__all__ = ["fingerprint", "main", "read_manifest", "refresh"]

PAGE = Path("v1") / "index.html"
# 页面里的样式与脚本地址：/assets/<路径>（第一版自己的在 v1/ 下；舞台皮肤原样复用旧入口的 courtyard-*.js 等），可能已带旧的 ?v=
_ASSET_URL = re.compile(r'((?:src|href)=")/assets/([^"?]+)(?:\?[^"]*)?"')
# 内嵌的按需脚本指纹清单
_MANIFEST = re.compile(r'(<script type="application/json" id="xv1-manifest">)(.*?)(</script>)', re.S)
_MANIFEST_KEY = re.compile(r"^[a-z0-9][a-z0-9_-]*(?:/[a-z0-9][a-z0-9_-]*)*\.js$")


def fingerprint(path: Path) -> str:
    """文件字节的 sha256 前 16 位；文件不存在时抛 FileNotFoundError。"""
    return hashlib.sha256(path.read_bytes()).hexdigest()[:16]


def read_manifest(html: str) -> dict[str, str]:
    """从页面原文里读出按需脚本清单；缺清单、不是字符串到字符串的对象、键不像相对脚本路径时抛 ValueError。"""
    match = _MANIFEST.search(html)
    if match is None:
        raise ValueError("v1/index.html 缺少 id=xv1-manifest 的清单")
    data = json.loads(match[2])
    if not isinstance(data, dict):
        raise ValueError("清单必须是 JSON 对象")
    manifest: dict[str, str] = {}
    for key, value in data.items():
        if not isinstance(value, str) or not _MANIFEST_KEY.match(key):
            raise ValueError(f"清单条目不合法：{key!r}: {value!r}")
        manifest[key] = value
    return manifest


def _render_manifest(manifest: dict[str, str]) -> str:
    """清单的固定写法：键排序、两格缩进，前后各一个换行。"""
    return "\n" + json.dumps(manifest, indent=2, sort_keys=True) + "\n"


def refresh(directory: Path) -> None:
    """按 directory（即 web/static）下的实际字节重写 v1/index.html 的两处指纹；内容没变就不写文件。"""
    page = directory / PAGE
    original = page.read_text(encoding="utf-8")

    def asset(match: re.Match[str]) -> str:
        """把一个 /assets/... 地址换成带当前指纹的写法（路径相对静态目录，v1/ 之外的旧入口资源同样处理）。"""
        return f'{match[1]}/assets/{match[2]}?v={fingerprint(directory / match[2])}"'

    html = _ASSET_URL.sub(asset, original)
    manifest = read_manifest(html)
    fresh = {name: fingerprint(directory / "v1" / name) for name in manifest}

    def body(match: re.Match[str]) -> str:
        """清单标签内换成刷新后的 JSON。"""
        return match[1] + _render_manifest(fresh) + match[3]

    html = _MANIFEST.sub(body, html, count=1)
    if html != original:
        page.write_text(html, encoding="utf-8")


def main(argv: list[str] | None = None) -> None:
    """命令行入口：``python -m web.v1_assets [--static-dir 目录]``，默认刷新随包发布的 web/static。"""
    parser = argparse.ArgumentParser(description="刷新第一版主壳 v1/index.html 的资源指纹与按需脚本清单")
    parser.add_argument("--static-dir", type=Path, default=None, help="静态资源目录（默认随包发布的 web/static）")
    args = parser.parse_args(argv)
    directory: Path = args.static_dir if args.static_dir is not None else static_dir()
    refresh(directory)
    print(f"已刷新 {directory / PAGE}")


if __name__ == "__main__":
    main()
