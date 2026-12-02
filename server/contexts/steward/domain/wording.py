"""确定性措辞：不调模型时（或模型不可用时）管家说的固定话。"""

from __future__ import annotations

from typing import TYPE_CHECKING, Literal

if TYPE_CHECKING:
    from collections.abc import Sequence
    from datetime import date

    from server.contexts.steward.domain.attention import Candidate
    from server.contexts.steward.domain.followups import FollowUp

WORKING_ACK = "收到，在办。"
OUTSIDE_UNAVAILABLE = "这件事我没法到外面查"
OUTSIDE_NOT_NOTED = "（这件事也没能记成待核实，回头请再提一次。）"
"""没法到外面查、记待核实又没记下时接在回复后面的实话（不悄悄吞掉）。"""
MODEL_NOT_CONFIGURED = (
    "还没配模型密钥，这句我先记下了，东西也收好了；在「更多 → 模型」里填上密钥后我接着办。"
)
MODEL_UNAVAILABLE = "这句我记下了；模型这会儿用不了，这件事还没办完，稍后再说一次我接着办。"
"""一轮里模型调用意外被拦（如用量上限，按规定不该发生）时的回复。"""
TURN_UNFINISHED = "这件事我一时没理清，先记下了；你换个说法再交代一次，我接着办。"
"""规划轮次用完或模型什么都没说时的收尾。"""
FILING_FAILED = "不过这次有些东西没收好，麻烦稍后再发一次。"
"""归位出错时接在回复后面的实话。"""


def unknown_person(name: str) -> str:
    """不认识某人时的实话。"""
    return f"我还不了解{name}。"


def conflict_sentence(
    *, other_title: str, other_start: str, kind: Literal["overlap", "tight"]
) -> str:
    """撞车或挨得太紧时，给出一个具体的挪法。"""
    if kind == "tight":
        return f"和{other_start}的「{other_title}」挨得太紧，要不要往后挪半小时？"
    return f"和{other_start}的「{other_title}」撞上了，要不要挪到它结束之后？"


def concern_line(c: Candidate) -> str:
    """一条要紧事的一句话。"""
    return c.summary


def brief_text(items: Sequence[Candidate], *, local_date: date) -> str:
    """晨报模板：问候加编号行。local_date 供调用方对账，模板本身不写日期。"""
    lines = ["早上好。今天要紧的："]
    lines.extend(f"{i}. {concern_line(c)}" for i, c in enumerate(items, start=1))
    return "\n".join(lines)


def blocked_text(brief: str, reason: str, alternatives: Sequence[str], needs: str) -> str:
    """办不下去时：卡点、备选、要主人补的最少信息，三样齐全。"""
    alts = "；".join(alternatives)
    return f"「{brief}」卡住了：{reason}。可以：{alts}。需要你补：{needs}。"


def result_text(brief: str) -> str:
    """办成了的回报。"""
    return f"「{brief}」办好了，成果在上面的卡片里。"


def followup_text(f: FollowUp) -> str:
    """跟进提醒的一句话。"""
    return f"提醒一下：{f.reason}"
