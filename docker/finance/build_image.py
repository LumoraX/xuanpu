"""从白名单目录创建镜像上下文，避免发送平台私密文件。"""
from __future__ import annotations

import shutil
import subprocess
import tempfile
from pathlib import Path


def main() -> None:
    """只放根轮子和锁定依赖，不包含运行配置与数据。"""
    root = Path(__file__).resolve().parents[2]
    with tempfile.TemporaryDirectory(prefix="xuanpu-finance-build-") as directory:
        context = Path(directory)
        for name in ("Dockerfile", "requirements.lock"):
            shutil.copyfile(root / "docker/finance" / name, context / name)
        # 在仓库根构建唯一的 xuanpu 轮子（含 finance 与 xuanpu-finance 入口），只把轮子放进上下文
        subprocess.run(["uv", "build", "--wheel", "--out-dir", str(context / "wheels"), str(root)],
                       check=True)
        subprocess.run(["docker", "build", "-t", "xuanpu-finance:2026.10.23.5", str(context)],
                       check=True)


if __name__ == "__main__":
    main()
