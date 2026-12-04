"""久不回时自己判断（第 3 波 N3）：发起时说清到几点没回打算怎么办，到点前提醒，到点按代码规则判做不做。

能不能等、等到几点由 ``domain/plan.py`` 判（闸门判定时经 ``SilencePlanner`` 问）；到点由
``application/watcher.py`` 按 ``domain/due.py`` 的 D1–D5 调 ``Gate.settle`` 或 ``Gate.withdraw``，门后执行
（W3-0 ``DeferredRunner``）动手；做不做都回报主人。本包不 import 管家上下文。
"""
