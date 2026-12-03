"""第一版主壳的静态约束：资源指纹跟随字节、清单覆盖按需脚本、没有中日韩字面量、语言包键一致、不用 innerHTML、不调新对话或清空接口。"""

from __future__ import annotations

import hashlib
import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

from web import static_dir
from web.v1_assets import read_manifest, refresh

V1 = static_dir() / "v1"
CHECK = Path(__file__).with_name("static_check.cjs")
CJK = re.compile("[　-鿿＀-￯]")
CORE = ["locales/zh.js", "locales/en.js", "i18n.js", "api.js", "loader.js", "shell.js"]
MOUNTS = ("xv1-topbar", "xv1-stage", "xv1-overview", "xv1-conversation", "xv1-composer", "xv1-page")


def _node() -> str:
    """取 node 可执行文件；没有就跳过（与旧入口的行为测试同样写法）。"""
    node = shutil.which("node")
    if node is None:
        pytest.skip("此静态检查需要 Node.js 解析脚本")
    return node


def _run_check(*args: str) -> object:
    """调 static_check.cjs，返回它打印的 JSON。"""
    result = subprocess.run([_node(), str(CHECK), *args], capture_output=True, text=True, timeout=60, check=False)
    assert result.returncode == 0, result.stdout + result.stderr
    return json.loads(result.stdout)


def _digest(path: Path) -> str:
    """文件字节的 sha256 前 16 位。"""
    return hashlib.sha256(path.read_bytes()).hexdigest()[:16]


def _html() -> str:
    """主壳页面原文。"""
    return (V1 / "index.html").read_text(encoding="utf-8")


def _legacy_assets() -> list[str]:
    """页面引用的 v1/ 之外的资源（舞台皮肤原样复用的旧入口脚本与样式），路径相对静态目录。"""
    names = re.findall(r'(?:src|href)="/assets/([^"?]+)', _html())
    return [name for name in names if not name.startswith("v1/")]


def _v1_files(*suffixes: str, include_locales: bool = False) -> list[Path]:
    """v1/ 下指定后缀的文件；默认不含 locales/。"""
    return sorted(
        p for p in V1.rglob("*") if p.suffix in suffixes and (include_locales or "locales" not in p.relative_to(V1).parts)
    )


def test_index_asset_fingerprints_follow_bytes() -> None:
    """index.html 引用的样式与首屏脚本指纹等于实际字节的摘要（v1/ 之外原样复用的舞台皮肤资源同样）；
    第一个样式是 v1.css，首屏脚本顺序固定在前、shell.js 最后。"""
    html = _html()
    urls = re.findall(r'(?:src|href)="(/assets/[^"]+)"', html)
    styles = [u.split("?")[0].removeprefix("/assets/") for u in re.findall(r'href="(/assets/[^"]+)"', html)]
    assert styles[0] == "v1/v1.css"
    scripts = [u.split("?")[0].removeprefix("/assets/v1/") for u in re.findall(r'src="(/assets/[^"]+)"', html)]
    assert scripts[: len(CORE) - 1] == CORE[:-1] and scripts[-1] == "shell.js", scripts
    for url in urls:
        name = url.split("?")[0].removeprefix("/assets/")
        assert url == f"/assets/{name}?v={_digest(static_dir() / name)}", name


def test_manifest_covers_every_lazy_script_with_current_fingerprint() -> None:
    """清单里每个按需脚本的指纹跟随字节；v1/ 下不在首屏的 .js 全部在清单里，清单里也没有多余的。"""
    html = _html()
    manifest = read_manifest(html)
    for name, digest in manifest.items():
        assert digest == _digest(V1 / name), name
    referenced = {m for m in re.findall(r'<script[^>]*\ssrc="/assets/v1/([^"?]+)', html)}
    lazy = {p.relative_to(V1).as_posix() for p in V1.rglob("*.js")} - referenced
    assert set(manifest) == lazy
    assert {"more.js", "me/index.js"} <= set(manifest)


