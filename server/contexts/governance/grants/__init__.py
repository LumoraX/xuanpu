"""长期授权（第 3 波 N2）：管家复述、主人确认一次生效、闸门 R11 认它、到期与收回立即失效。

真实现 ``application/service.py::GrantsService`` 同时满足 ``governance.api.GrantsApi`` 与闸门的
``GrantLookup``；本包不 import 管家上下文，定期到点经事件 ``governance.GrantScheduleDue`` 交给管家侧。
"""
