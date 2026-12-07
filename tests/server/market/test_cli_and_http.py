"""CLI ``xuanpu plugin-sign`` 闭环与 HTTP ``/v2/market/*`` 接口测试（M1 验收第 2、5、7 条）。"""

from __future__ import annotations

import base64
import json
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

import httpx

from cli.main import main as cli_main
from server.api.app import create_app
from server.composition import compose_all
from server.kernel.clock import WallClock
from server.kernel.config import ServerConfig
from server.kernel.config_sections.v2 import V2_SEGMENTS
from server.kernel.config_sections.v3 import V3_SEGMENTS
from server.kernel.plugins.market_v3.service import MarketCatalogService
from server.kernel.plugins.ports import OwnerPluginHost
from server.kernel.storage.memory import MemoryStorage
from tests.contracts.market_suite import OFFICIAL_PUBLIC, plugin_archive, plugin_manifest, sign
from tests.fakes.plugins import FakeOwnerPluginHost
from tests.fakes.scope import scope_for

if TYPE_CHECKING:
    from pathlib import Path

A = scope_for("own_a")
KEY = base64.b64encode(b"k" * 32).decode()
NOW = datetime(2026, 12, 7, 10, 0, tzinfo=UTC)


def _server_config(
    *,
    v3_enabled: bool,
    market_enabled: bool = True,
    official_keys: tuple[str, ...] = (),
    mirror_dirs: tuple[Path, ...] = (),
) -> ServerConfig:
    """构造测试用 ``ServerConfig``（显式指定第一、二、三版与市场段开关）。"""
    v2_sections = {name: {"enabled": True} for name in V2_SEGMENTS}
    v3_sections: dict[str, Any] = {name: {"enabled": True} for name in V3_SEGMENTS}
    v3_sections["market"] = {
        "enabled": market_enabled,
        "index_url": "",
        "official_public_keys": list(official_keys),
        "mirror_dirs": [str(p) for p in mirror_dirs],
    }
    return ServerConfig.model_validate({
        "data_dir": "/var/lib/xuanpu",
        "root_key_hash": "a" * 64,
        "master_keys": {"k1": KEY},
        "primary_master_key": "k1",
        "v1": {"enabled": True, "test_auth": True},
        "v2": {"enabled": True, **v2_sections},
        "v3": {"enabled": v3_enabled, **v3_sections},
    })


# ---- 1. CLI keygen → sign(含 uses 与 index.json) → verify → 市场拓扑安装闭环 ----


