"""主人线的事件类型：导入本模块即登记。

只放引用与摘要，不放口令、令牌，也不放邮箱以外的个人信息；每个模型都 ``extra="forbid"``。
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict

from server.kernel.events.registry import event_type
from server.kernel.owner.domain import LoginKind  # noqa: TC001 —— pydantic 运行时解析


@event_type("owner.Registered")
class Registered(BaseModel):
    """一位主人注册完成；``method`` 是首个登录方式的种类。"""

    model_config = ConfigDict(extra="forbid")

    method: LoginKind


@event_type("owner.ProfileChanged")
class ProfileChanged(BaseModel):
    """资料或偏好有改动；只记改了哪些字段名，不记取值。"""

    model_config = ConfigDict(extra="forbid")

    fields: list[str]


@event_type("owner.LoginMethodLinked")
class LoginMethodLinked(BaseModel):
    """挂上了一种登录方式。"""

    model_config = ConfigDict(extra="forbid")

    kind: LoginKind


@event_type("owner.LoginMethodRemoved")
class LoginMethodRemoved(BaseModel):
    """摘掉了一种登录方式。"""

    model_config = ConfigDict(extra="forbid")

    kind: LoginKind


@event_type("owner.ExportRequested")
class ExportRequested(BaseModel):
    """主人要了一次导出。"""

    model_config = ConfigDict(extra="forbid")

    export_id: str


@event_type("owner.ExportReady")
class ExportReady(BaseModel):
    """一次导出有了结果：包备好了，或失败了。"""

    model_config = ConfigDict(extra="forbid")

    export_id: str
    status: Literal["ready", "failed"]


@event_type("owner.ErasureStarted")
class ErasureStarted(BaseModel):
    """注销开始。"""

    model_config = ConfigDict(extra="forbid")
