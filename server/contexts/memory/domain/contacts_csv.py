"""CSV 通讯录纯解析：兼容 Google Contacts、Outlook 与通用中英文表头。

从 `people/importer.py` 原样搬来，不碰任何存储。
"""

from __future__ import annotations

import csv
import io
import re
from typing import Any

from server.contexts.memory.domain.contacts_fields import (
    _TYPE_LABEL_MAP,
    MAX_IMPORT_ITEMS,
    ParsedContact,
    ParsedFileResult,
    _assemble_name,
    _finalize_profile,
    _infer_im_kind,
    _parse_birth,
    _parse_gender,
)
from server.kernel.errors import InvalidRequestError

_GOOGLE_PHONE_COL_RE = re.compile(r"^phone\s*(\d+)\s*-\s*(value|type|label)$")
_GOOGLE_EMAIL_COL_RE = re.compile(r"^e-?mail\s*(\d+)\s*-\s*(value|type|label)$")
_GOOGLE_ADDR_COL_RE = re.compile(
    r"^address\s*(\d+)\s*-\s*(formatted|street|city|region|postal code|country|extended address)$"
)
_GOOGLE_WEB_COL_RE = re.compile(r"^website\s*(\d+)\s*-\s*(value|type|label)$")
_GOOGLE_IM_COL_RE = re.compile(r"^im\s*(\d+)\s*-\s*(value|service|type|label)$")
_GOOGLE_CUSTOM_COL_RE = re.compile(r"^custom field\s*(\d+)\s*-\s*(value|label)$")

def _sniff_delimiter(first_line: str) -> str | None:
    """用标准库嗅探首行的分隔符；嗅探不出（``csv.Error``）交回 None，由调用方按各分隔符个数再判。"""
    try:
        dialect = csv.Sniffer().sniff(first_line, delimiters=",\t;")
    except csv.Error:
        return None
    return dialect.delimiter if dialect.delimiter in (",", "\t", ";") else None


def _detect_csv_delimiter(sample: str) -> str:
    """安全嗅探 CSV 分隔符（逗号 / 制表符 / 分号），默认逗号。"""
    first_line = next((ln for ln in sample.splitlines() if ln.strip()), "")
    if not first_line:
        return ","
    sniffed = _sniff_delimiter(first_line)
    if sniffed is not None:
        return sniffed
    counts = {sep: first_line.count(sep) for sep in (",", "\t", ";")}
    best = max(counts, key=lambda k: counts[k])
    return best if counts[best] > 0 else ","


def _norm_header(name: str) -> str:
    """规范化 CSV 列头便于跨工具匹配。"""
    return re.sub(r"\s+", " ", name.replace("\ufeff", "").strip()).casefold()


def _split_multi_values(cell: str) -> list[str]:
    """拆分 Google Contacts 的 ' ::: ' 多值单元格。"""
    if ":::" in cell:
        return [part.strip() for part in cell.split(":::") if part.strip()]
    return [cell.strip()] if cell.strip() else []


