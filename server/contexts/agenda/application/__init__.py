"""事务的应用层：用 W0b 的端口组装命令、查询、到点处理与 ``AgendaService``。

端口经 ``AgendaPorts`` 值对象交给各处；领域规则在 ``domain/``，这里只管读写、来源与定时。
"""

from __future__ import annotations
