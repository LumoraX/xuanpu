"""市场测试共用的 Postgres 夹具（无数据库时自动跳过）。"""

from __future__ import annotations

from tests.support.postgres import postgres_dsn as postgres_dsn
