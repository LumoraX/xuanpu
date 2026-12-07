"""M1 官方市场与插件签名的细化错误类型。

全部继承 W4-0 与内核已冻结的异常基类，不修改 ``server/kernel/errors.py`` 与
``server/kernel/plugins/ports.py``；错误码均已在 ``docs/architecture/http-api.md`` 预登记：

- ``PluginUnsafeError``（400 ``plugin_unsafe``）：静态安全硬门禁不通过，不可强装；
- ``SignatureTamperedError``（400 ``signature_tampered``）：带签名但被篡改或验签失败，绝不降级；
- ``RiskAcceptanceRequiredError``（409 ``risk_acceptance_required``）：市场外包缺少有效风险确认。
"""

from __future__ import annotations

from server.kernel.errors import ConflictError, PackageInvalidError
from server.kernel.plugins.ports import PluginSignatureInvalid


class PluginUnsafeError(PackageInvalidError):
    """静态安全硬门禁拒收：符号链接、路径穿越、超限、进程内隔离、环境变量劫持或前端违规等。"""

    code = "plugin_unsafe"


class SignatureTamperedError(PluginSignatureInvalid):
    """带签名的归档或索引被篡改（哈希不符、签名不符、重复条目或非官方伪造官方签名），绝不降级。"""

    code = "signature_tampered"


class RiskAcceptanceRequiredError(ConflictError):
    """非官方市场包缺少有效风险令牌或主人未显式确认 ``risk_accepted=True``。"""

    code = "risk_acceptance_required"


__all__ = [
    "PluginUnsafeError",
    "RiskAcceptanceRequiredError",
    "SignatureTamperedError",
]
