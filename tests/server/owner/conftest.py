"""主人线测试的共用夹具：可调时钟、内存目录与存储、控制面、身份存储、假邮件、账号服务工厂。"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Literal, Protocol

import pytest
from argon2 import PasswordHasher

from server.kernel.owner import events  # noqa: F401 —— 导入即登记事件类型
from server.kernel.owner.accounts import AccountsSettings, OwnerAccounts
from server.kernel.owner.directory_memory import MemoryOwnerDirectory
from server.kernel.owner.identity import InMemoryIdentityStore
from server.kernel.owner.identity.passwords import PasswordHashing
from server.kernel.owner.ratelimit import (
    FORGOT_PER_EMAIL_PER_HOUR,
    FORGOT_PER_IP_PER_HOUR,
    SIGNUPS_PER_IP_PER_HOUR,
    SlidingWindowLimit,
)
from server.kernel.owner.scope_issuer import DirectoryScopeIssuer
from server.kernel.storage.controlplane import InMemoryControlPlane
from server.kernel.storage.memory import MemoryStorage
from tests.fakes.notify import FakeTransactionalMail

if TYPE_CHECKING:
    from server.kernel.owner.directory import OwnerDirectory

PUBLIC_URL = "https://xp.example.com"
"""测试里的对外地址。"""

Signup = Literal["open", "invite", "closed"]


class AdjustableClock:
    """可调时钟：调用即当前时间（UTC），``advance`` 往前拨。"""

    def __init__(self, now: datetime) -> None:
        """起始时间必须带时区。"""
        self.now = now

    def __call__(self) -> datetime:
        """当前时间。"""
        return self.now

    def advance(self, delta: timedelta) -> None:
        """把时间往前拨 ``delta``。"""
        if delta < timedelta(0):
            raise ValueError("时间不能倒退")
        self.now += delta


class AccountsFactory(Protocol):
    """造账号服务的工厂夹具。"""

    def __call__(self, signup: Signup = "open", *,
                 hashing: PasswordHashing | None = None) -> OwnerAccounts:
        """按注册策略（与可选的口令摘要器）造一个账号服务。"""
        ...


def cheap_hashing() -> PasswordHashing:
    """低成本的 argon2id 参数，让用例跑得快。"""
    return PasswordHashing(PasswordHasher(time_cost=1, memory_cost=8, parallelism=1))


def link_token(mail: FakeTransactionalMail) -> str:
    """从最后一封信的正文里取 ``#token=`` 后面的令牌。"""
    body = mail.sent[-1].body
    marker = "#token="
    start = body.index(marker) + len(marker)
    end = start
    while end < len(body) and not body[end].isspace():
        end += 1
    return body[start:end]


@pytest.fixture
def clock() -> AdjustableClock:
    """2026-11-30 正午（UTC）起的可调时钟。"""
    return AdjustableClock(datetime(2026, 11, 30, 12, 0, tzinfo=UTC))


@pytest.fixture
def directory() -> MemoryOwnerDirectory:
    """内存主人目录。"""
    return MemoryOwnerDirectory()


@pytest.fixture
def storage(clock: AdjustableClock) -> MemoryStorage:
    """内存存储，用同一个时钟。"""
    return MemoryStorage(clock=clock)


@pytest.fixture
def control() -> InMemoryControlPlane:
    """内存控制面。"""
    return InMemoryControlPlane()


@pytest.fixture
def identity(control: InMemoryControlPlane) -> InMemoryIdentityStore:
    """内存身份存储，登记到同一个控制面。"""
    return InMemoryIdentityStore(control)


@pytest.fixture
def mail() -> FakeTransactionalMail:
    """只记下来的事务邮件。"""
    return FakeTransactionalMail()


@pytest.fixture
def accounts(clock: AdjustableClock, directory: MemoryOwnerDirectory, storage: MemoryStorage,
             control: InMemoryControlPlane, identity: InMemoryIdentityStore,
             mail: FakeTransactionalMail) -> AccountsFactory:
    """账号服务工厂：``accounts(signup="open")``。"""
    hashing_default = cheap_hashing()

    def make(signup: Signup = "open", *, hashing: PasswordHashing | None = None) -> OwnerAccounts:
        """按策略造一个账号服务，共用本用例的目录、存储与信箱。"""
        d: OwnerDirectory = directory
        return OwnerAccounts(
            directory=d, storage=storage, control=control, identity=identity, mail=mail,
            issuer=DirectoryScopeIssuer(d), hashing=hashing or hashing_default,
            settings=AccountsSettings(public_url=PUBLIC_URL, signup=signup,
                                      session_ttl=timedelta(days=30)),
            clock=clock,
            signup_limit=SlidingWindowLimit(SIGNUPS_PER_IP_PER_HOUR, timedelta(hours=1), clock),
            forgot_ip_limit=SlidingWindowLimit(FORGOT_PER_IP_PER_HOUR, timedelta(hours=1), clock),
            forgot_email_limit=SlidingWindowLimit(
                FORGOT_PER_EMAIL_PER_HOUR, timedelta(hours=1), clock),
        )

    return make
