"""工坊自己的请求错误（纯领域）。"""

from __future__ import annotations

from server.kernel.errors import InvalidRequestError


class WorkshopRequestError(InvalidRequestError, ValueError):
    """派工或会诊的请求不合规：既是平台的 ``InvalidRequestError``（HTTP 400），也是契约稿第 9.2 节
    约定的 ``ValueError``（管家给不了名片上没有的联网能力、会诊人数不对等）。"""
