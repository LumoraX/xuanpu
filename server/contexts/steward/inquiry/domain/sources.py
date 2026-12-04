"""来源与取值（设计稿第 5.6、5.7 节）：域名归一、「两处说法一致」、取值有没有变。

- 来源域名：去掉 ``www.``，按后两段算；``com.cn``、``net.cn``、``org.cn``、``gov.cn``、``edu.cn``、
  ``co.uk`` 这类按后三段。同一域名的多页只算一处。
- 「两处说法一致」：``value_key`` 相同、域名不同的处数；只影响措辞，**不升级**为已证实。
- 变化：``changed`` 时取值不同才算（两边都是数时变动超过 5% 才算）；``below``/``above`` 越过阈值的
  那一次才算（一直在线下不重复回报）。
"""

from __future__ import annotations

import re
from collections import Counter
from typing import TYPE_CHECKING
from urllib.parse import urlsplit

if TYPE_CHECKING:
    from collections.abc import Iterable, Sequence

    from server.contexts.steward.inquiry.domain.model import Finding, WatchRule

SECOND_LEVEL = frozenset({"com.cn", "net.cn", "org.cn", "gov.cn", "edu.cn", "ac.cn", "co.uk",
                          "org.uk", "ac.uk", "co.jp", "com.hk", "com.tw", "com.au"})
"""要按后三段算的二级后缀。"""
CHANGE_RATIO = 0.05
"""数值型取值变动超过多少才算变化。"""
_NUMBER = re.compile(r"-?\d+(?:\.\d+)?")


def domain_of(url_or_host: str) -> str:
    """网址或主机名 → 来源域名（小写、去 ``www.``、后两段或三段）。"""
    host = urlsplit(url_or_host).hostname if "//" in url_or_host else url_or_host
    host = (host or "").lower().strip(".")
    host = host.removeprefix("www.")
    parts = host.split(".")
    keep = 3 if ".".join(parts[-2:]) in SECOND_LEVEL else 2
    return ".".join(parts[-keep:])


def agreeing(findings: Sequence[Finding]) -> int:
    """「说法一致」的处数：同一 ``value_key`` 下不同域名的最多处数；没取值的各算一处。"""
    if not findings:
        return 0
    groups: dict[str, set[str]] = {}
    for f in findings:
        if f.value_key is not None:
            groups.setdefault(f.value_key, set()).add(f.source.domain)
    return max([1, *(len(domains) for domains in groups.values())])


def majority(keys: Iterable[str | None]) -> str | None:
    """多页取出现最多的取值（并列取先出现的）；都没有为 None。"""
    counted = Counter(k for k in keys if k)
    return counted.most_common(1)[0][0] if counted else None


def number_of(key: str | None) -> float | None:
    """取值里的第一个数（去掉千分位逗号）；没有为 None。"""
    if key is None:
        return None
    found = _NUMBER.search(key.replace(",", ""))
    return float(found.group()) if found else None


def _moved(previous: str, new: str) -> bool:
    """``changed``：两边都是数时变动超过 5%，否则字面不同。"""
    old_n, new_n = number_of(previous), number_of(new)
    if old_n is not None and new_n is not None:
        if old_n == 0:
            return new_n != 0
        return abs(new_n - old_n) / abs(old_n) > CHANGE_RATIO
    return previous != new


def _beyond(rule: WatchRule, threshold: float, key: str | None) -> bool:
    """取值是否在阈值那一侧（``below`` 低于、``above`` 高于）。"""
    value = number_of(key)
    if value is None:
        return False
    return value < threshold if rule == "below" else value > threshold


def is_change(rule: WatchRule, threshold: float | None, previous: str | None,
              new: str | None) -> bool:
    """这一次的取值相对上一次算不算变化（第一次没有 ``previous``，只记基线，不算）。"""
    if previous is None or new is None:
        return False
    if rule == "changed":
        return _moved(previous, new)
    if threshold is None:
        raise ValueError(f"{rule} 要有阈值")
    return _beyond(rule, threshold, new) and not _beyond(rule, threshold, previous)


__all__ = ["CHANGE_RATIO", "SECOND_LEVEL", "agreeing", "domain_of", "is_change", "majority",
           "number_of"]
