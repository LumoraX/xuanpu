"""``OwnerExportable``：导出不含口令摘要与令牌，``erase`` 清掉登录方式与会话。"""

from __future__ import annotations

import json
from datetime import timedelta
from typing import TYPE_CHECKING, Any

from server.kernel.owner.domain import AuthSession, LoginMethod
from server.kernel.owner.exportable import OwnerExportable
from server.kernel.owner.profiles import ProfileStore
from server.kernel.scope import OwnerId
from tests.fakes.scope import scope_for

if TYPE_CHECKING:
    from collections.abc import Iterable

    from server.kernel.owner.directory_memory import MemoryOwnerDirectory
    from server.kernel.storage.memory import MemoryStorage
    from tests.server.owner.conftest import AccountsFactory, AdjustableClock


class _Sink:
    """记下写入内容的导出端。"""

    def __init__(self) -> None:
        """空的。"""
        self.jsonl: dict[str, list[dict[str, Any]]] = {}

    def write_jsonl(self, name: str, rows: Iterable[dict[str, Any]]) -> None:
        """记一个 JSONL。"""
        assert name not in self.jsonl
        self.jsonl[name] = list(rows)

    def write_file(self, path: str, data: bytes) -> None:
        """本线不写文件。"""
        raise AssertionError("owner 不写文件")


async def test_export_has_no_secrets_and_erase_clears_rows(
        accounts: AccountsFactory, clock: AdjustableClock, directory: MemoryOwnerDirectory,
        storage: MemoryStorage) -> None:
    """导出两个 JSONL 且无摘要与令牌；erase 后登录方式与会话为空。"""
    login = LoginMethod(owner_id=OwnerId("own_placeholder"), kind="password",
                        subject="me@example.com", verified_at=clock.now, created_at=clock.now,
                        password_hash="$argon2id$secret", email="me@example.com")
    oid = await accounts().register(login=login, display_name="小明", email="me@example.com",
                                    locale="zh-CN", timezone="Asia/Shanghai", method="password")
    await directory.create_session(AuthSession(
        token_hash="h_tok", owner_id=oid, client="web", created_at=clock.now,
        expires_at=clock.now + timedelta(days=30), last_seen_at=clock.now))
    scope = scope_for(oid)
    exp = OwnerExportable(directory, ProfileStore(storage))
    assert exp.name == "owner"
    sink = _Sink()
    await exp.export(scope, sink)
    assert set(sink.jsonl) == {"owner/profile", "owner/login_methods"}
    assert len(sink.jsonl["owner/profile"]) == 1
    blob = json.dumps(sink.jsonl, default=str)
    assert "$argon2id$" not in blob and "h_tok" not in blob
    assert sink.jsonl["owner/profile"][0]["display_name"] == "小明"
    assert sink.jsonl["owner/login_methods"][0]["kind"] == "password"
    await exp.erase(scope)
    assert await directory.logins(oid) == []
    assert await directory.sessions(oid, clock.now) == []