def test_refresh_is_idempotent_and_follows_bytes(tmp_path: Path) -> None:
    """刷新幂等；改了首屏脚本或按需脚本的字节，刷新后两处指纹都跟着变；清单写了不存在的文件就报错。"""
    shutil.copytree(V1, tmp_path / "v1")
    for name in _legacy_assets():
        (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(static_dir() / name, tmp_path / name)
    page = tmp_path / "v1" / "index.html"
    refresh(tmp_path)
    assert page.read_text(encoding="utf-8") == _html()
    (tmp_path / "v1" / "more.js").write_text("// changed\n", encoding="utf-8")
    (tmp_path / "v1" / "shell.js").write_text("// changed too\n", encoding="utf-8")
    refresh(tmp_path)
    html = page.read_text(encoding="utf-8")
    assert read_manifest(html)["more.js"] == _digest(tmp_path / "v1" / "more.js")
    assert f'/assets/v1/shell.js?v={_digest(tmp_path / "v1" / "shell.js")}"' in html
    refresh(tmp_path)
    assert page.read_text(encoding="utf-8") == html
    (tmp_path / "v1" / "more.js").unlink()
    with pytest.raises(FileNotFoundError):
        refresh(tmp_path)


def test_index_has_mount_points_and_no_visible_text() -> None:
    """主壳六个挂载点齐全；页面本身不写可见文字（全部由脚本按语言填）。"""
    html = _html()
    for mount in MOUNTS:
        assert f'id="{mount}"' in html, mount
    visible = re.sub(r"<script\b.*?</script>|<style\b.*?</style>|<title>.*?</title>|<!--.*?-->|<[^>]+>", "", html, flags=re.S)
    assert visible.strip() == ""


def test_static_checker_strips_only_comments(tmp_path: Path) -> None:
    """检查工具本身：注释里的中文不算；字符串、模板（含 ${} 嵌套）、正则里的「//」不会被误当注释。"""
    sample = tmp_path / "sample.js"
    sample.write_text(
        "// 注释里的中文没关系\n"
        "/* 块注释\n 也没关系 */\n"
        'const a = "http://x" + 1; // 行尾注释\n'
        "const b = /[/*]+/g.test(a) ? `${a + `${'//'}`}` : 2 / 3;\n"
        "const c = '中';\n"
        "const d = `x${{ k: 1 }.k}y文`;\n",
        encoding="utf-8",
    )
    hits = _run_check("cjk", str(sample))
    assert isinstance(hits, list)
    assert [h["line"] for h in hits] == [6, 7]


def test_static_checker_is_not_fooled_by_regex_after_parens_or_escapes(tmp_path: Path) -> None:
    """检查工具对刻意绕过的写法：条件括号与语句块之后的正则不当除号（否则后半行被当注释吞掉），字面量里的 \\u 转义也算中文。"""
    sample = tmp_path / "evasive.js"
    lines = [
        'if (ok) /[//]/.test(s); const z = "中";',  # 1：if 条件之后是正则，「//」不是注释
        'while (x) /a/.test(y), w = "中";',  # 2
        "for (;;) /x/g.exec(s); const t = '中';",  # 3
        'if (a) { b(); } /[//]/.test(s); const u = "中";',  # 4：语句块之后也是正则
        "const q = (a) / 2; // 中文注释",  # 5：普通括号之后是除号，注释照常去掉，不算
        'const e1 = "\\u4e2d";',  # 6：\u 转义写出的中文
        "const e2 = '\\u{4E2D}';",  # 7：\u{} 转义
        "const e3 = `${x}\\u4e2d`;",  # 8：模板文字段里的转义
        'const e4 = "\\\\u4e2d";',  # 9：转义的反斜杠加字母 u，不是中文，不算
        "const e5 = /[\\u4e00-\\u9fff]/.test(s);",  # 10：正则里的转义范围不是界面文字，不算
        'const e6 = "\\ud840\\udc00";',  # 11：代理对写出的扩展 B 汉字
        'const e7 = "\\u00e9";',  # 12：非中日韩的转义，不算
    ]
    sample.write_text("\n".join(lines) + "\n", encoding="utf-8")
    hits = _run_check("cjk", str(sample))
    assert isinstance(hits, list)
    assert [h["line"] for h in hits] == [1, 2, 3, 4, 6, 7, 8, 11]


def test_no_cjk_literals_in_v1_scripts() -> None:
    """v1/ 下除 locales/ 外的脚本，去掉注释后没有中日韩字符。"""
    hits = _run_check("cjk", *(str(p) for p in _v1_files(".js")))
    assert hits == []


def test_no_cjk_in_v1_html_and_css() -> None:
    """v1/ 下的 HTML（去掉 <!-- -->）与 CSS（去掉 /* */）没有中日韩字符。"""
    for path in _v1_files(".html", ".css"):
        text = path.read_text(encoding="utf-8")
        pattern = r"<!--.*?-->" if path.suffix == ".html" else r"/\*.*?\*/"
        stripped = re.sub(pattern, "", text, flags=re.S)
        assert not CJK.search(stripped), path


def test_locale_keys_identical() -> None:
    """zh 与 en 两份语言包的键完全一致。"""
    keys = _run_check("keys", str(V1 / "locales" / "zh.js"), str(V1 / "locales" / "en.js"))
    assert isinstance(keys, dict)
    assert keys["zh"] == keys["en"]
    assert {"brand", "nav_more", "nav_me", "embedded_refused"} <= set(keys["zh"])


def test_zh_has_no_organization_words() -> None:
    """中文文案不出现「企业」「租户」「员工」。"""
    text = (V1 / "locales" / "zh.js").read_text(encoding="utf-8")
    for word in ("企业", "租户", "员工"):
        assert word not in text, word


def test_no_inner_html_and_no_conversation_reset_calls() -> None:
    """v1/ 下不用 innerHTML；没有「新对话」「清空对话」一类的接口调用。"""
    for path in _v1_files(".js", ".html", include_locales=True):
        text = path.read_text(encoding="utf-8")
        assert "innerHTML" not in text, path
        for banned in ("/v1/workspace/messages/clear", "/v2/conversation/new", "/v2/conversation/clear"):
            assert banned not in text, (path, banned)
