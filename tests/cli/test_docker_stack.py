"""一体化 Docker Compose 与静态插件市场镜像打包测试。"""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path
from typing import Any

import pytest
import yaml

from server.kernel.config import ServerConfig
from server.kernel.federation.wire import generate_private_key, public_key_of
from server.kernel.plugins.market_v3.crypto import (
    signature_from_dict,
    verify_archive_strict,
    verify_index_document,
)

ROOT = Path(__file__).resolve().parents[2]


def _load_module(name: str, path: Path) -> Any:
    """按路径加载脚本模块，不把 ``docker/`` 加入 ``sys.path``。"""
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_prepare_market_context_signs_and_verifies_without_leaking_key(tmp_path: Path) -> None:
    """市场构建上下文只包含已验签站点与 Nginx 配置，归档路径与 download_url 一致且不泄露私钥。"""
    mod = _load_module("build_market_image", ROOT / "docker/market/build_market_image.py")
    private_raw = generate_private_key()
    pub_key = public_key_of(private_raw)
    context_dir = tmp_path / "ctx"
    context_dir.mkdir()

    index_doc = mod.prepare_market_context(
        context_dir,
        private_raw=private_raw,
        public_key=pub_key,
        base_url="https://market.example.com/v1/archives",
        plugin_sources=[ROOT / "examples/stage-skin-demo", ROOT / "examples/shared-reader"],
    )

    assert (context_dir / "Dockerfile").is_file()
    assert (context_dir / "nginx.conf").is_file()
    index_path = context_dir / "site/v1/index.json"
    assert index_path.is_file()
    assert not list(context_dir.rglob("*.key"))

    raw_index = json.loads(index_path.read_text(encoding="utf-8"))
    verified = verify_index_document(raw_index, official_keys=(pub_key,))
    assert len(verified.entries) == 2
    for entry in index_doc["plugins"]:
        pid, ver = entry["plugin_id"], entry["version"]
        assert entry["download_url"] == f"https://market.example.com/v1/archives/{pid}/{ver}.zip"
        archive_path = context_dir / f"site/v1/archives/{pid}/{ver}.zip"
        sig_path = context_dir / f"site/v1/archives/{pid}/{ver}.sig.json"
        assert archive_path.is_file() and sig_path.is_file()
        verify_archive_strict(
            archive_path.read_bytes(),
            signature=signature_from_dict(entry["signature"]),
            official_keys=(pub_key,),
        )


def test_prepare_market_context_rejects_http_base_url(tmp_path: Path) -> None:
    """市场归档基址必须是 HTTPS，拒绝明文 HTTP。"""
    mod = _load_module("build_market_image", ROOT / "docker/market/build_market_image.py")
    private_raw = generate_private_key()
    pub_key = public_key_of(private_raw)
    with pytest.raises(ValueError, match="https://"):
        mod.prepare_market_context(
            tmp_path,
            private_raw=private_raw,
            public_key=pub_key,
            base_url="http://market.example.com/v1/archives",
            plugin_sources=[ROOT / "examples/stage-skin-demo"],
        )


def test_initialize_stack_generates_valid_v3_and_org_configs(tmp_path: Path) -> None:
    """初始化脚本产出的个人与组织 config.json 均通过 ServerConfig 校验且数据库彼此隔离。"""
    mod = _load_module("init_stack", ROOT / "docker/stack/init_stack.py")
    pub_key = public_key_of(generate_private_key())
    outputs = mod.initialize_stack(
        tmp_path / "stack",
        xuanpu_domain="app.example.com",
        market_domain="market.example.com",
        market_public_keys=(pub_key,),
        org_domain="org.example.com",
    )

    personal = ServerConfig.model_validate(
        json.loads(outputs["config"].read_text(encoding="utf-8"))
    )
    org = ServerConfig.model_validate(
        json.loads(outputs["org_config"].read_text(encoding="utf-8"))
    )
    assert personal.v1.enabled and personal.v2.enabled and personal.v3.enabled
    assert personal.v3.market.index_url == "https://market.example.com/v1/index.json"
    assert personal.v3.market.official_public_keys == (pub_key,)
    assert "xuanpu-database" in (personal.v1.core.postgres_dsn or "")
    assert "xuanpu-org-database" in (org.v1.core.postgres_dsn or "")
    assert personal.master_keys["k1"] != org.master_keys["k1"]


def test_root_docker_compose_defines_all_services_and_hardening() -> None:
    """根目录 docker-compose.yaml 包含全套服务且不硬编码真实域名与密钥。"""
    compose_text = (ROOT / "docker-compose.yaml").read_text(encoding="utf-8")
    doc = yaml.safe_load(compose_text)
    services = doc["services"]
    expected = {
        "postgres",
        "db-init",
        "migrate",
        "platform",
        "market",
        "caddy",
        "org-postgres",
        "org-db-init",
        "org-migrate",
        "org-platform",
        "trial-tickets",
    }
    assert expected.issubset(services.keys())
    assert services["market"]["read_only"] is True
    assert services["market"]["user"] == "101:101"
    assert services["platform"]["read_only"] is True
    assert services["platform"]["user"] == "10001:10001"
    assert "federation" in services["org-platform"]["profiles"]
    assert "https://" not in compose_text
    assert "${MARKET_DOMAIN:?" in compose_text
    assert "${XUANPU_DOMAIN:?" in compose_text
