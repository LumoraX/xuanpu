"""互联的事件类型（W4-0 契约稿第 9.2 节）：导入本模块即登记，O1 发出。

载荷只放引用与 ≤ 200 字的脱敏摘要，不放信封载荷原文（ADR 0035 第 5 条）；每个模型都
``extra="forbid"``。信封详细载荷存在收件主人的文档集合 ``federation.inbox_message``。
"""

from __future__ import annotations

from datetime import datetime  # noqa: TC003 —— pydantic 运行时要解析注解

from pydantic import BaseModel, ConfigDict, Field

from server.kernel.events.registry import event_type
from server.kernel.federation.ports import FederationTopic  # noqa: TC001 —— 同上


@event_type("federation.IdentityCreated")
class IdentityCreated(BaseModel):
    """本玄圃生成了互联身份（一把 Ed25519 钥匙）；只记公钥。"""

    model_config = ConfigDict(extra="forbid")

    owner_id: str
    public_key: str


@event_type("federation.InviteIssued")
class InviteIssued(BaseModel):
    """组织签发了一份成员邀请（此时还没有绑定，也不知道谁会接）。"""

    model_config = ConfigDict(extra="forbid")

    invite_id: str
    org_owner_id: str
    expires_at: datetime


@event_type("federation.MemberJoined")
class MemberJoined(BaseModel):
    """一条成员绑定建成（组织与成员两边各记一条）。"""

    model_config = ConfigDict(extra="forbid")

    binding_id: str
    org_owner_id: str
    member_owner_id: str


@event_type("federation.MemberLeft")
class MemberLeft(BaseModel):
    """一条成员绑定退出（两边各记一条）。"""

    model_config = ConfigDict(extra="forbid")

    binding_id: str
    org_owner_id: str
    member_owner_id: str


@event_type("federation.EnvelopeSent")
class EnvelopeSent(BaseModel):
    """发件箱发出一封信。"""

    model_config = ConfigDict(extra="forbid")

    envelope_id: str
    binding_id: str
    topic: FederationTopic
    summary: str = Field(max_length=200)


@event_type("federation.EnvelopeReceived")
class EnvelopeReceived(BaseModel):
    """收件箱验签通过、收下一封信；O2、O3 按 ``topic`` 订阅处理。"""

    model_config = ConfigDict(extra="forbid")

    envelope_id: str
    binding_id: str
    topic: FederationTopic
    sender_owner_id: str
    summary: str = Field(max_length=200)


__all__ = [
    "EnvelopeReceived", "EnvelopeSent", "IdentityCreated", "InviteIssued", "MemberJoined",
    "MemberLeft",
]