def _parse_csv_row(headers: list[str], row: list[str], row_index: int) -> ParsedContact | None:
    """将单行 CSV 映射为 ParsedContact，兼容 Google Contacts、Outlook 与通用中文表头。"""
    cells: dict[str, str] = {}
    indexed_phones: dict[int, dict[str, str]] = {}
    indexed_emails: dict[int, dict[str, str]] = {}
    indexed_addrs: dict[int, dict[str, str]] = {}
    indexed_webs: dict[int, dict[str, str]] = {}
    indexed_ims: dict[int, dict[str, str]] = {}
    indexed_customs: dict[int, dict[str, str]] = {}

    contacts: list[dict[str, Any]] = []
    aliases: list[str] = []
    tags: list[str] = []
    notes: list[str] = []
    extra: dict[str, str] = {}
    warnings: list[str] = []

    for col_idx, header in enumerate(headers):
        if col_idx >= len(row):
            continue
        val = row[col_idx].strip()
        if not val or not header:
            continue

        if m := _GOOGLE_PHONE_COL_RE.match(header):
            slot = indexed_phones.setdefault(int(m.group(1)), {})
            slot[m.group(2)] = val
            continue
        if m := _GOOGLE_EMAIL_COL_RE.match(header):
            slot = indexed_emails.setdefault(int(m.group(1)), {})
            slot[m.group(2)] = val
            continue
        if m := _GOOGLE_ADDR_COL_RE.match(header):
            slot = indexed_addrs.setdefault(int(m.group(1)), {})
            slot[m.group(2)] = val
            continue
        if m := _GOOGLE_WEB_COL_RE.match(header):
            slot = indexed_webs.setdefault(int(m.group(1)), {})
            slot[m.group(2)] = val
            continue
        if m := _GOOGLE_IM_COL_RE.match(header):
            slot = indexed_ims.setdefault(int(m.group(1)), {})
            slot[m.group(2)] = val
            continue
        if m := _GOOGLE_CUSTOM_COL_RE.match(header):
            slot = indexed_customs.setdefault(int(m.group(1)), {})
            slot[m.group(2)] = val
            continue

        # 扁平电话列
        if header in {
            "phone", "mobile", "mobile phone", "business phone", "business phone 2",
            "home phone", "home phone 2", "work phone", "other phone", "primary phone",
            "tel", "telephone", "手机", "手机号", "手机号码", "移动电话", "电话",
            "联系电话", "办公电话", "工作电话", "家庭电话", "座机", "联系方式",
        }:
            if any(k in header for k in ("work", "business", "办公", "工作")):
                lbl = "工作"
            elif any(k in header for k in ("home", "家庭")):
                lbl = "家庭"
            else:
                lbl = "手机"
            for item in _split_multi_values(val):
                contacts.append(
                    {"kind": "phone", "value": item, "label": lbl, "primary": False}
                )
            continue

        # 扁平邮箱列
        if header in {
            "email", "e-mail", "e-mail address", "e-mail 2 address", "e-mail 3 address",
            "email address", "work email", "personal email", "home email",
            "邮箱", "电子邮箱", "电子邮件", "工作邮箱", "个人邮箱",
        }:
            lbl = "工作" if any(k in header for k in ("work", "工作")) else "邮箱"
            for item in _split_multi_values(val):
                contacts.append(
                    {"kind": "email", "value": item, "label": lbl, "primary": False}
                )
            continue

        # 微信 / QQ / 飞书列
        if header in {"wechat", "weixin", "微信", "微信号"}:
            for item in _split_multi_values(val):
                contacts.append(
                    {"kind": "wechat", "value": item, "label": "微信", "primary": False}
                )
            continue
        if header in {"qq", "qq号"}:
            for item in _split_multi_values(val):
                contacts.append(
                    {"kind": "qq", "value": item, "label": "QQ", "primary": False}
                )
            continue
        if header in {"feishu", "lark", "飞书"}:
            for item in _split_multi_values(val):
                contacts.append(
                    {"kind": "feishu", "value": item, "label": "飞书", "primary": False}
                )
            continue

        # 标签 / 分组
        if header in {
            "labels", "group membership", "categories", "tags", "tag", "标签", "分组", "分类",
        }:
            for chunk in _split_multi_values(val):
                for part in re.split(r"[,;，、]+", chunk):
                    if part.strip():
                        tags.append(part.strip())
            continue

        # 备注
        if header in {
            "notes", "note", "summary", "remark", "remarks", "memo", "备注", "说明", "简介",
        }:
            notes.append(val)
            continue

        cells.setdefault(header, val)

    def pick(*keys: str) -> str:
        """按顺序取第一个有值的列；都没有交回空串（空串即「这一项没填」）。"""
        for k in keys:
            if k in cells and cells[k]:
                return cells[k]
        return ""

    # 收集 Google 编号列
    for slot_id in sorted(indexed_phones):
        slot = indexed_phones[slot_id]
        raw_val = slot.get("value", "")
        raw_lbl = slot.get("label") or slot.get("type") or "手机"
        lbl = _TYPE_LABEL_MAP.get(raw_lbl.upper(), raw_lbl)
        for item in _split_multi_values(raw_val):
            contacts.append({"kind": "phone", "value": item, "label": lbl, "primary": slot_id == 1})

    for slot_id in sorted(indexed_emails):
        slot = indexed_emails[slot_id]
        raw_val = slot.get("value", "")
        raw_lbl = slot.get("label") or slot.get("type") or "邮箱"
        lbl = _TYPE_LABEL_MAP.get(raw_lbl.upper(), raw_lbl)
        for item in _split_multi_values(raw_val):
            contacts.append({"kind": "email", "value": item, "label": lbl, "primary": False})

    for slot_id in sorted(indexed_ims):
        slot = indexed_ims[slot_id]
        raw_val = slot.get("value", "")
        service = " ".join(
            filter(None, (slot.get("service"), slot.get("label"), slot.get("type")))
        )
        im_defaults = {"wechat": "微信", "qq": "QQ", "feishu": "飞书", "other": "社交"}
        for item in _split_multi_values(raw_val):
            kind, cleaned = _infer_im_kind(service, item)
            lbl = slot.get("label") or slot.get("service") or im_defaults[kind]
            contacts.append({"kind": kind, "value": cleaned, "label": lbl, "primary": False})

    city = pick("city", "business city", "home city", "城市", "常驻城市", "所在地")
    address = pick(
        "address", "business street", "home street", "地址", "联系地址", "办公地址", "公司地址"
    )
    for slot_id in sorted(indexed_addrs):
        slot = indexed_addrs[slot_id]
        if not city and slot.get("city"):
            city = slot["city"]
        if not address:
            addr_parts = (
                slot.get("country"),
                slot.get("region"),
                slot.get("city"),
                slot.get("street"),
            )
            formatted = slot.get("formatted") or " ".join(p for p in addr_parts if p)
            if formatted:
                address = formatted
    if address:
        extra["address"] = address

    website = pick("website", "web page", "url", "网址", "主页")
    if not website:
        for slot_id in sorted(indexed_webs):
            if indexed_webs[slot_id].get("value"):
                website = indexed_webs[slot_id]["value"]
                break
    if website:
        extra["website"] = website

    for slot_id in sorted(indexed_customs):
        slot = indexed_customs[slot_id]
        ck, cv = slot.get("label", "").strip(), slot.get("value", "").strip()
        if ck and cv:
            extra[ck] = cv

    # 姓名与别名
    full_name = pick("name", "full name", "display name", "姓名", "名字全称", "联系人")
    first = pick("first name", "given name", "名字", "名")
    middle = pick("middle name", "additional name")
    last = pick("last name", "family name", "姓氏", "姓")
    assembled = _assemble_name(last, first, middle)
    primary_name = full_name or assembled or pick("file as")

    nick = pick("nickname", "alias", "aliases", "昵称", "别名", "称呼")
    if nick:
        aliases.extend(p.strip() for p in re.split(r"[,;，、]+", nick) if p.strip())

    org = pick(
        "organization name", "organization 1 - name", "company", "organization",
        "公司", "单位", "组织", "工作单位",
    )
    dept = pick("organization department", "organization 1 - department", "department", "部门")
    title = pick(
        "organization title", "organization 1 - title", "job title", "title",
        "职位", "职务", "头衔",
    )
    gender = _parse_gender(pick("gender", "sex", "性别"))

    birth: dict[str, Any] | None = None
    raw_bday = pick("birthday", "birth", "bday", "生日", "出生日期")
    if raw_bday:
        parsed_birth, warn = _parse_birth(raw_bday)
        if parsed_birth is not None:
            birth = parsed_birth
        elif warn:
            warnings.append(f"第 {row_index} 行：{warn}")

    return _finalize_profile(
        {
            "name": primary_name,
            "aliases": aliases,
            "gender": gender,
            "birth": birth,
            "organization": org,
            "department": dept,
            "title": title,
            "city": city,
            "contacts": contacts,
            "tags": tags,
            "summary": "\n".join(notes),
            "extra": extra,
        },
        warnings,
    )


