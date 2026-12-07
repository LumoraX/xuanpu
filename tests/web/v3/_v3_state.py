"""第三版假服务的内存状态与辅助工具（供 ``mock_v3.py`` 复用）。"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any

from tests.web.v1._mock_state import MockError, MockState, mock_of

if TYPE_CHECKING:
    from starlette.requests import Request

FIXTURES = Path(__file__).with_name("fixtures")
ORG_OWNER_HEADER = "X-Xuanpu-Owner"
V3_STATE_KEY = "v3_mock_state"
MAX_ACTIVE_GOALS = 5

_PII_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}"), "EMAIL"),
    (re.compile(r"\b1[3-9]\d{9}\b"), "PHONE"),
    (re.compile(r"\bsk-[A-Za-z0-9_-]{8,}\b"), "SECRET"),
)


@dataclass
class V3State:
    """第三版假服务的内存状态：支持个人/组织双视角、市场/插件、隔间、进化与学习洞察。"""

    mode: str = "v3"
    is_admin: bool = True
    seq: int = 100
    managed_orgs: list[dict[str, str]] = field(default_factory=list)
    compartments: list[dict[str, Any]] = field(default_factory=list)
    seats: list[dict[str, Any]] = field(default_factory=list)
    goals: list[dict[str, Any]] = field(default_factory=list)
    assignments: list[dict[str, Any]] = field(default_factory=list)
    market_items: list[dict[str, Any]] = field(default_factory=list)
    installed_plugins: dict[str, dict[str, Any]] = field(default_factory=dict)
    ui_plugins: list[dict[str, Any]] = field(default_factory=list)
    proposals: dict[str, dict[str, Any]] = field(default_factory=dict)
    share_previews: dict[str, dict[str, Any]] = field(default_factory=dict)
    insights: dict[str, Any] = field(default_factory=dict)
    v3_decisions: dict[str, dict[str, Any]] = field(default_factory=dict)
    seen_owner_headers: list[str | None] = field(default_factory=list)

    def next_id(self, prefix: str) -> str:
        """生成单调递增的假对象标识。"""
        self.seq += 1
        return f"{prefix}_{self.seq}"


def build_v3_state(*, mode: str = "v3", is_admin: bool = True) -> V3State:
    """构造带默认演示数据的第三版内存状态。"""
    st = V3State(mode=mode, is_admin=is_admin)
    if is_admin:
        st.managed_orgs = [
            {"org_owner_id": "own_org_xinghe", "display_name": "星河工作室", "binding_id": "bnd_adm_01"},
        ]
    st.compartments = [
        {
            "realm_id": "rlm_xinghe",
            "display_name": "星河工作室",
            "kind": "organization",
            "binding_id": "bnd_mem_01",
            "org_owner_id": "own_org_xinghe",
            "state": "active",
            "opened_at": "2026-12-01T08:00:00Z",
        },
    ]
    st.seats = [
        {
            "seat_id": "seat_contract",
            "name": "合同初审",
            "responsibility": "复核外部合作合同与 SLA 条款",
            "sla_hours": 24,
            "permissions": ["organization.dispatch_seat"],
            "holder_kind": "member",
            "member_binding_id": "bnd_mem_01",
            "artisan_id": None,
            "is_approver": False,
        },
        {
            "seat_id": "seat_finance",
            "name": "费用审批",
            "responsibility": "审核组织工具与采购预算",
            "sla_hours": 48,
            "permissions": ["organization.approve"],
            "holder_kind": "assisted",
            "member_binding_id": "bnd_adm_01",
            "artisan_id": "artisan-report",
            "is_approver": True,
        },
    ]
    st.goals = [
        {
            "goal_id": "goal_01",
            "title": "第四季度交付客户版本",
            "why": "确保试点团队按期完成上线验收",
            "deadline": "2026-12-31",
            "responsible_seat_id": "seat_contract",
            "criteria": "零阻断缺陷通过验收",
            "priority": 1,
            "state": "active",
        },
    ]
    st.assignments = [
        {
            "assignment_id": "asg_v3_01",
            "seat_id": "seat_contract",
            "commission_id": None,
            "brief": "复核第四季度云服务采购合同的 SLA 条款",
            "state": "dispatched",
            "due_at": "2026-12-10T10:00:00Z",
        },
    ]
    st.market_items = [
        {
            "plugin_id": "official.notion.sync",
            "version": "1.2.0",
            "kind": "connection",
            "isolation": "process",
            "display_name": {"zh-CN": "Notion 同步连接", "en": "Notion Sync"},
            "summary": {"zh-CN": "双向同步个人文档与待办", "en": "Sync personal notes and tasks"},
            "permissions": {"network": ["api.notion.com"], "memory_write": ["observation"], "effects": []},
            "eval_score": 0.94,
            "signed_by_official": True,
            "download_url": "https://market.lumorax.ai/pkgs/official.notion.sync-1.2.0.zip",
            "archive_sha256": "a" * 64,
        },
        {
            "plugin_id": "com.demo.zen",
            "version": "1.0.0",
            "kind": "skin",
            "isolation": "frontend",
            "display_name": {"zh-CN": "竹影庭院皮肤", "en": "Zen Bamboo Skin"},
            "summary": {"zh-CN": "在沙盒 iframe 里运行的静态庭院皮肤", "en": "Sandboxed iframe stage skin"},
            "permissions": {"network": [], "memory_write": [], "effects": []},
            "eval_score": 0.98,
            "signed_by_official": True,
            "download_url": "https://market.lumorax.ai/pkgs/com.demo.zen-1.0.0.zip",
            "archive_sha256": "b" * 64,
        },
    ]
    st.installed_plugins = {
        "official.search.basic": {
            "plugin_id": "official.search.basic",
            "version": "2.1.0",
            "kind": "connection",
            "isolation": "process",
            "enabled": True,
            "source": "official_market",
            "granted_permissions": {"network": ["search.lumorax.ai"], "memory_write": [], "effects": []},
            "installed_at": "2026-12-01T08:00:00Z",
            "previous_version": "2.0.0",
        },
        "owner.skill.weekly_digest": {
            "plugin_id": "owner.skill.weekly_digest",
            "version": "0.2.0",
            "kind": "skill",
            "isolation": "data",
            "enabled": True,
            "source": "owner_forged",
            "granted_permissions": {"network": [], "memory_write": [], "effects": []},
            "installed_at": "2026-12-06T08:00:00Z",
            "previous_version": "0.1.0",
        },
    }
    st.ui_plugins = [
        {
            "plugin_id": "com.demo.zen",
            "title": "竹影庭院",
            "slot": "stage-skin",
            "mode": "sandbox_iframe",
            "version": "1.0.0",
            "entry_url": "/v2/plugins/ui/com.demo.zen/assets/index.html",
            "bridge_permissions": ["stage.observe"],
        },
    ]
    st.proposals = {
        "prp_v3_01": {
            "proposal_id": "prp_v3_01",
            "plugin_id": "owner.skill.weekly_digest",
            "version": "0.2.0",
            "kind": "skill",
            "title": "周五例会纪要自动汇总",
            "why_repeated": "近两周连续 4 次把散落纪要按同一模板整理发给固定对象",
            "state": "pending_owner",
            "previous_version": "0.1.0",
        },
    }
    st.insights = {
        "preferences": [
            {"assertion_id": "asr_learn_1", "kind": "preference", "summary": "周报摘要控制在三条以内，先写结论"},
        ],
        "counts": {"repeated_instructions": 3, "dismissed_reminders": 1},
    }
    st.v3_decisions = {
        "dec_v3_cross_1": {"state": "waiting"},
        "dec_v3_appr_1": {"state": "waiting"},
    }
    return st


def v3_of(request: Request) -> V3State:
    """从请求关联的 MockState 取出第三版状态。"""
    state: Any = mock_of(request)
    v3: V3State | None = getattr(state, V3_STATE_KEY, None)
    if v3 is None:
        raise MockError(404, "not_found", "v3 state not installed")
    return v3


def require_v3(request: Request) -> V3State:
    """确认第三版已启用，否则抛 404 not_found。"""
    v3 = v3_of(request)
    if v3.mode != "v3":
        raise MockError(404, "not_found", "v3 is disabled")
    return v3


def active_org_of(request: Request, v3: V3State) -> dict[str, str] | None:
    """解析 X-Xuanpu-Owner 请求头；非管理员抛 403 not_org_admin。"""
    raw = (request.headers.get(ORG_OWNER_HEADER) or "").strip()
    v3.seen_owner_headers.append(raw or None)
    if not raw:
        return None
    for org in v3.managed_orgs:
        if org["org_owner_id"] == raw:
            return org
    raise MockError(403, "not_org_admin", "not the administrator of this organization")


def require_org_scope(request: Request) -> tuple[V3State, dict[str, str]]:
    """要求请求处于组织管理员作用域下。"""
    v3 = require_v3(request)
    org = active_org_of(request, v3)
    if org is None:
        raise MockError(400, "invalid_request", "organization scope required")
    return v3, org


def redact_text(raw: str) -> tuple[str, int]:
    """对文本中的邮箱、手机号、密钥和示例人名做确定性脱敏。"""
    count = 0
    text = raw
    for pattern, tag in _PII_PATTERNS:
        idx = 0

        def _repl(_m: re.Match[str], t: str = tag) -> str:
            nonlocal count, idx
            count += 1
            idx += 1
            return f"[{t}]" if t == "SECRET" else f"[{t}_{idx}]"

        text = pattern.sub(_repl, text)
    for name in ("张三", "李四", "陈总", "Alice"):
        if name in text:
            count += 1
            text = text.replace(name, "[PERSON_1]")
    return text, count


def seed_v3_cards(state: MockState) -> None:
    """在演示对话末尾种入四张第三版卡片消息，便于真浏览器走查。"""
    cards = json.loads((FIXTURES / "cards.json").read_text(encoding="utf-8"))
    seeds = [
        ("m-v3-cross", [cards["cross_waiting"]], "2026-12-08T08:01:00Z"),
        ("m-v3-org", [cards["org_assignment"]], "2026-12-08T08:02:00Z"),
        ("m-v3-risk", [cards["market_risk_pending"]], "2026-12-08T08:03:00Z"),
        ("m-v3-skill", [cards["skill_proposal_pending"]], "2026-12-08T08:04:00Z"),
    ]
    for msg_id, card_list, at in seeds:
        state.messages.append({
            "id": msg_id,
            "role": "butler",
            "text": "",
            "at": at,
            "attachments": [],
            "commission_ids": [],
            "cards": card_list,
        })
