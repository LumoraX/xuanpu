"""分享对话的导入格式：样例能过 schema；目录里第一版没有数据。"""

from __future__ import annotations

import json
from pathlib import Path

import jsonschema
import pytest

EVALS = Path(__file__).resolve().parents[2] / "evals"
SCHEMA = json.loads((EVALS / "shared.schema.json").read_text(encoding="utf-8"))

EXAMPLE = {
    "format": "xuanpu.shared-conversation/1",
    "grant": {"grant_id": "shr_1", "owner_id": "own_x", "granted_at": "2026-12-02T09:00:00+08:00",
              "scope": ["conversation"], "purpose": "evaluation"},
    "messages": [{"role": "owner", "text": "明早九点跟老张对一下预算", "at": "2026-12-02T07:30:00+08:00"},
                 {"role": "butler", "text": "排好了。", "at": "2026-12-02T07:30:03+08:00",
                  "cards": ["result"]}],
}


def test_shared_schema_example_valid() -> None:
    """合格的样例通过。"""
    jsonschema.validate(EXAMPLE, SCHEMA)


def test_shared_schema_requires_grant() -> None:
    """没有分享凭据：不收。"""
    bad = {k: v for k, v in EXAMPLE.items() if k != "grant"}
    with pytest.raises(jsonschema.ValidationError):
        jsonschema.validate(bad, SCHEMA)


def test_shared_schema_rejects_extra_fields() -> None:
    """凭据与消息里不收多余字段（防止夹带没分享的内容）。"""
    bad = json.loads(json.dumps(EXAMPLE))
    bad["messages"][0]["raw_email"] = "..."
    with pytest.raises(jsonschema.ValidationError):
        jsonschema.validate(bad, SCHEMA)


def test_shared_dir_has_no_data() -> None:
    """第一版没有分享入口，目录里只有说明文件。"""
    assert sorted(p.name for p in (EVALS / "shared").iterdir()) == ["README.md"]
