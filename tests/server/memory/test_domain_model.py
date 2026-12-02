"""领域模型的测试：body 互转往返、对外值、时间戳、名字规范化、包的依赖、公开协议的加法。"""

from __future__ import annotations

import ast
import json
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path

import pytest

from server.contexts.memory.api import AssertionDraft, MemoryApi, SubjectRef
from server.contexts.memory.domain.errors import (
    AmbiguousSubject,
    MemoryLimitReached,
    UnknownPredicate,
)
from server.contexts.memory.domain.model import (
    MAX_PENDING_VALUE,
    MAX_VALUE,
    SELF_ID,
    AssertionRecord,
    EntityRecord,
    Revision,
    assertion_body,
    assertion_from,
    entity_body,
    entity_from,
    history_to_api,
    revision_body,
    revision_from,
    stamp,
    to_api,
    to_api_entity,
    unstamp,
)
from server.contexts.memory.domain.names import bigram_score, normalize
from server.kernel.errors import ConflictError, InvalidRequestError
from server.kernel.gate.ports import EffectClass
from server.kernel.scope import OWNER_LABEL, Compartment, Label
from tests.fakes.memory import FakeMemory
from tests.fakes.scope import scope_for

T0 = datetime(2026, 12, 1, 8, 30, 15, 123456, tzinfo=UTC)
PRIVATE = Label(Compartment.private(), "owner", "private")
DOMAIN = Path(__file__).resolve().parents[3] / "server" / "contexts" / "memory" / "domain"


def revision(**kw: object) -> Revision:
    """造一次修订：缺省带齐所有可选字段。"""
    args: dict[str, object] = {
        "id": "rev_1", "assertion_id": "asr_1", "subject_id": SELF_ID, "predicate": "prefers",
        "value": "喜欢茶", "provenance": "owner_said", "source_kind": "conversation",
        "source_ref": "form:dec_1", "confidence": 0.8, "valid_from": T0,
        "valid_to": T0 + timedelta(days=3), "recorded_at": T0,
        "applies_to": EffectClass.OWNER_DOMAIN, "label": PRIVATE}
    args.update(kw)
    return Revision(**args)  # type: ignore[arg-type]


def assertion(rev: Revision | None = None, **kw: object) -> AssertionRecord:
    """造一条断言。"""
    args: dict[str, object] = {"id": "asr_1", "state": "active", "current": rev or revision(),
                               "is_preference": True, "undo_ids": ("und_1", "und_2"),
                               "batch_id": "imp_1", "created_at": T0 - timedelta(days=1)}
    args.update(kw)
    return AssertionRecord(**args)  # type: ignore[arg-type]


def entity(**kw: object) -> EntityRecord:
    """造一个实体：缺省带齐所有字段。"""
    args: dict[str, object] = {
        "id": "ent_01", "kind": "person", "name": "张三", "aliases": ("老张", "Zhang San"),
        "external_refs": ("google.contact:people/c1",), "matter_ref": None,
        "merged_into": "ent_02", "label": OWNER_LABEL, "created_at": T0,
        "undo_ids": ("und_1",), "merge_moves": ("asr_1", "asr_2"), "merged_aliases": ("张老三",)}
    args.update(kw)
    return EntityRecord(**args)  # type: ignore[arg-type]


def test_constants() -> None:
    """主人自己的实体 id 与值的上限。"""
    assert SELF_ID == "ent_self"
    assert (MAX_VALUE, MAX_PENDING_VALUE) == (2000, 500)


def test_entity_round_trip() -> None:
    """实体 body 能 JSON 序列化，读回相等；缺省字段也往返。"""
    for item in (entity(), entity(kind="matter", matter_ref="mat_1", merged_into=None,
                                  undo_ids=(), merge_moves=(), merged_aliases=())):
        body = entity_body(item)
        assert "label" not in body and "id" not in body
        back = entity_from(item.id, json.loads(json.dumps(body)), item.label)
        assert back == item


def test_revision_round_trip() -> None:
    """修订 body 往返相等，含空的可选字段。"""
    for rev in (revision(), revision(valid_from=None, valid_to=None, applies_to=None,
                                     source_ref=None, predicate="title", subject_id="ent_1")):
        body = json.loads(json.dumps(revision_body(rev)))
        assert revision_from(rev.id, body, rev.label) == rev


def test_assertion_round_trip_and_top_fields() -> None:
    """断言 body 顶层带查询用的字段，current 是带 id 的完整修订；往返相等。"""
    item = assertion()
    body = json.loads(json.dumps(assertion_body(item)))
    assert body["state"] == "active" and body["subject_id"] == SELF_ID
    assert body["predicate"] == "prefers" and body["provenance"] == "owner_said"
    assert body["rank"] == 0 and body["is_preference"] is True
    assert body["batch_id"] == "imp_1" and body["undo_ids"] == ["und_1", "und_2"]
    assert body["current"]["id"] == "rev_1"
    assert body["current"]["recorded_at"] == "2026-12-01T08:30:15.123456+00:00"
    assert assertion_from(item.id, body, PRIVATE) == item
    pending = assertion(revision(provenance="pending", applies_to=None), state="retracted",
                        batch_id=None, undo_ids=())
    body = json.loads(json.dumps(assertion_body(pending)))
    assert body["rank"] == 2
    assert assertion_from(pending.id, body, PRIVATE) == pending


