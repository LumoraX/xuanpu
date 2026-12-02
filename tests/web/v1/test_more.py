"""「更多」：在 Node 里跑十栏与表单的真脚本行为测试，并用真服务端组合根导出的表单再画一遍。"""

from __future__ import annotations

import base64
import json
import shutil
import subprocess
from pathlib import Path
from typing import TYPE_CHECKING, Any, cast

import pytest

from server.composition import compose_all, lane_modules
from server.kernel.commands import CommandBus
from server.kernel.config import ServerConfig

if TYPE_CHECKING:
    from collections.abc import Iterator

HERE = Path(__file__).parent
ROOT = HERE.parents[2]
SCHEMA = ROOT / "spec" / "forms" / "v1.schema.json"
FORMS_JS = ROOT / "web" / "static" / "v1" / "forms.js"
# 真组合根缺的端口由测试用的补齐模块给假实现（与 tests/server/test_v1_wiring.py 同一做法）
FILLER = "tests.fakes.composition_filler"


def _node() -> str:
    """Node 可执行文件；没有就跳过（静态测试不需要它）。"""
    node = shutil.which("node")
    if node is None:
        pytest.skip("此脚本行为测试需要 Node.js；静态测试不需要")
    return node


def _real_forms(locale: str) -> dict[str, Any]:
    """组合全部真组合模块（缺的端口补假实现），经命令总线导出某种语言的全部表单。"""
    key = base64.b64encode(b"k" * 32).decode()
    config = ServerConfig.model_validate({
        "data_dir": "/var/lib/xuanpu", "root_key_hash": "a" * 64,
        "master_keys": {"k1": key}, "primary_master_key": "k1",
        "v1": {"enabled": True, "test_auth": True, "core": {}}})
    composer = compose_all(config, modules=[*lane_modules(), FILLER])
    bus = cast("CommandBus", composer.port(CommandBus))
    return {"forms": [form.as_json() for form in bus.forms(locale)]}


@pytest.fixture(scope="module")
def real_forms_path(tmp_path_factory: pytest.TempPathFactory) -> Iterator[Path]:
    """真服务端的中文表单，写成临时 JSON 交给 Node 脚本。"""
    path = tmp_path_factory.mktemp("forms") / "real-forms.zh.json"
    path.write_text(json.dumps(_real_forms("zh"), ensure_ascii=False), encoding="utf-8")
    yield path


def test_more_behavior(real_forms_path: Path) -> None:
    """十栏归位、新命令不改代码就出现、列表只当文字、JSON 与 multipart、撤回、门前、没办成、密钥不留、重试同键、留痕翻页、真表单。"""
    node = _node()
    result = subprocess.run(
        [node, str(HERE / "more_behavior.cjs"), str(real_forms_path)],
        capture_output=True, text=True, timeout=180, check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert "more behavior passed" in result.stdout, result.stdout + result.stderr


def _exported_kinds() -> list[str]:
    """在 Node 里跑 forms.js，读出它认识的控件。"""
    script = (
        "const vm=require('node:vm');const fs=require('node:fs');const c={};c.globalThis=c;vm.createContext(c);"
        "vm.runInContext(fs.readFileSync(process.argv[1],'utf8'),c);"
        "console.log(JSON.stringify(c.XV1.forms.KINDS));"
    )
    out = subprocess.run([_node(), "-e", script, str(FORMS_JS)], capture_output=True, text=True,
                         timeout=60, check=True)
    return cast("list[str]", json.loads(out.stdout))


def test_forms_js_supports_every_schema_kind() -> None:
    """forms.js 认识的控件正好是规范里的十一种。"""
    schema = json.loads(SCHEMA.read_text(encoding="utf-8"))
    assert sorted(_exported_kinds()) == sorted(schema["$defs"]["field"]["properties"]["kind"]["enum"])


@pytest.mark.parametrize("locale", ["zh", "en"])
def test_real_forms_use_only_supported_kinds_and_sections(locale: str) -> None:
    """真服务端登记的每份表单：控件都在 forms.js 认识的里，栏目都在规范的十栏里。"""
    schema = json.loads(SCHEMA.read_text(encoding="utf-8"))
    sections = set(schema["properties"]["section"]["enum"])
    kinds = set(_exported_kinds())
    forms = _real_forms(locale)["forms"]
    assert forms, "组合根里应当登记了命令"
    for form in forms:
        assert form["section"] in sections, form["command"]
        for field in form["fields"]:
            assert field["kind"] in kinds, (form["command"], field["name"], field["kind"])
