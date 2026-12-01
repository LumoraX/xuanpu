"""vCard（.vcf）通讯录纯解析：展开折行、解码 QUOTED-PRINTABLE、逐张名片映射为 PersonProfile。

从 `people/importer.py` 原样搬来，不碰任何存储。
"""

from __future__ import annotations

import quopri
import re
from typing import Any, Literal

from server.contexts.memory.domain.contacts_fields import (
    _CJK_RE,
    _TYPE_LABEL_MAP,
    MAX_IMPORT_ITEMS,
    ParsedContact,
    ParsedFileResult,
    _assemble_name,
    _finalize_profile,
    _infer_im_kind,
    _parse_birth,
    _parse_gender,
    _strip_apple_label,
)
from server.kernel.errors import InvalidRequestError

_SKIPPED_VCARD_PROPS = frozenset({"PHOTO", "LOGO", "SOUND", "KEY"})

def _unfold_vcard_lines(text: str) -> list[str]:
    """按 RFC 2426/6350 与 vCard 2.1 QP 软换行规则展开折行。"""
    raw_lines = text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    unfolded: list[str] = []
    qp_continuing = False
    for line in raw_lines:
        if qp_continuing and unfolded:
            unfolded[-1] = unfolded[-1][:-1] + line
            qp_continuing = line.endswith("=")
            continue
        if line.startswith((" ", "\t")) and unfolded:
            unfolded[-1] += line[1:]
            continue
        unfolded.append(line)
        upper = line.upper()
        header = upper.split(":", 1)[0] if ":" in upper else ""
        qp_continuing = ("QUOTED-PRINTABLE" in header) and line.endswith("=")
    return unfolded


def _split_vcard_line(line: str) -> tuple[str, str] | None:
    """在参数引号之外找到首个冒号，拆出属性头与属性值。"""
    in_quote = False
    for idx, ch in enumerate(line):
        if ch == '"':
            in_quote = not in_quote
        elif ch == ":" and not in_quote:
            return line[:idx], line[idx + 1 :]
    return None


def _split_unescaped(value: str, sep: str) -> list[str]:
    """按未转义的分隔符拆分 vCard 结构化字段（如 N / ORG / ADR）。"""
    parts: list[str] = []
    buf: list[str] = []
    escaped = False
    for ch in value:
        if escaped:
            buf.append("\\" + ch)
            escaped = False
        elif ch == "\\":
            escaped = True
        elif ch == sep:
            parts.append("".join(buf))
            buf = []
        else:
            buf.append(ch)
    if escaped:
        buf.append("\\")
    parts.append("".join(buf))
    return parts


def _unescape_vcard(value: str) -> str:
    """反转义 vCard 转义序列（\\n \\, \\; \\\\）。"""
    out: list[str] = []
    idx = 0
    length = len(value)
    while idx < length:
        ch = value[idx]
        if ch == "\\" and idx + 1 < length:
            nxt = value[idx + 1]
            if nxt in ("n", "N"):
                out.append("\n")
            elif nxt in (",", ";", "\\", ":"):
                out.append(nxt)
            else:
                out.append(nxt)
            idx += 2
        else:
            out.append(ch)
            idx += 1
    return "".join(out)


def _decode_vcard_value(raw_value: str, params: dict[str, list[str]]) -> str:
    """解码 QUOTED-PRINTABLE（含指定 CHARSET）的 vCard 属性值。"""
    encodings = [e.upper() for e in params.get("ENCODING", [])]
    if "QUOTED-PRINTABLE" not in encodings:
        return raw_value
    charset = (params.get("CHARSET", ["utf-8"])[0] or "utf-8").strip()
    decoded_bytes = quopri.decodestring(raw_value.encode("ascii", errors="ignore"))
    for enc in (charset, "utf-8", "gb18030"):
        try:
            return decoded_bytes.decode(enc)
        except (LookupError, UnicodeDecodeError):
            continue
    return decoded_bytes.decode("utf-8", errors="replace")


