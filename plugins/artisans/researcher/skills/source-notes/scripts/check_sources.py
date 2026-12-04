"""调研报告的出处自检（只用标准库，在沙盒里跑）。

用法：``python check_sources.py report.md findings.json``；输出 JSON ``{"ok": bool, "problems": [...]}``，
有问题时退出码 1。查：报告有「结论」「发现」「出处」三节；「发现」里每条带 ``[n]``；「出处」里每个 ``[n]`` 都有
一个 http(s) 网址、发现里用到的 ``[n]`` 都在出处里；findings.json 顶层键、每条的键、``trust`` 恒为 external、
``host`` 与网址一致。
"""

from __future__ import annotations

import json
import re
import sys
from urllib.parse import urlsplit

SECTIONS = ("结论", "发现", "出处")
ITEM_KEYS = {"statement", "value_key", "url", "host", "title", "fetched_at", "trust"}


def sections(text: str) -> dict[str, list[str]]:
    """按 ``#`` 标题切节，交回节名 → 非空行。"""
    out: dict[str, list[str]] = {}
    current = None
    for line in text.splitlines():
        match = re.match(r"^\s{0,3}#{1,6}\s*(.*?)\s*$", line)
        if match:
            current = re.sub(r"\s+", "", match.group(1))
            out[current] = []
        elif current is not None and line.strip():
            out[current].append(line.strip())
    return out


def report_problems(text: str) -> list[str]:
    """报告的问题。"""
    found = sections(text)
    problems = [f"缺少「{s}」一节" for s in SECTIONS if s not in found]
    if problems:
        return problems
    cited = {n for line in found["发现"] for n in re.findall(r"\[(\d+)\]", line)}
    problems += [f"这条发现没有 [n] 标号：{line[:30]}" for line in found["发现"]
                 if line not in {"无", "没查到"} and not re.search(r"\[\d+\]", line)]
    listed = {}
    for line in found["出处"]:
        match = re.match(r"^\[(\d+)\]\s*(https?://\S+)", line)
        if match:
            listed[match.group(1)] = match.group(2)
    problems += [f"发现里用到的 [{n}] 不在「出处」里" for n in sorted(cited - set(listed))]
    return problems


def findings_problems(raw: str) -> list[str]:
    """findings.json 的问题。"""
    try:
        data = json.loads(raw)
    except json.JSONDecodeError:
        return ["findings.json 不是合法 JSON"]
    if set(data) != {"version", "question", "findings", "not_found"} or data.get("version") != 1:
        return ["findings.json 顶层要恰好是 version（=1）、question、findings、not_found"]
    problems: list[str] = []
    for i, item in enumerate(data["findings"], 1):
        if set(item) != ITEM_KEYS:
            problems.append(f"第 {i} 条的键不对")
        elif item["trust"] != "external":
            problems.append(f"第 {i} 条的 trust 要是 external")
        elif item["host"] != (urlsplit(item["url"]).hostname or ""):
            problems.append(f"第 {i} 条的 host 与网址不一致")
    return problems


def main(argv: list[str]) -> int:
    """跑检查并打印 JSON 报告。"""
    if len(argv) != 3:
        print(json.dumps({"ok": False, "problems": ["用法：check_sources.py report.md findings.json"]},
                         ensure_ascii=False))
        return 2
    with open(argv[1], encoding="utf-8") as report, open(argv[2], encoding="utf-8") as findings:
        problems = report_problems(report.read()) + findings_problems(findings.read())
    print(json.dumps({"ok": not problems, "problems": problems}, ensure_ascii=False))
    return 0 if not problems else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv))
