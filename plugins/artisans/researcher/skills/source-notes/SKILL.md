---
name: source-notes
display_name: 出处核对
description: 检查调研报告每条发现带 [n] 标号、「出处」一节列出对应网址，并核对 findings.json 的形状。
version: 1.0.0
type: atomic
scripts:
  - name: check_sources
    language: python
    path: scripts/check_sources.py
    timeout_seconds: 30
    description: 读报告 md 与 findings.json，输出 JSON 报告（ok 与问题列表）；只用标准库。
---

# 出处核对

写完报告与 `outputs/findings.json` 后跑：

```
python scripts/check_sources.py <工作区>/outputs/report.md <工作区>/outputs/findings.json
```

输出 `{"ok": true}` 才写清单；否则按 `problems` 改。服务端验收会再查一遍（网址是否真是这次搜到或读过的）。
