"""玄圃随内核发布的三位匠人包（文档、表格与图表、报告）。

这里只放数据：每个子目录是一个业务包（``xuanpu.yaml`` 清单、``artisan.yaml`` 名片、
``skills/`` 技能）。技能脚本只在断网沙盒的进程里跑，不得 import ``server``（红线 1，
ADR 0034）；名册由工坊的 ``server/contexts/workshop/adapters/roster.py`` 按目录读取。
"""

from __future__ import annotations
