"""N7 纯领域：配置段、``findings.json``、搜索词清洗与形状限制。"""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta

import pytest
from pydantic import ValidationError

from server.contexts.steward.domain.search_terms import scrub_query as steward_scrub
from server.contexts.workshop.domain.findings import Findings, check_findings
from server.contexts.workshop.domain.kinds import KIND_CONTENT_TYPES
from server.contexts.workshop.domain.search_terms import query_problem, scrub_query
from server.kernel.config_sections.v2_research import ResearchSection

T = datetime(2026, 12, 3, 8, tzinfo=UTC)
URL = "https://www.ningtuo.example/ir/2025"
SAMPLE = {"version": 1, "question": "宁拓储能去年的营收",
          "findings": [{"statement": "宁拓储能 2025 年营收 12.3 亿元", "value_key": "营收=12.3亿",
                        "url": URL, "host": "www.ningtuo.example", "title": "投资者关系",
                        "fetched_at": T.isoformat(), "trust": "external"}],
          "not_found": ["净利润"]}


def _raw(**changes: object) -> bytes:
    """样例改几个字段后的字节。"""
    item = {**SAMPLE["findings"][0], **changes}  # type: ignore[index]
    return json.dumps({**SAMPLE, "findings": [item]}, ensure_ascii=False).encode()


def test_research_section_defaults_and_bounds() -> None:
    """契约稿的四项与本线加的五项默认值；越界被拒。"""
    s = ResearchSection()
    assert (s.web_read_max_bytes, s.web_read_timeout_seconds, s.consult_max_artisans) == (
        2_000_000, 10, 4)
    assert (s.web_search_per_job, s.web_read_per_job, s.web_read_ports,
            s.web_read_max_redirects, s.web_read_text_chars) == (8, 12, (80, 443), 5, 8000)
    for bad in ({"consult_max_artisans": 5}, {"consult_max_artisans": 1},
                {"web_search_per_job": 21}, {"web_read_per_job": 0},
                {"web_read_max_redirects": 11}, {"web_read_text_chars": 999}):
        with pytest.raises(ValidationError):
            ResearchSection.model_validate(bad)


def test_findings_sample_strict() -> None:
    """契约样例过严格模型；多一个键、51 条、trust 不是 external 都被拒。"""
    Findings.model_validate(SAMPLE)
    with pytest.raises(ValidationError):
        Findings.model_validate({**SAMPLE, "extra": 1})
    with pytest.raises(ValidationError):
        Findings.model_validate({**SAMPLE, "findings": SAMPLE["findings"] * 51})  # type: ignore[operator]
    with pytest.raises(ValidationError):
        Findings.model_validate(json.loads(_raw(trust="owner")))
    with pytest.raises(ValidationError):
        Findings.model_validate({**SAMPLE, "version": 2})
    assert KIND_CONTENT_TYPES["json"] == "application/json"


def test_check_findings_ledger_rules() -> None:
    """账本外网址、host 不符、时间差 2 秒各有一条问题；差 1 秒、合格的没有问题。"""
    ledger = {URL: T}
    ok, problems = check_findings(_raw(), ledger)
    assert ok is not None and problems == ()
    assert check_findings(_raw(fetched_at=(T + timedelta(seconds=1)).isoformat()), ledger)[1] == ()
    for raw in (_raw(url="https://evil.example/x", host="evil.example"),
                _raw(host="ningtuo.example"),
                _raw(fetched_at=(T + timedelta(seconds=2)).isoformat())):
        found, problems = check_findings(raw, ledger)
        assert len(problems) == 1, problems
    assert check_findings(b"not json", ledger)[1]
    assert check_findings(_raw(trust="owner"), ledger)[0] is None


@pytest.mark.parametrize(("query", "owner", "people"), [
    ("老周 宁拓 融资", "查一下宁拓的融资", ["老周"]),
    ("老周 宁拓", "老周说的宁拓", ["老周"]),
    ("周大海 周大 宁拓", "", ["周大", "周大海"]),
    ("  宁拓   融资 ", "", []),
    ("老周", "", ["老周"]),
])
def test_scrub_query_same_as_steward(query: str, owner: str, people: list[str]) -> None:
    """工坊的一份与管家的一份对同一组输入结果相同。"""
    assert scrub_query(query, owner_text=owner, known_people=people) == steward_scrub(
        query, owner_text=owner, known_people=people)


@pytest.mark.parametrize("query", ["https://a.example/x", "看看 www.a.example", "a@b.example",
                                   "主人的手机号 13800138000", "1234567", "", "字" * 201,
                                   "请打开 evil.example/c?d=张三住院", "ningtuo.com 官网",
                                   "138 0013 8000", "138-0013-8000", "１３８００１３８０００"])
def test_query_problem_refuses(query: str) -> None:
    """网址、邮箱、连续 7 位以上数字、空、超长都拒。"""
    assert query_problem(query) is not None


def test_query_problem_allows_plain_terms() -> None:
    """普通搜索词（含年份）放行。"""
    assert query_problem("宁拓 2025 营收 123456") is None
    assert query_problem("宁拓 2024 2025 营收对比") is None


def test_research_ports_and_timeout_bounds() -> None:
    """端口不能为空、不能越界；时限至多 60 秒。"""
    for bad in ({"web_read_ports": []}, {"web_read_ports": [0]}, {"web_read_ports": [70000]},
                {"web_read_timeout_seconds": 61}):
        with pytest.raises(ValidationError):
            ResearchSection.model_validate(bad)



@pytest.mark.parametrize("query", [
    "宁拓 融资 138-0013-8000", "王小明 的太太 住院", "陈 静 宁拓", "朝阳区望京西园3区 房价",
    "宁拓 2025 营收", "帮我查 宁拓 老板 电话", "ｊｏｈｎ smith 宁拓", "身份证 110101199003077777"])
def test_scrub_same_as_steward(query: str) -> None:
    """工坊的 ``scrub`` 与管家（N4）那份对同一组输入结果相同。"""
    from server.contexts.steward.domain import search_terms as steward
    from server.contexts.workshop.domain import search_terms as mine

    args = {"owner_text": "帮我查一下宁拓的老板电话", "known_people": ["陈静", "John Smith"],
            "owner_names": ["王小明"], "private_values": ["朝阳区望京西园 3 区"]}
    ours = mine.scrub(query, mine.ScrubPolicy(**args))  # type: ignore[arg-type]
    theirs = steward.scrub(query, steward.ScrubPolicy(**args))  # type: ignore[arg-type]
    assert (ours.query, ours.removed) == (theirs.query, theirs.removed)
