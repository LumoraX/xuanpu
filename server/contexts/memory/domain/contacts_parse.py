"""通讯录文件纯解析入口：解码字节、识别 vCard / CSV 格式并解析为标准 PersonProfile 列表。

从 `people/importer.py` 原样搬来，不改解析行为；只依赖标准库、`people/models.py` 的纯模型与
内核错误类型，不 import `people/rules.py`、`people/service.py` 与任何存储。代码按格式拆在
`contacts_fields.py`（公共部分）、`contacts_vcard.py`、`contacts_csv.py`，本模块把对外用到的
名字统一导出（含旧 `people/` 代码仍在用的几个私有辅助），调用方只 import 本模块。
"""

from __future__ import annotations

from server.contexts.memory.domain.contacts_csv import parse_csv as parse_csv
from server.contexts.memory.domain.contacts_fields import _TYPE_LABEL_MAP as _TYPE_LABEL_MAP
from server.contexts.memory.domain.contacts_fields import MAX_IMPORT_BYTES as MAX_IMPORT_BYTES
from server.contexts.memory.domain.contacts_fields import MAX_IMPORT_ITEMS as MAX_IMPORT_ITEMS
from server.contexts.memory.domain.contacts_fields import ImportFormat as ImportFormat
from server.contexts.memory.domain.contacts_fields import ParsedContact as ParsedContact
from server.contexts.memory.domain.contacts_fields import ParsedFileResult as ParsedFileResult
from server.contexts.memory.domain.contacts_fields import ResolvedFormat as ResolvedFormat
from server.contexts.memory.domain.contacts_fields import _assemble_name as _assemble_name
from server.contexts.memory.domain.contacts_fields import (
    _finalize_profile as _finalize_profile,
)
from server.contexts.memory.domain.contacts_fields import _infer_im_kind as _infer_im_kind
from server.contexts.memory.domain.contacts_fields import _parse_gender as _parse_gender
from server.contexts.memory.domain.contacts_fields import (
    contact_match_keys as contact_match_keys,
)
from server.contexts.memory.domain.contacts_vcard import parse_vcard as parse_vcard
from server.kernel.errors import InvalidRequestError

_BINARY_SIGNATURES = (
    b"PK\x03\x04",  # zip / xlsx / docx
    b"%PDF-",
    b"\x89PNG\r\n\x1a\n",
    b"\xff\xd8\xff",
    b"GIF87a",
    b"GIF89a",
    b"RIFF",
    b"\x1f\x8b",  # gzip
)


def decode_import_bytes(data: bytes) -> str:
    """按常见编码顺序安全解码导入文本，拒绝空文件与二进制文件。"""
    if not data:
        raise InvalidRequestError("导入文件为空")
    if len(data) > MAX_IMPORT_BYTES:
        raise InvalidRequestError("导入文件不能超过 5 MiB")
    for sig in _BINARY_SIGNATURES:
        if data.startswith(sig):
            raise InvalidRequestError("仅支持 .vcf（vCard）或 .csv 文本格式通讯录文件")
    if data.startswith((b"\xff\xfe", b"\xfe\xff")):
        try:
            return data.decode("utf-16")
        except UnicodeDecodeError as exc:
            raise InvalidRequestError("UTF-16 编码解析失败，请重新导出文件") from exc
    if data.startswith(b"\xef\xbb\xbf"):
        try:
            return data.decode("utf-8-sig")
        except UnicodeDecodeError as exc:
            raise InvalidRequestError("UTF-8 文件包含非法字节，请检查导出文件") from exc
    for enc in ("utf-8", "gb18030"):
        try:
            return data.decode(enc)
        except UnicodeDecodeError:
            continue
    raise InvalidRequestError("文件编码无法识别，请使用 UTF-8 或 GB18030 编码的 .vcf / .csv 文件")


def detect_import_format(
    text: str, filename: str = "", fmt: ImportFormat = "auto"
) -> ResolvedFormat:
    """结合显式参数、文件名后缀与内容特征判定 vcf 或 csv。"""
    if fmt == "vcf":
        return "vcf"
    if fmt == "csv":
        return "csv"
    head_lines = [line.strip().upper() for line in text.splitlines()[:20] if line.strip()]
    if any(line == "BEGIN:VCARD" for line in head_lines):
        return "vcf"
    lower_name = filename.strip().lower()
    if lower_name.endswith((".vcf", ".vcard")):
        return "vcf"
    if lower_name.endswith((".csv", ".tsv")):
        return "csv"
    if len(head_lines) >= 2 and any(sep in head_lines[0] for sep in (",", "\t", ";")):
        return "csv"
    raise InvalidRequestError("无法识别文件格式，请上传 .vcf（vCard）或 .csv 文件")


def parse_contacts_file(
    data: bytes, *, filename: str = "", fmt: ImportFormat = "auto"
) -> ParsedFileResult:
    """统一入口：解码字节、识别格式并解析为标准 PersonProfile 列表。"""
    text = decode_import_bytes(data)
    resolved = detect_import_format(text, filename=filename, fmt=fmt)
    if resolved == "vcf":
        return parse_vcard(text)
    return parse_csv(text)
