"""评测线测试的公共装配：真实模型用例的开关（``real_model`` 标记）。

真实模型用例（``tests/evals/real/``）要私有的评测配置（模型密钥等），默认一律跳过；要跑时显式给
``--real-model <评测配置文件>``，例如 ``pytest tests/evals/real --real-model ~/evals.yaml``。
``--real-model`` 只在 pytest 启动时就加载了本文件（参数路径在 ``tests/evals`` 下）时才认得；
在仓库根目录不带路径跑全量时这个选项不存在，真实模型用例同样跳过。
"""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING

import pytest

if TYPE_CHECKING:
    from evals.config import EvalConfig

SKIP_REASON = ("[real_model] 没给 --real-model <评测配置>（私有密钥与模型配置），"
               "真实模型用例不跑")


def pytest_addoption(parser: pytest.Parser) -> None:
    """加 ``--real-model``：评测配置文件的路径。"""
    parser.addoption("--real-model", action="store", default=None, metavar="CONFIG",
                     help="评测配置文件（含模型密钥）；给了才跑带 real_model 标记的用例")


def _config_path(config: pytest.Config) -> Path | None:
    """命令行给的评测配置路径；选项不存在（本文件不是启动时加载的）或没给时为 None。"""
    value = config.getoption("--real-model", default=None)
    return None if value is None else Path(str(value)).expanduser()


def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    """没给 ``--real-model`` 时，带 ``real_model`` 标记的用例全部跳过并写明原因。"""
    if _config_path(config) is not None:
        return
    skip = pytest.mark.skip(reason=SKIP_REASON)
    for item in items:
        if item.get_closest_marker("real_model") is not None:
            item.add_marker(skip)


@pytest.fixture
def real_model_config(request: pytest.FixtureRequest) -> EvalConfig:
    """读 ``--real-model`` 指的评测配置；没给时用例早已被跳过，到这里说明用法错了。"""
    from evals.config import load_config

    path = _config_path(request.config)
    if path is None:
        raise RuntimeError("real_model_config 只给带 real_model 标记、且给了 --real-model 的用例用")
    return load_config(path)
