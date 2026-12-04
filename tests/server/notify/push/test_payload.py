"""推送正文的白名单（N6 设计稿第 5.4 节、验收 2）。"""

from __future__ import annotations

import json

import pytest

from server.kernel.notify.push.payload import (
    LINKS,
    PAYLOAD_BYTES,
    build_payload,
    message_for,
    tag_for,
)


def _item(kind: str = "decision", *, ref: str | None = "dec_1", title: str = "老张的合同",
          body: str = "给老张 13812345678 打电话，王小明在等") -> dict[str, object]:
    """一条通知文档的样子（只用到推送会读的几个键）。"""
    return {"notification_id": "ntf_01", "kind": kind, "ref": ref, "title": title,
            "body": body, "merge": True}


def _decode(raw: bytes) -> dict[str, object]:
    """明文去掉填充再解 JSON。"""
    return json.loads(raw.decode("utf-8"))


def _fragments(text: str) -> set[str]:
    """一段话的全部 4 字片段。"""
    return {text[i:i + 4] for i in range(max(0, len(text) - 3))}


@pytest.mark.parametrize(("kind", "zh", "en", "link"), [
    ("decision", "有 1 件事等你定", "1 thing needs your call", "/#waiting"),
    ("result", "交代的事有回音了", "An update on something you asked for", "/#notifications"),
    ("follow_up", "交代的事有回音了", "An update on something you asked for", "/#notifications"),
    ("reminder", "你设的提醒到了", "A reminder you set is due", "/#notifications"),
    ("brief", "晨报到了", "Your morning brief is ready", "/"),
    ("concern", "管家有件要紧的事找你", "Your butler needs you", "/#notifications"),
    ("whatever", "管家有件要紧的事找你", "Your butler needs you", "/#notifications"),
])
def test_templates(kind: str, zh: str, en: str, link: str) -> None:
    """按种类定死的一句话与链接；中英各一。"""
    assert message_for([kind], batch=False, locale="zh-CN") == (zh, link)
    assert message_for([kind], batch=False, locale="en") == (en, link)


def test_decision_counts_and_batch() -> None:
    """``decision`` 带条数；静默后的合并批（多条）用批量句。"""
    assert message_for(["decision", "decision"], batch=False, locale="zh") == (
        "有 2 件事等你定", "/#waiting")
    assert message_for(["decision", "decision"], batch=False, locale="en")[0] == (
        "2 things need your call")
    assert message_for(["decision", "result"], batch=True, locale="zh") == (
        "静默时段里攒了 2 件事", "/#notifications")
    assert message_for(["decision", "result"], batch=True, locale="en")[0] == (
        "2 things came in during quiet hours")
    # 批里只有一条：照那一条的种类说
    assert message_for(["reminder"], batch=True, locale="zh")[0] == "你设的提醒到了"


def test_payload_whitelist_and_padding() -> None:
    """明文恰 512 字节；只有白名单的键；标题、正文、人名、手机号的 4 字片段都不出现。"""
    raw = build_payload(owner_id="own_a", delivery_id="ntf_01:web_push", subscription_id="psub_x",
                        items=[_item()], locale="zh-CN")
    assert len(raw) == PAYLOAD_BYTES
    data = _decode(raw)
    assert set(data) == {"v", "d", "s", "t", "b", "u", "g", "r", "p"}
    assert data["t"] == "玄圃" and data["b"] == "有 1 件事等你定" and data["u"] in LINKS
    text = raw.decode("utf-8")
    for secret in ("老张的合同", "给老张 13812345678 打电话，王小明在等"):
        assert not any(frag in text for frag in _fragments(secret)), secret
    assert data["r"] is False
    en = _decode(build_payload(owner_id="own_a", delivery_id="d", subscription_id="s",
                               items=[_item()], locale="en"))
    assert en["t"] == "Xuanpu"


def test_tag_same_thing_same_tag_owner_bound() -> None:
    """同一件事的 ``tag`` 相同；带上主人号（换主人就不同）；没有 ``ref`` 用投递号。"""
    one = tag_for("own_a", "decision", "dec_1", "ntf_1:web_push")
    assert one == tag_for("own_a", "decision", "dec_1", "ntf_2:web_push")
    assert one != tag_for("own_b", "decision", "dec_1", "ntf_1:web_push")
    assert len(one) == 22
    assert tag_for("own_a", "concern", None, "ntf_9:web_push") == "ntf_9:web_push"


def test_merge_false_renotifies() -> None:
    """``merge=False`` 的通知：``r`` 为真，同一件事顶替时再响一次。"""
    item = {**_item(), "merge": False}
    data = _decode(build_payload(owner_id="own_a", delivery_id="ntf_2:web_push",
                                 subscription_id="psub_x", items=[item], locale="zh"))
    assert data["r"] is True
    assert data["g"] == tag_for("own_a", "decision", "dec_1", "ntf_1:web_push")
