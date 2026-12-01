"""记忆领域的异常：都带稳定错误码，接入层据此转成 HTTP 响应。

出处与偏好的两个异常（``ProvenanceViolation``、``PreferenceIsGrant``）是公开协议的一部分，
放在 ``server.contexts.memory.api``。
"""

from __future__ import annotations

from server.kernel.errors import ConflictError, InvalidRequestError


class UnknownPredicate(InvalidRequestError):  # noqa: N818 —— 名字由计划定
    """谓词既不在谓词表里，也不是 ``rel.``、``pref.``、``note.`` 加合法后缀。HTTP 400。"""

    code = "unknown_predicate"


class AmbiguousSubject(InvalidRequestError):  # noqa: N818 —— 名字由计划定
    """按名字找主语时同名实体不止一个，请给实体 id。HTTP 400。"""

    code = "ambiguous_subject"


class MemoryLimitReached(ConflictError):  # noqa: N818 —— 名字由计划定
    """本主人的实体数或断言数到了上限；明确报错，不丢弃。HTTP 409。"""

    code = "memory_limit"