def _parse_vcard_header(header: str) -> tuple[str, str, dict[str, list[str]]]:
    """解析属性头为 (group, prop_name, params)。"""
    segments = _split_unescaped(header, ";")
    first = segments[0].strip()
    if "." in first:
        group, prop = first.split(".", 1)
    else:
        group, prop = "", first
    params: dict[str, list[str]] = {}
    for seg in segments[1:]:
        seg = seg.strip()
        if not seg:
            continue
        if "=" in seg:
            k, v = seg.split("=", 1)
            key = k.strip().upper()
            vals = [item.strip().strip('"') for item in v.split(",") if item.strip()]
            params.setdefault(key, []).extend(vals)
        else:
            upper = seg.upper()
            if upper in ("QUOTED-PRINTABLE", "BASE64", "B", "8BIT", "7BIT"):
                params.setdefault("ENCODING", []).append(upper)
            elif upper == "PREF":
                params.setdefault("PREF", []).append("1")
            else:
                params.setdefault("TYPE", []).append(seg.strip('"'))
    return group.strip().lower(), prop.strip().upper(), params


def _vcard_type_label(
    params: dict[str, list[str]], custom_label: str, default: str
) -> tuple[str, bool]:
    """从 TYPE / PREF 与 X-ABLabel 提取中文标签与是否首选标记。"""
    types = [t.upper() for t in params.get("TYPE", [])]
    is_pref = bool(params.get("PREF")) or ("PREF" in types)
    if custom_label:
        return _strip_apple_label(custom_label), is_pref
    for t in types:
        if t in ("PREF", "INTERNET", "VOICE", "MSG"):
            continue
        if t in _TYPE_LABEL_MAP:
            return _TYPE_LABEL_MAP[t], is_pref
    return default, is_pref


def _parse_single_vcard(lines: list[str], card_index: int) -> ParsedContact | None:
    """将单个 VCARD 块解析为 ParsedContact。"""
    parsed_props: list[tuple[str, str, dict[str, list[str]], str]] = []
    ab_labels: dict[str, str] = {}

    for line in lines:
        split = _split_vcard_line(line)
        if split is None:
            continue
        header, raw_val = split
        group, prop, params = _parse_vcard_header(header)
        if prop in _SKIPPED_VCARD_PROPS:
            continue
        decoded = _decode_vcard_value(raw_val, params)
        if prop == "X-ABLABEL" and group:
            ab_labels[group] = _unescape_vcard(decoded).strip()
            continue
        parsed_props.append((group, prop, params, decoded))

    fn = ""
    structured_name = ""
    aliases: list[str] = []
    org = ""
    department = ""
    title = ""
    gender: Literal["male", "female", "other", "unknown"] = "unknown"
    birth: dict[str, Any] | None = None
    city = ""
    addresses: list[str] = []
    contacts: list[dict[str, Any]] = []
    tags: list[str] = []
    notes: list[str] = []
    extra: dict[str, str] = {}
    warnings: list[str] = []

    for group, prop, params, decoded in parsed_props:
        custom_label = ab_labels.get(group, "")
        if prop == "FN":
            val = _unescape_vcard(decoded).strip()
            if val and not fn:
                fn = val
        elif prop == "N":
            comps = [_unescape_vcard(c).strip() for c in _split_unescaped(decoded, ";")]
            family = comps[0] if len(comps) > 0 else ""
            given = comps[1] if len(comps) > 1 else ""
            middle = comps[2] if len(comps) > 2 else ""
            assembled = _assemble_name(family, given, middle)
            if assembled and not structured_name:
                structured_name = assembled
        elif prop == "NICKNAME":
            for part in _split_unescaped(decoded, ","):
                cleaned = _unescape_vcard(part).strip()
                if cleaned:
                    aliases.append(cleaned)
        elif prop == "ORG":
            comps = [
                _unescape_vcard(c).strip()
                for c in _split_unescaped(decoded, ";")
                if c.strip()
            ]
            if comps and not org:
                org = comps[0]
            if len(comps) > 1 and not department:
                department = " / ".join(comps[1:])
        elif prop in ("TITLE", "ROLE"):
            val = _unescape_vcard(decoded).strip()
            if val and not title:
                title = val
        elif prop in ("GENDER", "X-GENDER"):
            if gender == "unknown":
                gender = _parse_gender(_unescape_vcard(decoded))
        elif prop == "BDAY":
            if birth is None:
                parsed_birth, warn = _parse_birth(_unescape_vcard(decoded))
                if parsed_birth is not None:
                    birth = parsed_birth
                elif warn:
                    warnings.append(f"第 {card_index} 条：{warn}")
        elif prop == "TEL":
            raw_tel = _unescape_vcard(decoded).strip()
            val = re.sub(r"^tel:", "", raw_tel, flags=re.IGNORECASE).strip()
            if val:
                label, is_pref = _vcard_type_label(params, custom_label, "电话")
                contacts.append(
                    {"kind": "phone", "value": val, "label": label, "primary": is_pref}
                )
        elif prop == "EMAIL":
            raw_mail = _unescape_vcard(decoded).strip()
            val = re.sub(r"^mailto:", "", raw_mail, flags=re.IGNORECASE).strip()
            if val:
                label, is_pref = _vcard_type_label(params, custom_label, "邮箱")
                contacts.append(
                    {"kind": "email", "value": val, "label": label, "primary": is_pref}
                )
        elif prop in ("IMPP", "X-SOCIALPROFILE", "X-WECHAT", "X-QQ", "X-FEISHU"):
            raw_im = _unescape_vcard(decoded).strip()
            if raw_im:
                service_hint = " ".join([
                    prop,
                    custom_label,
                    *params.get("X-SERVICE-TYPE", []),
                    *params.get("TYPE", []),
                ])
                kind, val = _infer_im_kind(service_hint, raw_im)
                label = _strip_apple_label(custom_label) if custom_label else (
                    {"wechat": "微信", "qq": "QQ", "feishu": "飞书", "other": "社交"}[kind]
                )
                contacts.append({"kind": kind, "value": val, "label": label, "primary": False})
        elif prop == "ADR":
            comps = [_unescape_vcard(c).strip() for c in _split_unescaped(decoded, ";")]
            # RFC: 0=po_box, 1=extended, 2=street, 3=locality(city), 4=region, 5=postal, 6=country
            locality = comps[3] if len(comps) > 3 else ""
            region = comps[4] if len(comps) > 4 else ""
            if locality and not city:
                city = locality
            elif region and not city:
                city = region
            # 按中英文习惯拼接地址
            non_empty = [c for c in comps if c]
            if non_empty:
                joined_test = "".join(non_empty)
                if _CJK_RE.search(joined_test):
                    ordered = [
                        comps[idx] for idx in (6, 4, 3, 2, 1, 0, 5)
                        if idx < len(comps) and comps[idx]
                    ]
                    addresses.append(" ".join(ordered))
                else:
                    ordered = [
                        comps[idx] for idx in (2, 1, 3, 4, 5, 6)
                        if idx < len(comps) and comps[idx]
                    ]
                    addresses.append(", ".join(ordered))
        elif prop == "CATEGORIES":
            for part in _split_unescaped(decoded, ","):
                cleaned = _unescape_vcard(part).strip()
                if cleaned:
                    tags.append(cleaned)
        elif prop == "NOTE":
            val = _unescape_vcard(decoded).strip()
            if val:
                notes.append(val)
        elif prop == "URL":
            val = _unescape_vcard(decoded).strip()
            if val and "website" not in extra:
                extra["website"] = val

    if addresses:
        extra["address"] = addresses[0]

    return _finalize_profile(
        {
            "name": fn or structured_name,
            "aliases": aliases,
            "gender": gender,
            "birth": birth,
            "organization": org,
            "department": department,
            "title": title,
            "city": city,
            "contacts": contacts,
            "tags": tags,
            "summary": "\n".join(notes),
            "extra": extra,
        },
        warnings,
    )


