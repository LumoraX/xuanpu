"""全局测试配置：按标记探测外部服务，探测不到就跳过并说明原因。

标记含义见 ``docs/guides/testing.md``。探测在收集阶段各只做一次（结果缓存），
所以没有外部服务的机器上不会挂住，也不会在每个用例里重复探测。

环境变量 ``XUANPU_TEST_REQUIRE``（逗号分隔的标记名，如 ``postgres,sandbox``）把「跳过」改成「失败」：
列在里面的服务探测不到时，带该标记的用例直接失败。CI 在开好了服务的任务里设它，
服务坏了不会悄悄变成一片跳过。
"""

from __future__ import annotations

import os
from functools import cache
from pathlib import Path
from typing import TYPE_CHECKING

import pytest

from tests.probes import (
    probe_docker,
    probe_local_port,
    probe_network,
    probe_postgres,
    probe_sandbox,
)

if TYPE_CHECKING:
    from collections.abc import Callable

# 列出「必须可用」的服务标记的环境变量；测试代码里读环境变量是允许的
REQUIRE_ENV = "XUANPU_TEST_REQUIRE"

# 本次会话要求必须可用的服务标记
_REQUIRED_MARKERS = pytest.StashKey[frozenset[str]]()

# 用例因必需服务不可用而要失败时，失败原因存在这里，到 setup 阶段再报
_REQUIRED_FAILURE = pytest.StashKey[str]()

# 财务测试目录（已冻结）
FINANCE_DIR = Path(__file__).resolve().parent / "finance"

# 把第一版开关的默认值改成「开」的环境变量（I1：开关打开时跑全量，暴露接线问题）
V1_ENV = "XUANPU_TEST_V1"

# 把第二版开关的默认值改成「开」的环境变量：打开时跑全量，暴露第二版的接线问题
V2_ENV = "XUANPU_TEST_V2"

# 把第三版开关（连同第二版）的默认值改成「开」的环境变量：第三版建在第二版上，J1 合入前第二版默认仍关
V3_ENV = "XUANPU_TEST_V3"

# 本次测试所在的代码树根目录（git 工作树里就是工作树根，不是主仓库）
REPO_ROOT = Path(__file__).resolve().parent.parent

# 标记 -> 探测函数；finance 与 external_repo 不在此列：它们由各自的夹具与命令行选项决定
_PROBES: dict[str, Callable[[], str | None]] = {
    "postgres": probe_postgres,
    "docker": probe_docker,
    "local_port": probe_local_port,
    "network": probe_network,
    "sandbox": probe_sandbox,
}


@cache
def _reason(marker: str) -> str | None:
    """某个标记对应的服务是否可用；缓存，整个会话只探一次。"""
    return _PROBES[marker]()


def required_markers(raw: str) -> frozenset[str]:
    """解析 ``XUANPU_TEST_REQUIRE`` 的取值：逗号分隔、忽略空白；不认识的标记名是用法错误。"""
    names = frozenset(name.strip() for name in raw.split(",") if name.strip())
    unknown = sorted(names - _PROBES.keys())
    if unknown:
        known = "、".join(sorted(_PROBES))
        raise pytest.UsageError(f"{REQUIRE_ENV} 里有不认识的标记：{'、'.join(unknown)}（可用：{known}）")
    return names


def child_pythonpath(current: str, root: Path) -> str:
    """把 ``root`` 放到 ``PYTHONPATH`` 最前面（已在其中则原样返回）。"""
    parts = [part for part in current.split(os.pathsep) if part]
    if str(root) in parts:
        return current
    return os.pathsep.join([str(root), *parts])


def v1_forced_off(raw: str) -> bool:
    """解析 ``XUANPU_TEST_V1``：``off`` 把默认值改成关，空或 ``on`` 不动（默认本来就开）；别的取值是用法错误。"""
    value = raw.strip().lower()
    if value in ("", "on"):
        return False
    if value == "off":
        return True
    raise pytest.UsageError(f"{V1_ENV} 只认 on 或 off，收到 {raw!r}")


def force_v1_default_off() -> None:
    """把 ``V1Config.enabled`` 与 ``ServerConfig.v1`` 的默认值改成关着（整场测试生效），验旧形态。

    只改默认值：显式写了 ``enabled`` 的用例照旧。依赖「默认开着」的用例打 ``v1_on`` 标记，
    默认被改成关时跳过（见 ``pytest_collection_modifyitems``）。
    """
    from server.kernel.config import ServerConfig
    from server.kernel.config_sections import V1Config

    V1Config.model_fields["enabled"].default = False
    V1Config.model_rebuild(force=True)
    ServerConfig.model_fields["v1"].default = V1Config()
    ServerConfig.model_rebuild(force=True)


