"""通讯录解析的公共部分：上限常量、解析结果类型、字段清洗与 PersonProfile 校验。

从 `people/importer.py` 原样搬来，只依赖标准库、`people/models.py` 的纯模型与内核错误类型；
不碰任何存储。vCard 与 CSV 两种格式的解析分别在 `contacts_vcard.py`、`contacts_csv.py`。
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Literal

from pydantic import ValidationError

from server.contexts.memory.people.models import BirthInfo, ContactEntry, validate_profile
from server.kernel.errors import InvalidRequestError

MAX_IMPORT_BYTES = 5 * 1024 * 1024
MAX_IMPORT_ITEMS = 1000

ImportFormat = Literal["auto", "vcf", "csv"]
ResolvedFormat = Literal["vcf", "csv"]

_CJK_RE = re.compile(r"[\u4e00-\u9fff\u3400-\u4dbf]")

_GOOGLE_SYSTEM_LABELS = frozenset({
    "* mycontacts",
    "mycontacts",
    "my contacts",
    "* starred",
    "starred",
    "system group: my contacts",
    "system group: friends",
    "system group: family",
    "system group: coworkers",
})

_TYPE_LABEL_MAP = {
    "CELL": "手机",
    "MOBILE": "手机",
    "IPHONE": "手机",
    "WORK": "工作",
    "HOME": "家庭",
    "MAIN": "总机",
    "FAX": "传真",
    "WORK FAX": "工作传真",
    "HOME FAX": "家庭传真",
    "OTHER": "其他",
    "PERSONAL": "个人",
    "VOICE": "电话",
}


@dataclass(slots=True)
class ParsedContact:
    """单条解析后的联系人资料与非致命告警。"""

    profile: dict[str, Any]
    warnings: list[str] = field(default_factory=list)


@dataclass(slots=True)
class ParsedFileResult:
    """整个文件解析后的汇总结果。"""

    fmt: ResolvedFormat
    total_rows: int
    skipped_count: int
    items: list[ParsedContact]
    warnings: list[str]


def _clean_text(value: str, limit: int) -> str:
    """清理首尾空白与不可见控制字符并按上限截断。"""
    cleaned = value.replace("\x00", "").strip()
    if len(cleaned) > limit:
        return cleaned[:limit].rstrip()
    return cleaned


def _clean_single_line(value: str, limit: int) -> str:
    """将多行字段折叠为单行并截断。"""
    collapsed = re.sub(r"\s+", " ", value.replace("\x00", "")).strip()
    if len(collapsed) > limit:
        return collapsed[:limit].rstrip()
    return collapsed


def _normalize_phone_key(raw: str) -> str:
    """归一化电话号码以便跨格式查重（去除空格/横杠/括号及常见中国区号前缀）。"""
    digits = re.sub(r"[^\d+]", "", raw.strip())
    if digits.startswith("0086") and len(digits) == 15:
        digits = digits[4:]
    elif digits.startswith("+86") and len(digits) == 14:
        digits = digits[3:]
    elif digits.startswith("86") and len(digits) == 13 and digits[2] == "1":
        digits = digits[2:]
    return digits.casefold()


def contact_match_keys(contacts: list[dict[str, Any]]) -> set[str]:
    """提取联系方式的归一化匹配键集合。"""
    keys: set[str] = set()
    for entry in contacts:
        val = str(entry.get("value") or "").strip()
        if not val:
            continue
        keys.add(val.casefold())
        if entry.get("kind") == "phone":
            norm = _normalize_phone_key(val)
            if len(norm) >= 6:
                keys.add(norm)
    return keys



def _parse_birth(raw: str) -> tuple[dict[str, Any] | None, str | None]:
    """解析常见生日格式（YYYY-MM-DD / YYYYMMDD / --MM-DD / MM/DD/YYYY / YYYY年M月D日）。"""
    text = raw.strip()
    if not text:
        return None, None
    # 去掉 ISO 时间后缀（如 1986-05-12T00:00:00Z）
    text = re.split(r"[T\s]", text, maxsplit=1)[0]
    year: int | None = None
    month: int | None = None
    day: int | None = None

    if (m := re.match(r"^(\d{4})[-/.](\d{1,2})[-/.](\d{1,2})$", text)) or (
        m := re.match(r"^(\d{4})(\d{2})(\d{2})$", text)
    ):
        year, month, day = int(m.group(1)), int(m.group(2)), int(m.group(3))
    elif m := re.match(r"^--(\d{2})-?(\d{2})$", text):
        month, day = int(m.group(1)), int(m.group(2))
    elif m := re.match(r"^(\d{4})[-/.](\d{1,2})$", text):
        year, month = int(m.group(1)), int(m.group(2))
    elif m := re.match(r"^(\d{1,2})/(\d{1,2})/(\d{4})$", text):
        month, day, year = int(m.group(1)), int(m.group(2)), int(m.group(3))
    elif m := re.match(r"^(?:(\d{4})年)?(\d{1,2})月(\d{1,2})日?$", text):
        year = int(m.group(1)) if m.group(1) else None
        month, day = int(m.group(2)), int(m.group(3))
    elif m := re.match(r"^(\d{4})$", text):
        year = int(m.group(1))
    else:
        return None, f"无法解析生日「{text[:32]}」，已忽略"

    # Google / Apple 常用 1604 或 0000 作为无年份占位
    if year is not None and (year < 1900 or year > 2100):
        year = None
    try:
        info = BirthInfo(year=year, month=month, day=day, calendar="solar")
    except (ValidationError, ValueError):
        # 日期本身不存在（如 2 月 30 日）：不进资料，但作为告警告诉主人，不悄悄吞掉
        return None, f"生日日期「{text[:32]}」无效，已忽略"
    return info.model_dump(), None


def _parse_gender(raw: str) -> Literal["male", "female", "other", "unknown"]:
    """规范化性别字段。"""
    val = raw.strip().split(";", 1)[0].strip().casefold()
    if val in {"m", "male", "男", "man"}:
        return "male"
    if val in {"f", "female", "女", "woman"}:
        return "female"
    if val in {"o", "other", "其他", "n", "u"} and val in {"o", "other", "其他"}:
        return "other"
    return "unknown"


def _strip_apple_label(raw: str) -> str:
    """清理 Apple X-ABLabel 的 _$!<...>!$_ 包装。"""
    cleaned = raw.strip()
    m = re.match(r"^_\$!<(.+?)>!\$_$", cleaned)
    if m:
        cleaned = m.group(1).strip()
    return _TYPE_LABEL_MAP.get(cleaned.upper(), cleaned)


def _infer_im_kind(
    service: str, value: str
) -> tuple[Literal["wechat", "qq", "feishu", "other"], str]:
    """根据 IM 协议名或前缀识别微信 / QQ / 飞书。"""
    marker = f"{service} {value}".casefold()
    cleaned_val = re.sub(r"^[a-zA-Z][a-zA-Z0-9+.-]*:", "", value).strip()
    if any(k in marker for k in ("wechat", "weixin", "微信")):
        return "wechat", cleaned_val or value.strip()
    if "qq" in marker:
        return "qq", cleaned_val or value.strip()
    if any(k in marker for k in ("feishu", "lark", "飞书")):
        return "feishu", cleaned_val or value.strip()
    return "other", cleaned_val or value.strip()


def _dedup_contacts(entries: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """按类型与归一化值去重联系方式，最多保留 20 条并确保手机号有主号码。"""
    seen: set[tuple[str, str]] = set()
    result: list[dict[str, Any]] = []
    for raw in entries:
        val = _clean_single_line(str(raw.get("value") or ""), 255)
        if not val:
            continue
        kind = raw.get("kind", "other")
        norm = _normalize_phone_key(val) if kind == "phone" else val.casefold()
        key = (kind, norm or val.casefold())
        if key in seen:
            continue
        seen.add(key)
        label = _clean_single_line(str(raw.get("label") or ""), 64)
        try:
            validated = ContactEntry(
                kind=kind,
                value=val,
                label=label,
                primary=bool(raw.get("primary", False)),
            ).model_dump()
        except ValidationError:
            continue
        result.append(validated)
        if len(result) >= 20:
            break
    phones = [c for c in result if c["kind"] == "phone"]
    if phones and not any(c["primary"] for c in phones):
        phones[0]["primary"] = True
    return result


def _clean_tags(raw_tags: list[str]) -> list[str]:
    """过滤 Google 系统标签并按上限 30 条去重。"""
    seen: set[str] = set()
    tags: list[str] = []
    for item in raw_tags:
        cleaned = _clean_single_line(item, 64)
        if not cleaned or cleaned.casefold() in _GOOGLE_SYSTEM_LABELS:
            continue
        marker = cleaned.casefold()
        if marker in seen:
            continue
        seen.add(marker)
        tags.append(cleaned)
        if len(tags) >= 30:
            break
    return tags


def _clean_aliases(raw_aliases: list[str], primary_name: str) -> list[str]:
    """清洗并去重别名，过滤与主姓名重复项，上限 20 条。"""
    seen: set[str] = {primary_name.casefold()} if primary_name else set()
    aliases: list[str] = []
    for item in raw_aliases:
        cleaned = _clean_single_line(item, 80)
        if not cleaned:
            continue
        marker = cleaned.casefold()
        if marker in seen:
            continue
        seen.add(marker)
        aliases.append(cleaned)
        if len(aliases) >= 20:
            break
    return aliases


def _assemble_name(family: str, given: str, middle: str = "") -> str:
    """按中文无空格、英文空格规则拼接结构化姓名。"""
    parts = [p.strip() for p in (family, middle, given) if p and p.strip()]
    if not parts:
        return ""
    joined = "".join(parts)
    if _CJK_RE.search(joined):
        return f"{family.strip()}{middle.strip()}{given.strip()}".strip()
    return " ".join(p.strip() for p in (given, middle, family) if p and p.strip())


def _finalize_profile(raw: dict[str, Any], warnings: list[str]) -> ParsedContact | None:
    """将归一化后的中间字典严格校验为 PersonProfile。"""
    name = _clean_single_line(str(raw.get("name") or ""), 120)
    contacts = _dedup_contacts(raw.get("contacts") or [])
    org = _clean_single_line(str(raw.get("organization") or ""), 200)
    if not name:
        if org:
            name = _clean_single_line(org, 120)
        elif contacts:
            name = _clean_single_line(contacts[0]["value"], 120)
        else:
            return None
    extra_clean: dict[str, str] = {}
    for k, v in (raw.get("extra") or {}).items():
        ck = _clean_single_line(str(k), 64)
        cv = _clean_text(str(v), 500)
        if ck and cv:
            extra_clean[ck] = cv
        if len(extra_clean) >= 30:
            break
    candidate: dict[str, Any] = {
        "name": name,
        "aliases": _clean_aliases(raw.get("aliases") or [], name),
        "gender": raw.get("gender") or "unknown",
        "birth": raw.get("birth"),
        "organization": org,
        "department": _clean_single_line(str(raw.get("department") or ""), 200),
        "title": _clean_single_line(str(raw.get("title") or ""), 200),
        "city": _clean_single_line(str(raw.get("city") or ""), 100),
        "contacts": contacts,
        "tags": _clean_tags(raw.get("tags") or []),
        "summary": _clean_text(str(raw.get("summary") or ""), 2000),
        "attachment_file_ids": [],
        "extra": extra_clean,
    }
    try:
        validated = validate_profile(candidate)
    except InvalidRequestError as exc:
        warnings.append(str(exc))
        return None
    return ParsedContact(profile=validated, warnings=warnings)
