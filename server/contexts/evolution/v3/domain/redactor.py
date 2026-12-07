"""对话轨迹确定性脱敏器（纯函数，无 IO；E1 设计稿第 2、5、6 节）。

按确定顺序执行零模型、零随机性的脱敏替换：
1. 主人真名与邮箱 → ``[OWNER]``（最长优先）；
2. 来自记忆的人物与组织实体名及别名 → ``[PERSON_N]`` / ``[ORG_N]``（按字符串长度降序匹配，
   同一实体的本名与别名共用同一代号）；
3. 显式密钥明文、形似密钥串（``sk-`` / ``ghp_`` / ``xoxb-`` / ``Bearer`` 等）与 URL 查询/路径令牌 → ``[SECRET]``；
4. 邮箱 → ``[EMAIL_N]``、中国大陆手机号 → ``[PHONE_N]``、身份证号 → ``[ID_N]``、银行卡号 → ``[CARD_N]``。

同一预览内相同原串恒映射到同一代号，便于影子回放保持指代连贯且零隐私残留。
"""

from __future__ import annotations

import re
from typing import TYPE_CHECKING, Literal

from server.kernel.redaction import MASK
from server.kernel.redaction import redact as redact_known_secrets

if TYPE_CHECKING:
    from collections.abc import Sequence

EntityTag = Literal["PERSON", "ORG"]

_GENERIC_OWNER_NAMES = frozenset({"主人", "owner", "Owner", "OWNER"})

_SECRET_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"\b(?:sk|pk|ghp|gho|ghu|ghs|ghr|xox[bp]|AKIA|AIza)[-_]?[A-Za-z0-9_-]{12,}\b"),
    re.compile(r"\bBearer\s+[A-Za-z0-9._~+/=-]{16,}\b"),
)
_URL_TOKEN_RE = re.compile(
    r"(https?://[^\s?#]+)(\?[^\s#]+)",
    re.IGNORECASE,
)
_URL_PATH_TOKEN_RE = re.compile(
    r"(https?://[^\s/?#]+/(?:[^\s/?#]+/)*)(?:token|key|secret|auth|sig)/([A-Za-z0-9._~-]{12,})",
    re.IGNORECASE,
)
_EMAIL_RE = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
_PHONE_RE = re.compile(r"(?<!\d)(?:\+?86[- ]?)?1[3-9]\d{9}(?!\d)")
_ID_CARD_RE = re.compile(
    r"(?<!\d)[1-9]\d{5}(?:19|20)\d{2}(?:0[1-9]|1[0-2])(?:0[1-9]|[12]\d|3[01])\d{3}[\dXx](?!\d)"
)
_BANK_CARD_RE = re.compile(r"(?<!\d)(?:\d{4}[- ]?){3}\d{4,7}(?!\d)")


class TrajectoryRedactor:
    """单次分享预览内的确定性对话脱敏器。"""

    def __init__(
        self,
        *,
        owner_names: Sequence[str] = (),
        owner_emails: Sequence[str] = (),
        entity_groups: Sequence[tuple[EntityTag, Sequence[str]]] = (),
        people: Sequence[str] = (),
        organizations: Sequence[str] = (),
        known_secrets: Sequence[str] = (),
    ) -> None:
        """按最长优先预排主人信息与记忆实体名表。"""
        owner_tokens = [
            tok.strip()
            for tok in (*owner_names, *owner_emails)
            if tok and tok.strip() and tok.strip() not in _GENERIC_OWNER_NAMES
        ]
        self._owner_tokens = sorted(set(owner_tokens), key=len, reverse=True)

        # 合并 entity_groups 与独立的 people/organizations，使同一实体的本名与别名映射到同一组键
        entries: list[tuple[str, EntityTag, str]] = []
        for idx, (tag, names) in enumerate(entity_groups):
            group_key = f"grp:{tag}:{idx}"
            for raw in names:
                cleaned = raw.strip()
                if cleaned:
                    entries.append((cleaned, tag, group_key))
        for raw in people:
            cleaned = raw.strip()
            if cleaned:
                entries.append((cleaned, "PERSON", f"lit:PERSON:{cleaned}"))
        for raw in organizations:
            cleaned = raw.strip()
            if cleaned:
                entries.append((cleaned, "ORG", f"lit:ORG:{cleaned}"))

        # 按字符串长度降序、相同长度按字典序稳定排序，避免短词把长词截碎
        seen_names: set[str] = set()
        deduped: list[tuple[str, EntityTag, str]] = []
        for name, tag, gkey in sorted(entries, key=lambda item: (-len(item[0]), item[0])):
            if name not in seen_names:
                seen_names.add(name)
                deduped.append((name, tag, gkey))
        self._entities = deduped
        self._known_secrets = tuple(s for s in known_secrets if s)
        self._codes: dict[str, str] = {}
        self._counts: dict[str, int] = {}

    def _code(self, key: str, label: str) -> str:
        """按类别从 1 起分配稳定代号；同一键在同一预览内复用同一代号。"""
        if key not in self._codes:
            self._counts[label] = self._counts.get(label, 0) + 1
            self._codes[key] = f"[{label}_{self._counts[label]}]"
        return self._codes[key]

    def _replace_owner(self, text: str) -> tuple[str, int]:
        """替换主人的真名与邮箱为 ``[OWNER]``。"""
        count = 0
        for tok in self._owner_tokens:
            hits = text.count(tok)
            if hits:
                text = text.replace(tok, "[OWNER]")
                count += hits
        return text, count

    def _replace_entities(self, text: str) -> tuple[str, int]:
        """按最长优先替换人物与组织实体名及别名。"""
        count = 0
        for name, tag, group_key in self._entities:
            hits = text.count(name)
            if hits:
                text = text.replace(name, self._code(group_key, tag))
                count += hits
        return text, count

    def _replace_secrets_and_urls(self, text: str) -> tuple[str, int]:
        """清洗显式密钥明文、形似密钥串以及 URL 查询串与路径令牌。"""
        count = 0
        if self._known_secrets:
            masked = redact_known_secrets(text, self._known_secrets)
            if masked != text:
                hits = masked.count(MASK)
                text = masked.replace(MASK, "[SECRET]")
                count += max(1, hits)
        text, n = _URL_PATH_TOKEN_RE.subn(r"\1[SECRET]", text)
        count += n
        text, n = _URL_TOKEN_RE.subn(r"\1?[SECRET]", text)
        count += n
        for pat in _SECRET_PATTERNS:
            text, n = pat.subn("[SECRET]", text)
            count += n
        return text, count

    def _replace_pii(self, text: str) -> tuple[str, int]:
        """清洗邮箱、手机号、身份证号与银行卡号。"""
        count = 0
        for pattern, label in (
            (_EMAIL_RE, "EMAIL"),
            (_PHONE_RE, "PHONE"),
            (_ID_CARD_RE, "ID"),
            (_BANK_CARD_RE, "CARD"),
        ):
            def _sub(match: re.Match[str], lb: str = label) -> str:
                return self._code(f"{lb}:{match.group(0)}", lb)

            text, n = pattern.subn(_sub, text)
            count += n
        return text, count

    def redact(self, text: str) -> tuple[str, int]:
        """脱敏单段对话文本，返回 ``(脱敏后文本, 替换总次数)``。"""
        total = 0
        for step in (
            self._replace_owner,
            self._replace_entities,
            self._replace_secrets_and_urls,
            self._replace_pii,
        ):
            text, hits = step(text)
            total += hits
        return text, total