def v2_forced_on(raw: str) -> bool:
    """解析 ``XUANPU_TEST_V2``：``on`` 把默认值改成开，空或 ``off`` 不动（默认本来就关）；别的取值是用法错误。"""
    value = raw.strip().lower()
    if value in ("", "off"):
        return False
    if value == "on":
        return True
    raise pytest.UsageError(f"{V2_ENV} 只认 on 或 off，收到 {raw!r}")


def v3_forced_on(raw: str) -> bool:
    """解析 ``XUANPU_TEST_V3``：``on`` 把默认值改成开，空或 ``off`` 不动（默认本来就关）；别的取值是用法错误。"""
    value = raw.strip().lower()
    if value in ("", "off"):
        return False
    if value == "on":
        return True
    raise pytest.UsageError(f"{V3_ENV} 只认 on 或 off，收到 {raw!r}")


def check_switches(v1_raw: str, v2_raw: str, v3_raw: str = "") -> None:
    """检查三个测试开关的组合，不成立的组合是用法错误。

    ``XUANPU_TEST_V1=off`` 与 ``XUANPU_TEST_V2=on`` 同时给：第二版建在第一版上。
    ``XUANPU_TEST_V3=on`` 与 ``XUANPU_TEST_V1=off`` 或 ``XUANPU_TEST_V2=off`` 同时给：第三版建在第一、二版上。
    """
    if v1_forced_off(v1_raw) and v2_forced_on(v2_raw):
        raise pytest.UsageError(f"{V1_ENV}=off 与 {V2_ENV}=on 不能同时给：第二版建在第一版上")
    if not v3_forced_on(v3_raw):
        return
    if v1_forced_off(v1_raw):
        raise pytest.UsageError(f"{V1_ENV}=off 与 {V3_ENV}=on 不能同时给：第三版建在第一、二版上")
    if v2_raw.strip().lower() == "off":
        raise pytest.UsageError(f"{V2_ENV}=off 与 {V3_ENV}=on 不能同时给：第三版建在第一、二版上")


def force_v2_default_on() -> None:
    """把 ``V2Config.enabled`` 与 ``ServerConfig.v2`` 的默认值改成开着（整场测试生效），跑全量暴露接线问题。

    只改默认值：显式写了 ``enabled`` 的用例照旧；配置校验只在 ``v2.enabled`` 被显式写成真时
    才要求第一版开着，所以写了 ``v1: {enabled: false}`` 的用例不受影响。依赖「默认关着」的用例
    打 ``v2_off`` 标记，默认被改成开时跳过（见 ``pytest_collection_modifyitems``）。
    """
    from server.kernel.config import ServerConfig
    from server.kernel.config_sections import V2Config

    V2Config.model_fields["enabled"].default = True
    V2Config.model_rebuild(force=True)
    ServerConfig.model_fields["v2"].default = V2Config()
    ServerConfig.model_rebuild(force=True)


def force_v3_default_on() -> None:
    """把 ``V3Config.enabled`` 与 ``ServerConfig.v3`` 的默认值改成开着，同时调 ``force_v2_default_on``（整场测试生效）。

    第三版只在第一、二版都开着时生效；第 3 波 J1 合入前 ``V2Config.enabled`` 默认仍关，所以一并改开。
    只改默认值：显式写了 ``enabled`` 的用例照旧；配置校验只在 ``v3.enabled`` 被显式写成真时才要求
    第一、二版开着。依赖「默认关着」的用例打 ``v3_off`` 标记，默认被改成开时跳过。
    """
    from server.kernel.config import ServerConfig
    from server.kernel.config_sections import V3Config

    force_v2_default_on()
    V3Config.model_fields["enabled"].default = True
    V3Config.model_rebuild(force=True)
    ServerConfig.model_fields["v3"].default = V3Config()
    ServerConfig.model_rebuild(force=True)


def pytest_configure(config: pytest.Config) -> None:
    """启动时读一次 ``XUANPU_TEST_REQUIRE``；写错标记名立即报用法错误，不等跑完才发现。

    同时让用例起的 Python 子进程（重启、SIGKILL 故障注入等的工作进程）导入与本进程同一棵代码树：
    pytest 自己靠 ``pythonpath = ["."]`` 导入当前目录的代码，子进程却只认虚拟环境里可编辑安装登记的路径。
    在 git 工作树里共用主仓库的虚拟环境时，那个路径是主仓库，子进程会悄悄跑主仓库的代码（主仓库没有的模块就导入失败）。
    把本树根目录放到 ``PYTHONPATH`` 最前面，子进程就和父进程一致；在仓库根目录跑（含 CI）时两者本来就相同，不受影响。
    """
    config.stash[_REQUIRED_MARKERS] = required_markers(os.environ.get(REQUIRE_ENV, ""))
    v1_raw, v2_raw = os.environ.get(V1_ENV, ""), os.environ.get(V2_ENV, "")
    v3_raw = os.environ.get(V3_ENV, "")
    check_switches(v1_raw, v2_raw, v3_raw)
    if v1_forced_off(v1_raw):
        force_v1_default_off()
    if v2_forced_on(v2_raw):
        force_v2_default_on()
    if v3_forced_on(v3_raw):
        force_v3_default_on()
    os.environ["PYTHONPATH"] = child_pythonpath(os.environ.get("PYTHONPATH", ""), REPO_ROOT)


