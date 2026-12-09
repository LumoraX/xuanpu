"""初始化一体化 Docker Compose 部署目录（密钥、数据目录与校验通过的第三版 ``config.json``）。

生成的目录结构默认落在 ``.stack-data/``（已被 ``.gitignore`` 忽略）：
- ``secrets/``：Postgres 超级用户口令、``xuanpu_app`` 运行时口令（及可选组织库口令）；
- ``config/config.json``（与可选 ``org-config.json``）：开启 ``v1 + v2 + v3`` 全段并接入市场；
- ``volumes/``：``data``、``postgres``（及可选 ``org-data``、``org-postgres``）。
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import json
import os
import secrets
import sys
import urllib.parse
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from collections.abc import Sequence

REPO_ROOT = Path(__file__).resolve().parents[2]


def _ensure_repo_on_path() -> None:
    """保证脚本直接运行时可以导入仓库内的 ``server`` 模块。"""
    root = str(REPO_ROOT)
    if root not in sys.path:
        sys.path.insert(0, root)


def _write_secret(path: Path, value: str, *, mode: int = 0o600, force: bool = False) -> str:
    """若密钥文件不存在（或 ``force=True``）则写入，已存在时直接复用。"""
    if path.is_file() and not force:
        return path.read_text(encoding="utf-8").strip()
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, mode)
    try:
        os.write(fd, f"{value}\n".encode())
    finally:
        os.close(fd)
    os.chmod(path, mode)
    return value


def _read_public_key(raw: str | None) -> tuple[str, ...]:
    """把公钥文本或 ``.pub`` 文件路径规范化为 ``official_public_keys`` 列表。"""
    if not raw:
        return ()
    stripped = raw.strip()
    if stripped.startswith("ed25519:"):
        return (stripped,)
    path = Path(stripped)
    if path.is_file():
        text = path.read_text(encoding="utf-8").strip()
        if text:
            return (text,)
    raise ValueError(f"市场公钥既不是 ed25519:... 也不是可读文件：{raw!r}")


def _normalize_url(domain_or_url: str, *, default_scheme: str = "https") -> str:
    """把域名或完整 URL 规范化为无尾部斜杠的源地址。"""
    value = domain_or_url.strip().rstrip("/")
    if value.startswith(("http://", "https://")):
        return value
    return f"{default_scheme}://{value}"


def build_v3_config(
    *,
    public_url: str,
    db_host: str,
    super_password: str,
    app_password: str,
    master_key: str,
    root_key_hash: str,
    market_index_url: str,
    market_public_keys: Sequence[str],
    enable_v3: bool = True,
) -> dict[str, Any]:
    """构造并通过 ``ServerConfig`` 校验的一体化配置字典（含 v1 + v2 + v3 全段）。"""
    _ensure_repo_on_path()
    from server.kernel.config import ServerConfig
    from server.kernel.config_sections.v2 import V2_SEGMENTS
    from server.kernel.config_sections.v3 import V3_SEGMENTS

    super_q = urllib.parse.quote(super_password, safe="")
    app_q = urllib.parse.quote(app_password, safe="")
    database = f"{db_host}:5432/xuanpu"
    super_dsn = f"postgresql://xuanpu:{super_q}@{database}"
    app_dsn = f"postgresql://xuanpu_app:{app_q}@{database}"

    v2_block: dict[str, Any] = {"enabled": True}
    for segment in V2_SEGMENTS:
        v2_block[segment] = {"enabled": True}

    v3_block: dict[str, Any] = {"enabled": enable_v3}
    for segment in V3_SEGMENTS:
        v3_block[segment] = {"enabled": True}
    v3_block["market"] = {
        "enabled": True,
        "index_url": market_index_url,
        "official_public_keys": list(market_public_keys),
    }
    config: dict[str, Any] = {
        "data_dir": "/var/lib/xuanpu",
        "root_key_hash": root_key_hash,
        "master_keys": {"k1": master_key},
        "primary_master_key": "k1",
        "public_url": public_url,
        "listen": {"host": "0.0.0.0", "port": 8420},  # noqa: S104 —— 容器内需监听全部网卡供反代访问
        "control_plane": {"backend": "postgres", "postgres": {"dsn": super_dsn}},
        "v1": {
            "enabled": True,
            "core": {
                "backend": "postgres",
                "postgres_dsn": app_dsn,
                "postgres_migrate_dsn": super_dsn,
            },
        },
        "v2": v2_block,
        "v3": v3_block,
    }
    ServerConfig.model_validate(config)
    return config


def _hash_root_key(raw_root_key: str) -> str:
    """用 SHA-256（64 位小写十六进制）哈希根密钥，匹配 ``ServerConfig.root_key_hash`` 约束。"""
    return hashlib.sha256(raw_root_key.encode("utf-8")).hexdigest()


def initialize_stack(
    stack_dir: Path,
    *,
    xuanpu_domain: str,
    market_domain: str,
    market_public_keys: Sequence[str],
    org_domain: str | None = None,
    force: bool = False,
) -> dict[str, Path]:
    """初始化部署目录中的密钥、数据目录与已校验配置文件，返回生成的关键路径。"""
    secrets_dir = stack_dir / "secrets"
    config_dir = stack_dir / "config"
    volumes_dir = stack_dir / "volumes"
    for sub in ("data", "postgres"):
        (volumes_dir / sub).mkdir(parents=True, exist_ok=True)
    if org_domain:
        for sub in ("org-data", "org-postgres"):
            (volumes_dir / sub).mkdir(parents=True, exist_ok=True)

    super_pw = _write_secret(
        secrets_dir / "postgres_password", secrets.token_hex(24), force=force
    )
    app_pw = _write_secret(
        secrets_dir / "postgres_app_password", secrets.token_hex(24), force=force
    )
    master_key = _write_secret(
        secrets_dir / "master_key",
        base64.b64encode(secrets.token_bytes(32)).decode("ascii"),
        force=force,
    )
    root_key = _write_secret(
        secrets_dir / "root_key", f"xp_root_{secrets.token_urlsafe(24)}", force=force
    )
    market_index_url = f"{_normalize_url(market_domain)}/v1/index.json"

    cfg_path = config_dir / "config.json"
    if not cfg_path.is_file() or force:
        cfg = build_v3_config(
            public_url=_normalize_url(xuanpu_domain),
            db_host="xuanpu-database",
            super_password=super_pw,
            app_password=app_pw,
            master_key=master_key,
            root_key_hash=_hash_root_key(root_key),
            market_index_url=market_index_url,
            market_public_keys=market_public_keys,
        )
        config_dir.mkdir(parents=True, exist_ok=True)
        # 容器内用户为 10001，挂只读文件时留 0644（或宿主机 chown 10001 后设 0600）
        cfg_path.write_text(json.dumps(cfg, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    outputs: dict[str, Path] = {"config": cfg_path, "secrets": secrets_dir}
    if org_domain:
        org_super_pw = _write_secret(
            secrets_dir / "org_postgres_password", secrets.token_hex(24), force=force
        )
        org_app_pw = _write_secret(
            secrets_dir / "org_postgres_app_password", secrets.token_hex(24), force=force
        )
        org_master_key = _write_secret(
            secrets_dir / "org_master_key",
            base64.b64encode(secrets.token_bytes(32)).decode("ascii"),
            force=force,
        )
        org_root_key = _write_secret(
            secrets_dir / "org_root_key", f"xp_org_{secrets.token_urlsafe(24)}", force=force
        )
        org_cfg_path = config_dir / "org-config.json"
        if not org_cfg_path.is_file() or force:
            org_cfg = build_v3_config(
                public_url=_normalize_url(org_domain),
                db_host="xuanpu-org-database",
                super_password=org_super_pw,
                app_password=org_app_pw,
                master_key=org_master_key,
                root_key_hash=_hash_root_key(org_root_key),
                market_index_url=market_index_url,
                market_public_keys=market_public_keys,
            )
            org_cfg_path.write_text(
                json.dumps(org_cfg, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
            )
        outputs["org_config"] = org_cfg_path
    return outputs


def _parse_args(argv: Sequence[str] | None) -> argparse.Namespace:
    """解析命令行参数。"""
    parser = argparse.ArgumentParser(description="初始化玄圃一体化 Docker Compose 配置与密钥")
    parser.add_argument(
        "--stack-dir", default=".stack-data", help="部署运行目录（默认 .stack-data）"
    )
    parser.add_argument(
        "--xuanpu-domain", required=True, help="主服务域名或 URL（如 app.example.com）"
    )
    parser.add_argument("--market-domain", required=True, help="市场域名（如 market.example.com）")
    parser.add_argument("--market-public-key", help="市场官方公钥（ed25519:... 或 .pub 文件路径）")
    parser.add_argument("--org-domain", help="可选：组织玄圃域名（启用 federation profile 时用）")
    parser.add_argument("--force", action="store_true", help="覆盖已存在的配置与密钥")
    return parser.parse_args(argv)


def main(argv: Sequence[str] | None) -> int:
    """生成目录、密钥与 ``config.json`` 并打印检查提示。"""
    args = _parse_args(argv)
    pub_keys = _read_public_key(args.market_public_key)
    outputs = initialize_stack(
        Path(args.stack_dir).resolve(),
        xuanpu_domain=args.xuanpu_domain,
        market_domain=args.market_domain,
        market_public_keys=pub_keys,
        org_domain=args.org_domain,
        force=bool(args.force),
    )
    print(f"配置已生成：{outputs['config']}")
    if "org_config" in outputs:
        print(f"组织配置已生成：{outputs['org_config']}")
    print(f"密钥目录（妥善保管，不提交仓库）：{outputs['secrets']}")
    print(
        "提示：Linux 宿主机请确保数据目录属主为 10001:10001"
        "（chown -R 10001:10001 <stack-dir>/volumes/data）。"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main(None))