def parse_vcard(text: str) -> ParsedFileResult:
    """解析完整 .vcf 文件中的所有 VCARD 记录。"""
    lines = _unfold_vcard_lines(text)
    blocks: list[list[str]] = []
    current: list[str] | None = None
    for line in lines:
        upper = line.strip().upper()
        if upper == "BEGIN:VCARD":
            current = []
        elif upper == "END:VCARD":
            if current is not None:
                blocks.append(current)
                current = None
        elif current is not None and line.strip():
            current.append(line)

    if not blocks:
        raise InvalidRequestError("未在 .vcf 文件中找到有效的联系人（BEGIN:VCARD）")
    if len(blocks) > MAX_IMPORT_ITEMS:
        raise InvalidRequestError(
            f"单次最多导入 {MAX_IMPORT_ITEMS} 位联系人，"
            f"当前文件包含 {len(blocks)} 条，请分批导入"
        )

    items: list[ParsedContact] = []
    warnings: list[str] = []
    skipped = 0
    for idx, block in enumerate(blocks, start=1):
        parsed = _parse_single_vcard(block, idx)
        if parsed is None:
            skipped += 1
            warnings.append(f"第 {idx} 条名片缺少姓名与联系方式，已跳过")
        else:
            items.append(parsed)
            warnings.extend(parsed.warnings)
    return ParsedFileResult(
        fmt="vcf",
        total_rows=len(blocks),
        skipped_count=skipped,
        items=items,
        warnings=warnings[:50],
    )
