"""第三版端到端场景 B5 + B6：官方市场验签、篡改硬拒、风险二次确认、按主人托管与皮肤沙盒。"""

from __future__ import annotations

import base64
import io
import json
import sys
import zipfile
from typing import TYPE_CHECKING

import pytest

from cli.main import main as cli_main
from server.contexts.vault.api import VaultApi
from server.kernel.errors import PlatformError
from server.kernel.plugins.host_v3.ui_assets import SANDBOX_CSP
from server.kernel.plugins.ports import BrowserSandboxPort
from tests.e2e.v3.conftest import open_v3_world

if TYPE_CHECKING:
    from pathlib import Path


def _zip_bytes(files: dict[str, str]) -> bytes:
    """将内存文件映射打包成标准 zip 字节流。"""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for path, content in sorted(files.items()):
            zf.writestr(path, content.encode("utf-8"))
    return buf.getvalue()


async def test_b5_b6_official_market_tamper_risk_per_owner_isolation_and_sandbox_iframe(
    tmp_path: Path,
) -> None:
    """B5 + B6 全真闭环：CLI 签发官方皮肤 → 一键安装与 iframe 沙盒 CSP → 篡改硬拒 → 外部包二次确认 → 按主人隔离与三选一卸载 → 进程外浏览器零 playwright。"""
    # 1. 用真实 CLI `xuanpu plugin-sign` 生成官方根密钥并对一款第三方皮肤插件打包签名入镜像目录
    priv_key = tmp_path / "official.key"
    pub_key_file = tmp_path / "official.pub"
    mirror_dir = tmp_path / "mirror"
    mirror_dir.mkdir()
    assert cli_main([
        "plugin-sign", "keygen",
        "--private-out", str(priv_key),
        "--public-out", str(pub_key_file),
    ]) == 0
    official_pub = pub_key_file.read_text(encoding="utf-8").strip()

    skin_src = tmp_path / "skin_src"
    (skin_src / "ui").mkdir(parents=True)
    (skin_src / "plugin.yaml").write_text(
        "\n".join([
            "id: official.skin.zen",
            "version: 1.0.0",
            "kind: skin",
            "isolation: frontend",
            "displayName: 禅意庭院",
            "description: 第三方沙盒皮肤样例",
        ]) + "\n",
        encoding="utf-8",
    )
    (skin_src / "ui/index.html").write_text(
        "<!doctype html><html><body><canvas id='zen'></canvas></body></html>",
        encoding="utf-8",
    )

    signed_zip = mirror_dir / "official.skin.zen-1.0.0.zip"
    index_file = mirror_dir / "index.json"
    assert cli_main([
        "plugin-sign", "sign",
        str(skin_src),
        "--key", str(priv_key),
        "--output", str(signed_zip),
        "--issuer", "lumorax_market",
        "--index", str(index_file),
    ]) == 0
    assert cli_main([
        "plugin-sign", "verify",
        str(signed_zip),
        "--public-key", official_pub,
        "--index", str(index_file),
    ]) == 0

    async with open_v3_world(
        tmp_path,
        market_extra={
            "index_url": "",
            "official_public_keys": [official_pub],
            "mirror_dirs": [str(mirror_dir)],
        },
    ) as world:
        client = world.client
        _, scope_a, h_a = await world.register_person(
            "own_alice_m", display_name="主人甲", email="alice.m@x.test",
        )
        _, _, h_b = await world.register_person(
            "own_bob_m", display_name="主人乙", email="bob.m@x.test",
        )

        # 2. 官方市场搜索 → 主人甲、主人乙分别一键安装官方签名皮肤
        items_res = await client.get("/v2/market/items?q=禅意", headers=h_a)
        assert items_res.status_code == 200
        assert [i["plugin_id"] for i in items_res.json()["items"]] == ["official.skin.zen"]

        for hdr in (h_a, h_b):
            inst = await client.post(
                "/v2/market/install",
                json={"plugin_id": "official.skin.zen", "version": "1.0.0"},
                headers=hdr,
            )
            assert inst.status_code == 200, inst.text
            assert inst.json()["ok"] is True

        # 3. 第三方皮肤挂载与沙盒 CSP 核验：mode == "sandbox_iframe"，绝无 allow-same-origin
        ui_res = await client.get("/v2/plugins/ui", headers=h_a)
        assert ui_res.status_code == 200
        ui_items = ui_res.json()["items"]
        assert len(ui_items) == 1
        assert ui_items[0]["plugin_id"] == "official.skin.zen"
        assert ui_items[0]["mode"] == "sandbox_iframe"
        assert ui_items[0]["slot"] == "stage-skin"

        asset_res = await client.get(
            "/v2/plugins/ui/official.skin.zen/assets/ui/index.html", headers=h_a,
        )
        assert asset_res.status_code == 200
        assert asset_res.headers.get("content-security-policy") == SANDBOX_CSP
        assert "allow-same-origin" not in SANDBOX_CSP
        assert asset_res.headers.get("x-content-type-options") == "nosniff"

        # 4. 篡改官方签名包 1 字节 → 即使显式传 risk_accepted=True 仍硬拒（绝不降级）
        sig_payload = json.loads(signed_zip.with_suffix(".sig.json").read_text(encoding="utf-8"))
        tampered = bytearray(signed_zip.read_bytes())
        tampered[-1] ^= 0xFF
        tamper_res = await client.post(
            "/v2/market/install",
            json={
                "archive_base64": base64.b64encode(bytes(tampered)).decode("ascii"),
                "signature": sig_payload,
                "risk_accepted": True,
            },
            headers=h_a,
        )
        assert tamper_res.status_code == 400
        assert tamper_res.json()["error"]["code"] == "signature_tampered"

        # 5. 未签名外部技能包 → 预检拿到 15 分钟 risk_token → 未确认 409 → 二次确认后安装成功
        ext_zip = _zip_bytes({
            "plugin.yaml": (
                "id: community.skill.notes\n"
                "version: 1.0.0\n"
                "kind: skill\n"
                "isolation: data\n"
                "displayName: 社区笔记整理\n"
            ),
            "SKILL.md": "整理个人会议笔记要点。\n",
        })
        ext_b64 = base64.b64encode(ext_zip).decode("ascii")
        first_ext = await client.post(
            "/v2/market/install",
            json={"archive_base64": ext_b64, "risk_accepted": False},
            headers=h_a,
        )
        assert first_ext.status_code == 409
        assert first_ext.json()["error"]["code"] == "risk_acceptance_required"

        inspect_res = await client.post(
            "/v2/market/inspect",
            json={"archive_base64": ext_b64},
            headers=h_a,
        )
        assert inspect_res.status_code == 200
        risk_token = inspect_res.json()["risk_token"]
        assert risk_token

        second_ext = await client.post(
            "/v2/market/install",
            json={
                "archive_base64": ext_b64,
                "risk_token": risk_token,
                "risk_accepted": True,
            },
            headers=h_a,
        )
        assert second_ext.status_code == 200, second_ext.text
        assert second_ext.json()["ok"] is True

        # 6. 主人甲按 data_action="export" 卸载皮肤 → 资料库多一份导出 zip；主人乙的已装皮肤完好无损！
        vault: VaultApi = world.port(VaultApi)
        before_files = len(await vault.list(scope_a))
        uninst = await client.delete(
            "/v2/plugins/official.skin.zen?data_action=export", headers=h_a,
        )
        assert uninst.status_code == 200
        assert len(await vault.list(scope_a)) == before_files + 1

        a_plugins = {p["plugin_id"] for p in (await client.get("/v2/plugins", headers=h_a)).json()["items"]}
        b_plugins = {p["plugin_id"] for p in (await client.get("/v2/plugins", headers=h_b)).json()["items"]}
        assert "official.skin.zen" not in a_plugins
        assert "official.skin.zen" in b_plugins

        # 7. 进程外浏览器 SSRF 拦截与内核主进程零 playwright 守卫
        browser: BrowserSandboxPort = world.port(BrowserSandboxPort)
        with pytest.raises(PlatformError):
            await browser.read_rendered(scope_a, "http://127.0.0.1/admin", purpose="verify")
        assert "playwright" not in sys.modules
