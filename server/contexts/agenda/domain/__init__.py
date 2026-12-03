"""事务的领域层：记录、撞车、时间规则、参与人判定。

纯 Python，不 import 任何 IO；存储、来源、定时器都在 ``application/`` 经端口接进来。
"""

from __future__ import annotations
