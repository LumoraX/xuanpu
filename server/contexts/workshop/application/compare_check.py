"""会诊比对派工的验收（N7 设计稿第 5.6 节「比对规则」）：读参与者原文的「结论」节，按领域规则核对比对报告。

参与者的成果作为接力输入交给比对派工（``JobInput.relay_from`` 是参与派工的 id），所以这里不另读资料库：
按上游派工找到匠人，再用名册取名字。
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING

from server.contexts.workshop.adapters.jobs import JobDocuments
from server.contexts.workshop.application.sections import blocks, section_lines
from server.contexts.workshop.domain.consult import compare_problems, parse_compare
from server.contexts.workshop.domain.kinds import KIND_CONTENT_TYPES

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence

    from server.contexts.workshop.api import ArtisanInfo
    from server.contexts.workshop.application.acceptance import Delivered
    from server.contexts.workshop.application.ports import JobInput
    from server.kernel.scope import Scope
    from server.kernel.storage.ports import DocumentStore

logger = logging.getLogger(__name__)

_JOBS = JobDocuments()
_KIND_OF = {content_type: kind for kind, content_type in KIND_CONTENT_TYPES.items()}


async def participant_conclusions(store: DocumentStore, scope: Scope,
                                  inputs: Sequence[JobInput],
                                  card: Callable[[str], ArtisanInfo | None]) -> dict[str, str]:
    """参与者名字 → 他成果里「结论」一节的原文（几份成果的拼起来）。"""
    out: dict[str, str] = {}
    for item in inputs:
        kind = _KIND_OF.get(item.content_type)
        if item.relay_from is None or kind not in {"md", "html", "docx"}:
            continue
        found = await _JOBS.get(store, scope, item.relay_from)
        info = None if found is None else card(found[0].artisan_id)
        name = info.name if info is not None else item.relay_from
        try:
            lines = section_lines(kind, item.data, "结论") or []
        except Exception:  # 解析库抛的类型不一：记下，按没有这一节算（比对者摘不到原文会被退回）
            logger.warning("读不出参与派工 %s 的「结论」一节", item.relay_from, exc_info=True)
            lines = []
        out[name] = (out.get(name, "") + "".join(lines))
    return out


def compare_delivery_problems(delivered: Sequence[Delivered],
                              conclusions: dict[str, str]) -> tuple[str, ...]:
    """比对派工交付的问题：恰好一份 md，按规则 1–5 核对。"""
    reports = [d for d in delivered if d.kind == "md"]
    if len(reports) != 1:
        return ("比对派工要交恰好一份 md 比对报告",)
    report = reports[0]
    doc = parse_compare(blocks("md", report.data))
    return compare_problems(doc, file_name=report.name, conclusions=conclusions)
