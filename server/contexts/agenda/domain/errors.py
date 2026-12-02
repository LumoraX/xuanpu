"""事务领域的异常。"""

from __future__ import annotations

from server.kernel.errors import InvalidRequestError


class AgendaRuleError(InvalidRequestError, ValueError):
    """入参或领域规则不合：结束不晚于开始、时间没带时区、标题为空或过长等。

    同时是 ``ValueError``（``AgendaApi`` 契约要求）与 ``InvalidRequestError``（HTTP 400）。
    """

    code = "agenda_invalid"


__all__ = ["AgendaRuleError"]
