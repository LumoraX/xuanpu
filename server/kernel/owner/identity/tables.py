"""身份存储与凭据存储在 Postgres 里各自拥有的表（不带前缀的表名）。

``PostgresIdentityStore``、``PostgresCredentialStore`` 按这两张清单取表名；控制面的
``erase_tenant`` 也按它们把这些表排除在外：每个存储只删自己的数据。
"""

from __future__ import annotations

IDENTITY_TABLES: tuple[str, ...] = (
    "user",
    "external_identity",
    "identity_config",
    "login_session",
    "login_attempt",
    "desktop_handoff",
    "user_usage",
    "identity_reconcile",
)
"""身份存储的表。"""

IDENTITY_ERASE_ORDER: tuple[str, ...] = (
    "external_identity",
    "login_session",
    "desktop_handoff",
    "user_usage",
    "login_attempt",
    "identity_config",
    "identity_reconcile",
    "user",
)
"""删一个租户时身份表的顺序：引用 ``user`` 的先删，``user`` 最后。"""

CREDENTIAL_TABLES: tuple[str, ...] = ("account_token", "local_credential")
"""凭据存储的表（也是删除顺序）。"""