async def test_cli_keygen_sign_verify_and_topological_install_e2e(tmp_path: Path) -> None:
    """CLI 生成根密钥 → 签技能库与依赖匠人并写 ``index.json`` → 验签 → 市场检索并拓扑安装。"""
    priv_path = tmp_path / "root.key"
    pub_path = tmp_path / "root.pub"
    assert cli_main([
        "plugin-sign", "keygen",
        "--private-out", str(priv_path),
        "--public-out", str(pub_path),
    ]) == 0
    pub_key = pub_path.read_text(encoding="utf-8").strip()
    assert pub_key.startswith("ed25519:")

    # 造两个插件目录：skill 库 + 依赖它的 artisan
    skill_dir = tmp_path / "src_skill"
    skill_dir.mkdir()
    (skill_dir / "plugin.yaml").write_text(
        plugin_manifest("example.skill.common", "1.0.0", kind="skill", name="通用技能"),
        encoding="utf-8",
    )
    (skill_dir / "SKILL.md").write_text("# Common Skill\n", encoding="utf-8")

    artisan_dir = tmp_path / "src_artisan"
    artisan_dir.mkdir()
    (artisan_dir / "plugin.yaml").write_text(
        plugin_manifest("example.artisan.brief", "1.2.0", kind="artisan", name="简报匠人"),
        encoding="utf-8",
    )
    (artisan_dir / "worker.py").write_text("print('brief')\n", encoding="utf-8")

    mirror_dir = tmp_path / "mirror"
    index_path = mirror_dir / "index.json"

    assert cli_main([
        "plugin-sign", "sign", str(skill_dir),
        "--key", str(priv_path),
        "--output-dir", str(mirror_dir),
        "--eval-score", "0.88",
        "--index", str(index_path),
        "--display-name", "zh-CN=通用技能",
        "--summary", "zh-CN=基础技能库",
    ]) == 0

    assert cli_main([
        "plugin-sign", "sign", str(artisan_dir),
        "--key", str(priv_path),
        "--output-dir", str(mirror_dir),
        "--eval-score", "0.94",
        "--index", str(index_path),
        "--display-name", "zh-CN=简报匠人",
        "--summary", "zh-CN=生成每日简报",
        "--uses", "example.skill.common",
    ]) == 0

    artisan_zip = mirror_dir / "example.artisan.brief-1.2.0.zip"
    assert cli_main([
        "plugin-sign", "verify", str(artisan_zip),
        "--public-key", str(pub_path),
        "--index", str(index_path),
    ]) == 0

    # 篡改 1 字节后 verify 必返回 1
    tampered_zip = tmp_path / "tampered.zip"
    orig_bytes = artisan_zip.read_bytes()
    tampered_zip.write_bytes(orig_bytes[:-1] + bytes([orig_bytes[-1] ^ 1]))
    assert cli_main([
        "plugin-sign", "verify", str(tampered_zip),
        "--signature", str(artisan_zip.with_suffix(".sig.json")),
        "--public-key", str(pub_path),
    ]) == 1

    # MarketCatalogService 接入该镜像目录，能看到 eval_score 并按拓扑序安装
    storage = MemoryStorage()
    host = FakeOwnerPluginHost(lambda: NOW, official_keys=[pub_key])
    cfg = _server_config(
        v3_enabled=True, official_keys=(pub_key,), mirror_dirs=(mirror_dir,)
    ).v3.market
    svc = MarketCatalogService(cfg, storage=lambda: storage, clock=lambda: NOW, host=lambda: host)
    found = await svc.search(A, kind="artisan", query="简报")
    assert len(found) == 1
    assert found[0].plugin_id == "example.artisan.brief"
    assert found[0].eval_score == 0.94

    installed = await svc.install_official(A, "example.artisan.brief")
    assert [p.plugin_id for p in installed] == ["example.skill.common", "example.artisan.brief"]


def test_cli_sign_refuses_unsafe_package(tmp_path: Path) -> None:
    """含进程内隔离声明的插件目录在 ``xuanpu plugin-sign sign`` 阶段即被硬拒。"""
    priv_path = tmp_path / "k.key"
    assert cli_main(["plugin-sign", "keygen", "--private-out", str(priv_path)]) == 0
    bad_dir = tmp_path / "bad_pkg"
    bad_dir.mkdir()
    (bad_dir / "plugin.yaml").write_text(
        plugin_manifest().replace("isolation: process", "isolation: in_process_verified"),
        encoding="utf-8",
    )
    assert cli_main([
        "plugin-sign", "sign", str(bad_dir),
        "--key", str(priv_path),
        "--output-dir", str(tmp_path / "out"),
    ]) == 1


# ---- 2. HTTP /v2/market/* 路由与开关关闭零影响 ----


async def test_http_market_routes_off_return_404(world: Any) -> None:
    """``v3.enabled=False`` 或 ``v3.market.enabled=False`` 时三条市场接口一律 404。"""
    for v3_on, mkt_on in [(False, True), (True, False)]:
        cfg = _server_config(v3_enabled=v3_on, market_enabled=mkt_on)
        composer = compose_all(
            cfg,
            modules=["server.composition.market", "tests.fakes.composition_filler"],
        )
        app = create_app(world.platform, composer=composer)
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as client:
            headers = {"X-Test-Owner": "own_a"}
            assert (await client.get("/v2/market/items", headers=headers)).status_code == 404
            assert (await client.post("/v2/market/inspect", headers=headers, json={})).status_code == 404
            assert (await client.post("/v2/market/install", headers=headers, json={})).status_code == 404


