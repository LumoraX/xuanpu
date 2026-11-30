"""契约测试共用的夹具：复用服务端测试的 Postgres 夹具（没有数据库时跳过）。"""

from __future__ import annotations

import importlib.util
from pathlib import Path

_SERVER_CONFTEST = Path(__file__).resolve().parents[1] / "server" / "conftest.py"
_spec = importlib.util.spec_from_file_location("_server_conftest_for_contracts", _SERVER_CONFTEST)
assert _spec is not None
assert _spec.loader is not None
_module = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_module)

postgres_dsn = _module.postgres_dsn
