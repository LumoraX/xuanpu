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
]