async def test_http_market_end_to_end(world: Any, tmp_path: Path) -> None:
    """``/v2/market/items``、``/inspect``、``/install`` 覆盖官方安装、非官方确认、篡改拒装与不安全拒装。"""
    # 准备一个官方镜像包
    official_zip, official_raw = plugin_archive("example.search.web", "1.0.0", name="官方搜索")
    official_sig = sign(official_zip, official_raw, eval_score=0.91)
    mirror_dir = tmp_path / "mirror"
    mirror_dir.mkdir()
    (mirror_dir / "search.zip").write_bytes(official_zip)
    (mirror_dir / "search.sig.json").write_text(
        json.dumps(
            {
                "key_id": official_sig.key_id,
                "public_key": official_sig.public_key,
                "archive_sha256": official_sig.archive_sha256,
                "manifest_sha256": official_sig.manifest_sha256,
                "signed_at": official_sig.signed_at,
                "issuer": official_sig.issuer,
                "eval_score": official_sig.eval_score,
                "signature": official_sig.signature,
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    cfg = _server_config(
        v3_enabled=True,
        official_keys=(OFFICIAL_PUBLIC,),
        mirror_dirs=(mirror_dir,),
    )
    fake_host = FakeOwnerPluginHost(lambda: NOW, official_keys=[OFFICIAL_PUBLIC])
    composer = compose_all(
        cfg,
        modules=["server.composition.market", "tests.fakes.composition_filler"],
        overrides={OwnerPluginHost: fake_host, WallClock: lambda: NOW},
    )
    app = create_app(world.platform, composer=composer)
    headers = {"X-Test-Owner": "own_a"}

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        # 1) 搜索官方市场
        resp = await client.get("/v2/market/items", params={"q": "官方"}, headers=headers)
        assert resp.status_code == 200
        items = resp.json()["items"]
        assert [i["plugin_id"] for i in items] == ["example.search.web"]
        assert items[0]["eval_score"] == 0.91

        # 2) 官方安装
        inst = await client.post(
            "/v2/market/install",
            headers=headers,
            json={"plugin_id": "example.search.web"},
        )
        assert inst.status_code == 200
        body = inst.json()
        assert body["ok"] is True
        assert body["data"]["plugin"]["source"] == "official_market"

        # 3) 外部未签名包：直装抛 409 risk_acceptance_required
        ext_zip, _ = plugin_archive("third.custom.tool", "1.0.0", name="外部工具")
        ext_b64 = base64.b64encode(ext_zip).decode("ascii")
        no_tok = await client.post(
            "/v2/market/install",
            headers=headers,
            json={"archive_base64": ext_b64, "risk_accepted": False},
        )
        assert no_tok.status_code == 409
        assert no_tok.json()["error"]["code"] == "risk_acceptance_required"

        # 4) inspect 外部包（multipart 上传）拿到 risk_token 与 market_risk 卡
        insp = await client.post(
            "/v2/market/inspect",
            headers=headers,
            files={"archive": ("ext.zip", ext_zip, "application/zip")},
        )
        assert insp.status_code == 200
        insp_data = insp.json()
        token = insp_data["risk_token"]
        assert token
        assert insp_data["card"]["kind"] == "market_risk"

        # 5) 另一位主人用该 risk_token → 403
        other_resp = await client.post(
            "/v2/market/install",
            headers={"X-Test-Owner": "own_b"},
            json={"risk_token": token, "risk_accepted": True},
        )
        assert other_resp.status_code == 403

        # 6) 本人持 risk_token + risk_accepted=True → 200 external_confirmed
        ok_ext = await client.post(
            "/v2/market/install",
            headers=headers,
            json={"risk_token": token, "risk_accepted": True},
        )
        assert ok_ext.status_code == 200
        assert ok_ext.json()["data"]["plugin"]["source"] == "external_confirmed"

        # 7) 篡改官方签名 1 字节带 risk_accepted=True → 400 signature_tampered
        tampered = official_zip[:-1] + bytes([official_zip[-1] ^ 1])
        tamp_resp = await client.post(
            "/v2/market/install",
            headers=headers,
            json={
                "archive_base64": base64.b64encode(tampered).decode("ascii"),
                "signature": {
                    "key_id": official_sig.key_id,
                    "public_key": official_sig.public_key,
                    "archive_sha256": official_sig.archive_sha256,
                    "manifest_sha256": official_sig.manifest_sha256,
                    "signed_at": official_sig.signed_at,
                    "issuer": official_sig.issuer,
                    "eval_score": official_sig.eval_score,
                    "signature": official_sig.signature,
                },
                "risk_accepted": True,
            },
        )
        assert tamp_resp.status_code == 400
        assert tamp_resp.json()["error"]["code"] == "signature_tampered"
