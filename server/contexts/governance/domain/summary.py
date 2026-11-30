"""留痕摘要的校验：只收给主人看的一句话，不收凭据，也不截断。"""

from __future__ import annotations

import re

MAX_SUMMARY = 200
"""摘要最长字数。"""

# 形似凭据的片段：出现就拒收，治理不持有任何密钥明文，没法精确去除
_CREDENTIAL = re.compile(
    r"sk-[A-Za-z0-9_-]{8,}"
    r"|Bearer\s+\S+"
    r"|ghp_[A-Za-z0-9]{8,}"
    r"|xox[bp]-[A-Za-z0-9-]+"
    r"|[0-9A-Fa-f]{32,}"
    # 32 位以上、既有数字又有字母的 base64 字符连续段；不含 ``_``、``-``，放过普通长标识符
    r"|(?=[A-Za-z0-9+/=]*[0-9])(?=[A-Za-z0-9+/=]*[A-Za-z])[A-Za-z0-9+/=]{32,}"
)


def check_summary(text: str) -> str:
    """校验摘要：空、超过 200 字或形似凭据抛 ``ValueError``，否则原样返回。"""
    if not text.strip():
        raise ValueError("摘要不能为空")
    if len(text) > MAX_SUMMARY:
        raise ValueError(f"摘要超过 {MAX_SUMMARY} 字")
    if _CREDENTIAL.search(text):
        raise ValueError("摘要里有形似凭据的内容，不收")
    return text
