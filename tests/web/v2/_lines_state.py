"""第二版假路由的内存状态（N8 T9）：拟稿、授权、查证、会诊、关系版图、久不回与判定的五个新键。

只给 ``mock_lines.py`` 与它的测试用；夹具读 ``tests/web/v2/fixtures/``，每次 ``create_app`` 一份新副本。
"""

from __future__ import annotations

import copy
import json
from dataclasses import dataclass, field
from datetime import UTC
from pathlib import Path
from typing import TYPE_CHECKING, Any, cast

from tests.web.v1._mock_state import MockError, mock_of

if TYPE_CHECKING:
    from starlette.requests import Request

    from tests.web.v1._mock_state import MockState

FIXTURES = Path(__file__).with_name("fixtures")
LINES_KEY = "v2_lines"
"""第二版状态挂在 ``MockState.data`` 里的键。"""

WAIT_KEYS = ("wait_until", "on_silence", "basis", "draft_ref", "action")
"""第二版 ``/v2/decisions`` 每项多出的五个键。"""

SEED_AT = ("2026-12-01T08:50:00+08:00", "2026-12-01T08:51:00+08:00", "2026-12-01T08:52:00+08:00",
           "2026-12-01T08:53:00+08:00", "2026-12-01T08:54:00+08:00", "2026-12-01T08:55:00+08:00")
"""种子消息的时间：排在第一版夹具最后一条（08:45）之后、假时钟起点（09:00）之前。"""


def load(name: str) -> Any:
    """读一份第二版夹具（新副本）。"""
    return json.loads((FIXTURES / f"{name}.json").read_text(encoding="utf-8"))


@dataclass
class Lines:
    """第二版各线的内存状态。"""

    drafts: dict[str, dict[str, Any]]
    grants: dict[str, dict[str, Any]]
    uses: dict[str, list[dict[str, Any]]]
    inquiries: dict[str, dict[str, Any]]
    consults: dict[str, dict[str, Any]]
    relations: dict[str, Any]
    contradictions: list[dict[str, Any]]
    semantic: dict[str, Any]
    silence: dict[str, Any]
    watches: list[dict[str, Any]]
    extras: dict[str, dict[str, Any]]
    """判定号 → 五个新键；不在表里的判定五键都是 ``null``。"""
    commands: list[dict[str, Any]] = field(default_factory=list)
    """收到的第二版命令 ``{name, body, idempotency_key}``，给测试看。"""


def build_lines() -> Lines:
    """按夹具摆好第二版状态。"""
    decisions = load("decisions")["v2"]["decisions"]
    return Lines(
        drafts={d["id"]: d for d in load("drafts")["drafts"]},
        grants={g["id"]: g for g in load("grants")["grants"]},
        uses={"g2": load("grant-uses")["uses"]},
        inquiries={i["id"]: i for i in load("inquiries")["inquiries"]},
        consults=load("consults"),
        relations=load("relations"),
        contradictions=load("contradictions")["contradictions"],
        semantic=load("semantic")["vector_ready"],
        silence=load("silence-settings"),
        watches=load("silence-watches")["data"]["watches"],
        extras={d["decision_id"]: {k: d[k] for k in WAIT_KEYS} for d in decisions},
    )


def _assertion(template: dict[str, Any], assertion_id: str, subject: str, predicate: str,
               text: str, value: str, provenance: str) -> dict[str, Any]:
    """照第一版记忆夹具的形状造一条断言（查证结论与矛盾两边引用的断言号要真能改）。"""
    item = copy.deepcopy(template)
    item.update({"id": assertion_id, "subject": subject, "predicate": predicate,
                 "predicate_text": text, "value": value, "provenance": provenance,
                 "source_kind": "inquiry", "source_ref": None, "confidence": 0.6,
                 "recorded_at": "2026-12-01T00:40:00Z", "revision_id": f"rev-{assertion_id}",
                 "label": {"trust": "external", "sensitivity": "private"}})
    return item


def _seed_messages() -> list[dict[str, Any]]:
    """对话里能出现四种新卡的种子消息：拟稿与它的判定合成一张，授权两张，查证、会诊各一张。"""
    cards = load("cards")
    groups = (
        ("m-v2-draft", "拟好了，你看一眼再发。", [cards["draft_mail"], cards["decision_do"]]),
        ("m-v2-grant", "这条以后我照着办，你确认一下。", [cards["grant_proposed"]]),
        ("m-v2-grant-active", "这条长期授权在用。", [cards["grant_active"]]),
        ("m-v2-inquiry", "查到了，都还待核实。", [cards["inquiry_resolved"]]),
        ("m-v2-consult", "几位匠人看完了。", [cards["consult_concluded"]]),
        ("m-v2-wait", "这件等你定。", [cards["decision_nowait"]]),
    )
    return [{"id": mid, "role": "butler", "text": text, "at": at, "attachments": [],
             "commission_ids": [], "cards": group}
            for (mid, text, group), at in zip(groups, SEED_AT, strict=True)]


def install(state: MockState, lines: Lines) -> None:
    """把第二版的东西摆进第一版状态：表单、在等的判定、断言、种子消息。"""
    extra_forms = load("forms-v2.zh")["forms"]
    for name in ("forms.zh", "forms.en"):
        state.data[name]["forms"] = [*state.data[name]["forms"], *copy.deepcopy(extra_forms)]
    pending = state.data["queries"]["governance.pending_decisions"]["decisions"]
    for decision in load("decisions")["v1"]["decisions"]:
        pending.append(decision)
    template = state.data["memory"]["assertions"][0]
    state.data["memory"]["assertions"].extend([
        _assertion(template, "a1", "ent_wang", "works_at", "任职于", "某某资本合伙人", "pending"),
        _assertion(template, "a2", "ent_chen", "title", "职务", "合伙人", "owner_said"),
        _assertion(template, "a3", "ent_chen", "title", "职务", "副总裁", "pending"),
    ])
    state.messages.extend(_seed_messages())
    state.data[LINES_KEY] = lines


def lines_of(request: Request) -> Lines:
    """取挂在假服务状态上的第二版状态（先验会话：没登录 401）。"""
    state = mock_of(request)
    state.me(request)
    return cast("Lines", state.data[LINES_KEY])


def utc_now(state: MockState) -> str:
    """假时钟此刻，写成 ``…Z`` 的 UTC 秒级串（与视图里的时间同一写法）。"""
    return state.clock.now().astimezone(UTC).isoformat(timespec="seconds").replace("+00:00", "Z")


def limit_of(request: Request, default: int, top: int) -> int:
    """``limit`` 查询参数：1 到 top，缺省 default；不合法 400。"""
    raw = request.query_params.get("limit")
    if raw is None:
        return default
    if not raw.isdigit() or not 1 <= int(raw) <= top:
        raise MockError(400, "invalid_request", f"limit must be 1..{top}")
    return int(raw)


def choice_of(request: Request, name: str, allowed: tuple[str, ...], default: str) -> str:
    """枚举型查询参数；不在可选值里 400。"""
    value = request.query_params.get(name, default)
    if value not in allowed:
        raise MockError(400, "invalid_request", f"{name} must be one of {list(allowed)}")
    return value


def emit(state: MockState, request: Request, event_type: str, payload: dict[str, Any]) -> None:
    """以主人本人推一条事件（页面按它作废现时视图）。"""
    state.emit(event_type, payload, actor=("owner", state.me(request)["owner_id"]),
               commission_id=None, locale=state.locale(request))
