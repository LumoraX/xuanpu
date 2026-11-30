"""控制面存储夹具的额外后端：每个模块在导入时调 ``tests.support.stores.register_store_fixture``。

内置的 ``memory`` 与 ``postgres`` 在 ``tests/support/stores.py`` 里；单人存储线（L2）在这里加
``sqlite.py``，不改 ``tests/server/conftest.py``。
"""
