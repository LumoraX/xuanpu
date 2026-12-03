"""启动时核对数据库角色：行级安全要真正起作用，``owners()`` 要真能看到全部主人。

两条要求，不满足就抛 ``RoleSetupError``，绝不悄悄放行：

- 运行时角色（连接池登录用的、``current_user``）不能是超级用户，也不能有 ``BYPASSRLS``：
  这两种角色总是绕过行级安全，即使表上 ``FORCE``，主人隔离就只剩语句里的 ``owner_id`` 条件。
- 安全定义函数 ``owner_ids()`` 的属主（通常是跑迁移的角色）必须是超级用户或有 ``BYPASSRLS``：
  函数以属主身份执行，属主受行级安全约束时它一行都看不到，``owners()`` 会悄悄返回空，内核启动时
  就不会重建任何定时器、不做任何对账。托管 Postgres（RDS、Cloud SQL 等）的主用户通常两者都不是。
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from server.kernel.errors import SchemaError

if TYPE_CHECKING:
    from taifeng_stores import SqlNamespace

ROLE_QUERY = (
    "SELECT o.rolname AS owner_name, (o.rolsuper OR o.rolbypassrls) AS owner_bypasses, "
    "r.rolname AS runtime_name, r.rolsuper AS runtime_super, "
    "r.rolbypassrls AS runtime_bypassrls "
    "FROM pg_catalog.pg_proc p "
    "JOIN pg_catalog.pg_namespace n ON n.oid = p.pronamespace "
    "JOIN pg_catalog.pg_roles o ON o.oid = p.proowner "
    "JOIN pg_catalog.pg_roles r ON r.rolname = current_user "
    "WHERE n.nspname = $1 AND p.proname = $2 AND p.pronargs = 0"
)
"""一次查出 ``owner_ids()`` 的属主与当前运行时角色的两项属性。"""


class RoleSetupError(SchemaError):
    """数据库角色的设置不满足行级安全的要求（见本模块说明）。"""


def check_role_row(row: Any, function: str) -> None:
    """按 ``ROLE_QUERY`` 的一行判定角色设置；不满足就抛 ``RoleSetupError``，说清是谁、缺什么。"""
    if row is None:
        raise RoleSetupError(
            f"找不到函数 {function}()：核心迁移（集合 core）还没执行，或命名空间不对")
    if not row["owner_bypasses"]:
        raise RoleSetupError(
            f"函数 {function}() 的属主 {row['owner_name']!r} 既不是超级用户也没有 BYPASSRLS："
            "它受行级安全约束，owners() 会一直返回空。请用能绕过行级安全的角色执行迁移，"
            f"或 ALTER FUNCTION {function}() OWNER TO 这样的角色")
    granted = [name for name, flag in (("SUPERUSER", row["runtime_super"]),
                                       ("BYPASSRLS", row["runtime_bypassrls"])) if flag]
    if granted:
        raise RoleSetupError(
            f"运行时角色 {row['runtime_name']!r} 有 {'、'.join(granted)}，会绕过行级安全，"
            "主人隔离不由数据库强制。请让连接池用 NOSUPERUSER NOBYPASSRLS 的角色登录")


async def check_roles(conn: Any, namespace: SqlNamespace) -> None:
    """在一条连接上核对角色设置（运行时角色就是这条连接的 ``current_user``）。"""
    name = namespace.object_name("owner_ids")
    row = await conn.fetchrow(ROLE_QUERY, namespace.schema, name)
    check_role_row(row, f'"{namespace.schema}"."{name}"')