def test_from_rejects_bad_data() -> None:
    """存着的数据不合形状（种类、状态、出处、缺字段）就抛，不悄悄补默认值。"""
    body = entity_body(entity())
    with pytest.raises(ValueError):
        entity_from("ent_01", {**body, "kind": "robot"}, OWNER_LABEL)
    abody = assertion_body(assertion())
    with pytest.raises(ValueError):
        assertion_from("asr_1", {**abody, "state": "corrected"}, PRIVATE)
    with pytest.raises(ValueError):
        revision_from("rev_1", {**revision_body(revision()), "provenance": "rumor"}, PRIVATE)
    with pytest.raises(ValueError):
        revision_from("rev_1", {**revision_body(revision()), "source_kind": "email"}, PRIVATE)
    broken = revision_body(revision())
    del broken["value"]
    with pytest.raises(KeyError):
        revision_from("rev_1", broken, PRIVATE)


def test_to_api() -> None:
    """对外的断言：主语是实体 id、状态照文档、修订号是当前修订。"""
    item = assertion()
    out = to_api(item)
    assert (out.id, out.revision_id, out.state, out.subject) == ("asr_1", "rev_1", "active",
                                                                 SELF_ID)
    assert (out.predicate, out.value, out.provenance) == ("prefers", "喜欢茶", "owner_said")
    assert (out.source_kind, out.source_ref, out.label) == ("conversation", "form:dec_1", PRIVATE)
    assert (out.confidence, out.recorded_at, out.applies_to) == (0.8, T0, EffectClass.OWNER_DOMAIN)
    assert (out.valid_from, out.valid_to) == (T0, T0 + timedelta(days=3))
    assert to_api(assertion(state="retracted")).state == "retracted"


def test_history_to_api() -> None:
    """旧修订对外：id 是断言 id、修订号是那次修订、状态 corrected、值是旧值。"""
    old = revision(id="rev_0", value="喜欢咖啡", recorded_at=T0 - timedelta(hours=1))
    out = history_to_api(assertion(), old)
    assert (out.id, out.revision_id, out.state, out.value) == ("asr_1", "rev_0", "corrected",
                                                               "喜欢咖啡")
    assert out.recorded_at == T0 - timedelta(hours=1)


def test_to_api_entity() -> None:
    """对外的实体只带 id、种类、名字、别名、标签。"""
    out = to_api_entity(entity())
    assert (out.id, out.kind, out.name, out.aliases, out.label) == (
        "ent_01", "person", "张三", ("老张", "Zhang San"), OWNER_LABEL)


def test_stamp() -> None:
    """带时区的时间统一成 UTC 微秒串，读回相等；不带时区的两头都抛 ValueError。"""
    east8 = datetime(2026, 12, 1, 16, 30, 15, 123456, tzinfo=timezone(timedelta(hours=8)))
    assert stamp(east8) == "2026-12-01T08:30:15.123456+00:00"
    assert unstamp(stamp(east8)) == east8
    with pytest.raises(ValueError):
        stamp(datetime(2026, 12, 1))  # noqa: DTZ001
    with pytest.raises(ValueError):
        unstamp("2026-12-01T08:30:15")


def test_normalize() -> None:
    """名字规范化：全角转半角、不分大小写、去首尾空白、内部空白压成一个。"""
    assert normalize("  Ｚｈａｎｇ　 San ") == "zhang san"
    assert normalize("老张") == "老张"
    assert normalize("ZHANG\tSAN") == normalize("zhang san")


def test_bigram_score() -> None:
    """中文二元组兜底打分：相同为 1，无交集为 0，部分重合在中间。"""
    assert bigram_score("老张", "老张") == pytest.approx(1.0)
    assert bigram_score("老张", "李四") == 0.0
    assert 0.0 < bigram_score("张三丰", "张三") < 1.0
    assert bigram_score("", "老张") == 0.0


def test_domain_errors() -> None:
    """领域异常的父类与错误码。"""
    assert issubclass(UnknownPredicate, InvalidRequestError)
    assert UnknownPredicate.code == "unknown_predicate"
    assert issubclass(AmbiguousSubject, InvalidRequestError)
    assert AmbiguousSubject.code == "ambiguous_subject"
    assert issubclass(MemoryLimitReached, ConflictError)
    assert MemoryLimitReached.code == "memory_limit"


FORBIDDEN = {"asyncpg", "aiosqlite", "httpx", "fastapi", "starlette", "sqlite3", "socket",
             "subprocess"}


def test_domain_imports_no_io() -> None:
    """domain 包不直接 import IO 库、存储、应用层与适配层。"""
    for path in DOMAIN.glob("*.py"):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                names = [alias.name for alias in node.names]
            elif isinstance(node, ast.ImportFrom):
                names = [node.module or ""]
            else:
                continue
            for name in names:
                assert name.split(".")[0] not in FORBIDDEN, (path.name, name)
                assert not name.startswith("server.kernel.storage"), (path.name, name)
                assert not name.startswith(("server.contexts.memory.adapters",
                                            "server.contexts.memory.application")), name


async def test_fake_find_include_inactive() -> None:
    """假实现的 find：缺省只给 active；include_inactive 为真时连同被改掉的一起给。"""
    mem: MemoryApi = FakeMemory(clock=lambda: T0)
    scope = scope_for("own_a")
    first = await mem.record(scope, AssertionDraft(SubjectRef("self", "我"), "prefers", "喜欢茶",
                                                   "owner_said", "conversation", None,
                                                   OWNER_LABEL))
    new = await mem.correct(scope, first.id, "喜欢咖啡")
    assert [a.value for a in await mem.find(scope)] == ["喜欢咖啡"]
    every = await mem.find(scope, include_inactive=True)
    assert sorted((a.value, a.state) for a in every) == [("喜欢咖啡", "active"),
                                                        ("喜欢茶", "corrected")]
    assert new.id in {a.id for a in every}
