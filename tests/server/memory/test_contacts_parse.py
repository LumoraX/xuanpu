"""通讯录纯解析函数（domain/contacts_parse.py）的测试：vCard 与 Google CSV 各解析出预期 profile。"""

from __future__ import annotations

from server.contexts.memory.domain import contacts_parse
from server.contexts.memory.domain.contacts_parse import (
    ParsedFileResult,
    parse_contacts_file,
)
from server.contexts.memory.people import importer

_VCARD = "\r\n".join([
    "BEGIN:VCARD",
    "VERSION:3.0",
    "FN:张三",
    "N:张;三;;;",
    "ORG:星河科技;研发部",
    "TITLE:技术总监",
    "TEL;TYPE=CELL,PREF:138-0013-8000",
    "TEL;TYPE=WORK:010-88886666",
    "EMAIL;TYPE=INTERNET,WORK:zhangsan@example.com",
    "END:VCARD",
    "",
])

_GOOGLE_CSV = (
    "Name,Given Name,Family Name,Organization 1 - Name,Organization 1 - Title,"
    "Phone 1 - Type,Phone 1 - Value,Phone 2 - Type,Phone 2 - Value,"
    "E-mail 1 - Type,E-mail 1 - Value,Labels\n"
    "李四,四,李,云帆贸易,采购经理,Mobile,+86 139 0013 9000,Work,021-66668888,"
    "Work,lisi@example.com,* myContacts ::: 客户\n"
)


def _single(result: ParsedFileResult) -> dict[str, object]:
    """取出唯一一条解析结果的 profile。"""
    assert result.skipped_count == 0
    assert len(result.items) == 1
    return result.items[0].profile


def test_vcard_parses_name_phones_email_org_title() -> None:
    """含中文名、两个电话、一个邮箱、公司、职务的 vCard 解析出预期 profile。"""
    result = parse_contacts_file(_VCARD.encode("utf-8"), filename="contacts.vcf")
    assert result.fmt == "vcf"
    assert result.total_rows == 1
    profile = _single(result)
    assert profile["name"] == "张三"
    assert profile["organization"] == "星河科技"
    assert profile["department"] == "研发部"
    assert profile["title"] == "技术总监"
    assert profile["contacts"] == [
        {"kind": "phone", "value": "138-0013-8000", "label": "手机", "primary": True},
        {"kind": "phone", "value": "010-88886666", "label": "工作", "primary": False},
        {"kind": "email", "value": "zhangsan@example.com", "label": "工作", "primary": False},
    ]


def test_google_csv_parses_expected_profile() -> None:
    """Google 通讯录导出的 CSV 解析出预期 profile，系统标签被过滤。"""
    result = parse_contacts_file(_GOOGLE_CSV.encode("utf-8"), filename="google.csv")
    assert result.fmt == "csv"
    assert result.total_rows == 1
    profile = _single(result)
    assert profile["name"] == "李四"
    assert profile["organization"] == "云帆贸易"
    assert profile["title"] == "采购经理"
    assert profile["tags"] == ["客户"]
    assert profile["contacts"] == [
        {"kind": "phone", "value": "+86 139 0013 9000", "label": "手机", "primary": True},
        {"kind": "phone", "value": "021-66668888", "label": "工作", "primary": False},
        {"kind": "email", "value": "lisi@example.com", "label": "工作", "primary": False},
    ]


def test_importer_reexports_parse_names() -> None:
    """旧模块 people/importer.py 仍以原名导出解析函数与常量，指向同一对象。"""
    for name in (
        "MAX_IMPORT_BYTES",
        "MAX_IMPORT_ITEMS",
        "ParsedContact",
        "ParsedFileResult",
        "decode_import_bytes",
        "detect_import_format",
        "parse_vcard",
        "parse_csv",
        "parse_contacts_file",
        "contact_match_keys",
        "_TYPE_LABEL_MAP",
        "_assemble_name",
        "_finalize_profile",
        "_infer_im_kind",
        "_parse_gender",
    ):
        assert getattr(importer, name) is getattr(contacts_parse, name)
