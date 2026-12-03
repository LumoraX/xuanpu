"""管家测试的公共准备：L9 已并进主干，工坊事件用真登记（先导入它的事件模块）。"""

from __future__ import annotations

import server.contexts.workshop.events  # noqa: F401 —— 登记 workshop.Job* 事件