def parse_csv(text: str) -> ParsedFileResult:
    """解析 Google Contacts / Outlook / 通用中英文 CSV 文件。"""
    delimiter = _detect_csv_delimiter(text)
    reader = csv.reader(io.StringIO(text), delimiter=delimiter)
    rows = [row for row in reader if any(cell.strip() for cell in row)]
    if len(rows) < 2:
        raise InvalidRequestError("CSV 文件至少需要包含表头和一条联系人数据")
    headers = [_norm_header(cell) for cell in rows[0]]
    if not any(headers):
        raise InvalidRequestError("CSV 表头为空，无法解析联系人")
    data_rows = rows[1:]
    if len(data_rows) > MAX_IMPORT_ITEMS:
        raise InvalidRequestError(
            f"单次最多导入 {MAX_IMPORT_ITEMS} 位联系人，"
            f"当前文件包含 {len(data_rows)} 行，请分批导入"
        )

    items: list[ParsedContact] = []
    warnings: list[str] = []
    skipped = 0
    for idx, row in enumerate(data_rows, start=2):
        parsed = _parse_csv_row(headers, row, idx)
        if parsed is None:
            skipped += 1
            warnings.append(f"第 {idx} 行缺少姓名与联系方式，已跳过")
        else:
            items.append(parsed)
            warnings.extend(parsed.warnings)
    return ParsedFileResult(
        fmt="csv",
        total_rows=len(data_rows),
        skipped_count=skipped,
        items=items,
        warnings=warnings[:50],
    )
