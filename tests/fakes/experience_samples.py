"""体验投影三种形状的合法与非法样本（L12 的假服务端与契约测试共用）。"""

from __future__ import annotations

from typing import Any

STAGE_EVENT_VALID: list[dict[str, Any]] = [
    {"actor": {"kind": "butler", "id": "butler-1"}, "action": "接下了委托",
     "commission_id": "c-1", "at": "2026-11-30T09:00:00Z",
     "event_ref": "evt-100", "waiting_for_owner": False},
    {"actor": {"kind": "system", "id": "scheduler"}, "action": "等你定夺",
     "commission_id": None, "at": "2026-11-30T09:05:00+08:00",
     "event_ref": "evt-101", "waiting_for_owner": True},
]
STAGE_EVENT_INVALID: list[dict[str, Any]] = [
    # 缺 event_ref：舞台不编造
    {"actor": {"kind": "butler", "id": "b"}, "action": "x", "commission_id": None,
     "at": "2026-11-30T09:00:00Z", "waiting_for_owner": False},
    # actor.kind 不在枚举里
    {"actor": {"kind": "alien", "id": "b"}, "action": "x", "commission_id": None,
     "at": "2026-11-30T09:00:00Z", "event_ref": "e", "waiting_for_owner": False},
    # at 不是合法的 date-time
    {"actor": {"kind": "butler", "id": "b"}, "action": "x", "commission_id": None,
     "at": "yesterday", "event_ref": "e", "waiting_for_owner": False},
]

_ITEM = {"id": "i-1", "kind": "todo", "title": "买牛奶", "ref": "todo:1"}
OVERVIEW_VALID: list[dict[str, Any]] = [
    {"today": [_ITEM], "waiting": [], "in_progress": [], "notifications": []},
    {"today": [], "waiting": [{**_ITEM, "due_at": "2026-12-01T00:00:00Z", "ref": None}],
     "in_progress": [], "notifications": [], "unavailable": ["notifications"]},
]
OVERVIEW_INVALID: list[dict[str, Any]] = [
    {"today": [], "waiting": [], "in_progress": []},
    {"today": [], "waiting": [], "in_progress": [], "notifications": [],
     "unavailable": ["weather"]},
    # due_at 不是合法的 date-time
    {"today": [{**_ITEM, "due_at": "tomorrow"}], "waiting": [], "in_progress": [],
     "notifications": []},
]

CONVERSATION_MESSAGE_VALID: list[dict[str, Any]] = [
    {"id": "m-1", "role": "owner", "text": "帮我订周五的会议室",
     "at": "2026-11-30T09:00:00Z",
     "attachments": [{"id": "f-1", "name": "a.pdf", "content_type": "application/pdf",
                      "size": 1024}],
     "commission_ids": [], "cards": []},
    {"id": "m-2", "role": "butler", "text": "办好了", "at": "2026-11-30T09:01:00Z",
     "attachments": [], "commission_ids": ["c-1"],
     "cards": [
         {"kind": "result", "title": "会议室", "artifact_ids": ["a-1"]},
         {"kind": "decision", "decision_id": "d-1", "summary": "是否确认预订"},
         {"kind": "concern", "summary": "时间冲突", "options": ["改到周六", "取消"]},
         {"kind": "undo", "undo_id": "u-1", "summary": "已发出邮件",
          "expires_at": "2026-11-30T09:11:00Z"},
     ]},
    # 第二版（契约稿第 6.3、10.3 节）：等我卡的四个可选键与四种新卡，第一版样例原样在前
    {"id": "m-6", "role": "butler", "text": "这几件等你看", "at": "2026-12-01T02:00:00Z",
     "attachments": [], "commission_ids": [],
     "cards": [
         {"kind": "decision", "decision_id": "d-2", "summary": "给老张回个信",
          "wait_until": "2026-12-02T02:00:00Z", "on_silence": "do", "basis": "grant",
          "draft_ref": "dr-1"},
         {"kind": "draft", "draft_id": "dr-1", "channel": "mail", "to": ["老张"],
          "subject": "晚到十分钟", "preview": "老张，我晚十分钟到", "sign_as": "owner",
          "decision_id": None},
         {"kind": "grant", "grant_id": "g-1", "state": "active", "summary": "老周约的会",
          "counterparty": ["老周"], "actions": ["回会议邀请"], "conditions": ["只在工作日"],
          "until": "2027-03-01T00:00:00Z", "reading": "grant"},
         {"kind": "inquiry", "inquiry_id": "q-1", "question": "这家店周日开不开",
          "state": "resolved", "findings": ["官网写周日 10 点开门"],
          "sources": [["官网", "https://example.com/hours"]], "agreeing_sources": 2},
         {"kind": "consult", "consult_id": "k-1", "question": "这份合同有没有坑",
          "artisan_ids": ["a-law", "a-fin"], "state": "running", "conclusion": None,
          "disagreements": []},
     ]},
    # 第三版（W4-0 契约稿第 9.1 节）：四种新卡，前面的样例原样不动
    {"id": "m-7", "role": "butler", "text": "这几件要你定", "at": "2026-12-07T02:00:00Z",
     "attachments": [], "commission_ids": [],
     "cards": [
         {"kind": "cross_compartment", "decision_id": "d-3", "summary": "把私人日程带进组织周报",
          "from_compartments": ["private"], "to_compartment": "realm:rlm_1", "state": "waiting"},
         {"kind": "org_item", "item_kind": "assignment", "ref_id": "asg_1", "org_name": "某组织",
          "seat_name": "报销审核", "summary": "审一笔差旅报销",
          "due_at": "2026-12-08T09:00:00Z", "state": "dispatched"},
         {"kind": "org_item", "item_kind": "invite", "ref_id": "inv_1", "org_name": "某组织",
          "seat_name": None, "summary": "邀请你加入", "due_at": None, "state": "pending"},
         {"kind": "market_risk", "install_token": "rt_1", "plugin_id": "example.search.web",
          "display_name": "网页搜索", "version": "1.0.0",
          "warnings": ["not_from_official_market", "requests_network:api.search.example.com"],
          "network_hosts": ["api.search.example.com"], "state": "pending"},
         {"kind": "skill_proposal", "proposal_id": "prp_1", "plugin_id": "own.skill.csv-compare",
          "capability_kind": "skill", "title": "CSV 对比表", "why_repeated": "两周里第三次",
          "tests_passed": 3, "eval_closure": 0.92, "previous_version": None,
          "state": "pending_owner"},
     ]},
]
CONVERSATION_MESSAGE_INVALID: list[dict[str, Any]] = [
    {"id": "m-3", "role": "system", "text": "x", "at": "2026-11-30T09:00:00Z",
     "attachments": [], "commission_ids": [], "cards": []},
    {"id": "m-4", "role": "butler", "text": "x", "at": "2026-11-30T09:00:00Z",
     "attachments": [], "commission_ids": [],
     "cards": [{"kind": "decision", "summary": "缺 decision_id"}]},
    # at 不是合法的 date-time
    {"id": "m-5", "role": "owner", "text": "x", "at": "yesterday",
     "attachments": [], "commission_ids": [], "cards": []},
]