def _auto_mark_postgres(item: pytest.Item) -> None:
    """给用到 Postgres 的用例补 ``postgres`` 标记。

    ``postgres_dsn`` 夹具在 tests/support/postgres.py 里（各目录的 conftest 引入，夹具名不变），这里按夹具名识别：
    直接依赖它的用例，以及参数化夹具（``store``、``identity_stores``）里取值为 ``postgres`` 的那一支
    （这些分支用 ``request.getfixturevalue`` 懒取，不会出现在 ``fixturenames`` 里）。
    """
    if "postgres_dsn" in getattr(item, "fixturenames", ()):
        item.add_marker(pytest.mark.postgres)
        return
    callspec = getattr(item, "callspec", None)
    if callspec is not None and "postgres" in callspec.params.values():
        item.add_marker(pytest.mark.postgres)


def _auto_mark_finance(item: pytest.Item) -> None:
    """给财务用例补 ``finance`` 标记：``tests/finance`` 整目录，文件名带 ``test_finance_`` 的测试，以及用到 ``finance_bridge_store`` 夹具的跨服务联调用例。

    财务已冻结、等移到自己的仓库：这些用例默认不跑（pyproject 的 addopts 带 ``-m "not finance"``），
    CI 里由单独的、允许失败的任务跑。按路径集中打标，免得每个文件各写一份 ``pytestmark``。
    """
    path = Path(str(item.path))
    uses_finance_store = "finance_bridge_store" in getattr(item, "fixturenames", ())
    if FINANCE_DIR in path.parents or path.name.startswith("test_finance_") or uses_finance_store:
        item.add_marker(pytest.mark.finance)


def _switch_skip(item: pytest.Item, *, v1_off: bool, v2_on: bool, v3_on: bool = False) -> None:
    """测试开关改了默认值时，跳过依赖原默认值的用例（``v1_on``、``v2_off``、``v3_off`` 标记），写明原因。

    ``XUANPU_TEST_V3=on`` 同时把第二版默认改成开，所以 ``v2_off`` 的用例在它下面也跳过。
    """
    if v1_off and item.get_closest_marker("v1_on") is not None:
        item.add_marker(pytest.mark.skip(reason=f"[v1_on] {V1_ENV}=off：本用例依赖默认开着"))
    if v2_on and item.get_closest_marker("v2_off") is not None:
        item.add_marker(pytest.mark.skip(reason=f"[v2_off] {V2_ENV}=on：本用例依赖默认关着"))
    elif v3_on and item.get_closest_marker("v2_off") is not None:
        item.add_marker(pytest.mark.skip(reason=f"[v2_off] {V3_ENV}=on：本用例依赖第二版默认关着"))
    if v3_on and item.get_closest_marker("v3_off") is not None:
        item.add_marker(pytest.mark.skip(reason=f"[v3_off] {V3_ENV}=on：本用例依赖默认关着"))


def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    """给带外部服务标记的用例加跳过标记，原因写明缺哪个服务；必需的服务不可用时改为记下失败原因。"""
    required = config.stash[_REQUIRED_MARKERS]
    v1_off = v1_forced_off(os.environ.get(V1_ENV, ""))
    v2_on = v2_forced_on(os.environ.get(V2_ENV, ""))
    v3_on = v3_forced_on(os.environ.get(V3_ENV, ""))
    for item in items:
        _switch_skip(item, v1_off=v1_off, v2_on=v2_on, v3_on=v3_on)
        _auto_mark_postgres(item)
        _auto_mark_finance(item)
        for marker in _PROBES:
            if item.get_closest_marker(marker) is None:
                continue
            reason = _reason(marker)
            if reason is None:
                continue
            if marker in required:
                item.stash[_REQUIRED_FAILURE] = f"[{marker}] {REQUIRE_ENV} 要求此服务可用，但{reason}"
            else:
                item.add_marker(pytest.mark.skip(reason=f"[{marker}] {reason}"))


@pytest.hookimpl(tryfirst=True)
def pytest_runtest_setup(item: pytest.Item) -> None:
    """必需的服务不可用：在 setup 阶段直接判失败（pytest 记为 error），不跑用例本身。

    放在 setup 而不是用例本体：要先于跳过标记和 ``postgres_dsn`` 等夹具自己的跳过生效，不被它们盖掉。
    """
    failure = item.stash.get(_REQUIRED_FAILURE, None)
    if failure is not None:
        pytest.fail(failure, pytrace=False)
