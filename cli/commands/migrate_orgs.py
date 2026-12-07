"""``xuanpu migrate-orgs`` 子命令（O3）：将试点旧租户幂等迁成组织玄圃并输出对账报告。

经 ``cli/commands/`` 自动发现接入 ``xuanpu`` 命令行，不改 ``cli/main.py``。
环境变量只在入口处读取（经配置展开），业务代码零 ``os.getenv``。
"""

from __future__ import annotations

import asyncio
import json
import os
import sys
from pathlib import Path
from typing import TYPE_CHECKING, Any, cast

if TYPE_CHECKING:
    import argparse

EXIT_OK = 0
EXIT_FAILED = 1


def register(subparsers: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    """向 ``xuanpu`` 根解析器注册 ``migrate-orgs`` 子命令。"""
    parser = subparsers.add_parser(
        "migrate-orgs",
        help="将旧控制面非影子租户幂等迁成组织玄圃并输出对账报告",
    )
    parser.add_argument("--config", required=True, help="服务端配置文件路径")
    parser.add_argument("--tenant", help="只迁移指定的旧租户标识；省略则处理全部旧租户")
    parser.add_argument(
        "--admin-user",
        help="显式指定唯一组织管理员的旧员工标识（租户存在多位活跃管理员时必填）",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="试运行：只输出对账预览与管理员候选清单，不写入任何数据",
    )
    parser.add_argument(
        "--report",
        help="将 JSON 对账报告写入指定路径；省略则打印到标准输出",
    )
    parser.set_defaults(handler=cmd_migrate_orgs)


async def _run_migrate_orgs(args: argparse.Namespace) -> dict[str, Any]:
    """加载配置与组合根，执行 ``TenantToOrgMigrator.migrate`` 并返回报告字典。"""
    from server.bootstrap import open_platform
    from server.composition import compose_all
    from server.composition._clock import clock_of
    from server.composition._platform import platform_port_impls
    from server.contexts.governance.compartments_api import CompartmentsApi
    from server.contexts.organization.api import OrganizationApi
    from server.contexts.organization.legacy_migration.migrator import TenantToOrgMigrator
    from server.kernel.config import load_config
    from server.kernel.federation.ports import MembershipRegistry
    from server.kernel.owner.directory import OwnerDirectory
    from server.kernel.owner.identity.store import IdentityStore
    from server.kernel.scope import ScopeIssuer
    from server.kernel.storage.controlplane.store import ControlPlaneStore
    from server.kernel.storage.ports import Storage

    config = load_config(Path(args.config), variables=dict(os.environ))
    composer = compose_all(config)
    async with open_platform(config) as platform:
        for port_type, impl in platform_port_impls(platform).items():
            if port_type not in composer.ports():
                composer.provide_platform(port_type, impl)
        async with composer.run():
            ports = composer.ports()
            for required in (OrganizationApi, MembershipRegistry, CompartmentsApi):
                if required not in ports:
                    raise RuntimeError(
                        f"缺少第三版端口 {required.__name__}，请先在配置中开启 v3 与对应段"
                    )
            migrator = TenantToOrgMigrator(
                control=cast("ControlPlaneStore", composer.port(ControlPlaneStore)),
                identity=cast("IdentityStore", composer.port(IdentityStore)),
                directory=cast("OwnerDirectory", composer.port(OwnerDirectory)),
                storage=cast("Storage", composer.port(Storage)),
                issuer=cast("ScopeIssuer", composer.port(ScopeIssuer)),
                org_api=cast("OrganizationApi", composer.port(OrganizationApi)),
                federation=cast("MembershipRegistry", composer.port(MembershipRegistry)),
                compartments=cast("CompartmentsApi", composer.port(CompartmentsApi)),
                clock=clock_of(composer),
            )
            report = await migrator.migrate(
                tenant_id=args.tenant,
                admin_user_id=args.admin_user,
                dry_run=bool(args.dry_run),
            )
            return report.to_dict()


def cmd_migrate_orgs(args: argparse.Namespace) -> int:
    """执行 ``xuanpu migrate-orgs`` 并按对账结果返回退出码。"""
    from server.kernel.errors import PlatformError

    try:
        payload = asyncio.run(_run_migrate_orgs(args))
    except (PlatformError, RuntimeError, ValueError) as exc:
        print(f"错误：{exc}", file=sys.stderr)
        return EXIT_FAILED
    rendered = json.dumps(payload, ensure_ascii=False, indent=2)
    if args.report:
        out_path = Path(args.report)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(rendered + "\n", encoding="utf-8")
        print(f"已写入对账报告：{out_path}")
    else:
        print(rendered)
    return EXIT_OK if payload.get("ok") else EXIT_FAILED


__all__ = ["cmd_migrate_orgs", "register"]