# 卡片判别：每一条都应被拒
INVALID_CARDS: list[dict[str, Any]] = [
    {"kind": "decision", "decision_id": "d-1", "summary": "s", "artifact_ids": ["a"]},
    {"kind": "result", "title": "t", "artifact_ids": [], "decision_id": "d-1"},
    {"kind": "poll", "summary": "未知种类"},
    {"title": "t", "artifact_ids": []},
    # 第二版卡片：枚举、长度、必填
    {"kind": "draft", "draft_id": "dr-1", "channel": "fax", "to": ["老张"], "subject": None,
     "preview": "p", "sign_as": "owner", "decision_id": None},
    {"kind": "decision", "decision_id": "d-1", "summary": "s", "on_silence": "maybe"},
    {"kind": "grant", "grant_id": "g-1", "state": "active", "summary": "s", "counterparty": [],
     "actions": [], "conditions": [], "until": "2027-03-01T00:00:00Z", "reading": "x"},
    {"kind": "inquiry", "inquiry_id": "q-1", "question": "q", "state": "open",
     "findings": ["长" * 201], "sources": [], "agreeing_sources": 0},
    {"kind": "draft", "draft_id": "dr-1", "channel": "mail", "to": ["老张"], "subject": None,
     "preview": "长" * 501, "sign_as": "owner", "decision_id": None},
    {"kind": "consult", "consult_id": "k-1", "question": "q", "artisan_ids": [],
     "conclusion": None, "disagreements": []},
    # 第三版卡片：枚举、必填、取值范围
    {"kind": "cross_compartment", "decision_id": "d-3", "summary": "s",
     "from_compartments": [], "to_compartment": "private", "state": "waiting"},
    {"kind": "cross_compartment", "decision_id": "d-3", "summary": "s",
     "from_compartments": ["private"], "to_compartment": "realm:r", "state": "silenced"},
    {"kind": "org_item", "item_kind": "memo", "ref_id": "x", "org_name": "o", "seat_name": None,
     "summary": "s", "due_at": None, "state": "pending"},
    {"kind": "org_item", "item_kind": "invite", "ref_id": "x", "org_name": "o",
     "summary": "s", "due_at": None, "state": "pending"},
    {"kind": "org_item", "item_kind": "invite", "ref_id": "x", "org_name": "o", "seat_name": None,
     "summary": "s", "due_at": "tomorrow", "state": "pending"},
    {"kind": "market_risk", "install_token": "rt_1", "plugin_id": "p", "display_name": "d",
     "version": "1.0.0", "warnings": ["长" * 201], "network_hosts": [], "state": "pending"},
    {"kind": "market_risk", "install_token": "rt_1", "plugin_id": "p", "display_name": "d",
     "version": "1.0.0", "warnings": [], "network_hosts": [], "state": "forced"},
    {"kind": "skill_proposal", "proposal_id": "prp_1", "plugin_id": "p",
     "capability_kind": "connection", "title": "t", "why_repeated": "w", "tests_passed": 1,
     "eval_closure": 0.9, "previous_version": None, "state": "pending_owner"},
    {"kind": "skill_proposal", "proposal_id": "prp_1", "plugin_id": "p",
     "capability_kind": "skill", "title": "t", "why_repeated": "w", "tests_passed": 1,
     "eval_closure": 1.5, "previous_version": None, "state": "pending_owner"},
    {"kind": "skill_proposal", "proposal_id": "prp_1", "plugin_id": "p",
     "capability_kind": "skill", "title": "t", "why_repeated": "长" * 201, "tests_passed": 1,
     "eval_closure": 0.9, "previous_version": None, "state": "pending_owner"},
    {"kind": "skill_proposal", "proposal_id": "prp_1", "plugin_id": "p",
     "capability_kind": "skill", "title": "t", "why_repeated": "w", "tests_passed": 1,
     "eval_closure": 0.9, "state": "pending_owner"},
]
