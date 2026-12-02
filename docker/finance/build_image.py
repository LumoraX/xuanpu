"""从白名单目录创建镜像上下文，避免发送平台私密文件。"""
from __future__ import annotations

import shutil
import subprocess
import tempfile
from pathlib import Path

SUBMODULES = ("taifeng", "taifeng-sandbox", "taifeng-stores")


def prepare_context(root: Path, context: Path) -> None:
    """只放 Dockerfile、四个轮子和带哈希的依赖清单，不包含运行配置与数据。"""
    # 子模块未初始化时直接失败，避免打出缺内核的镜像
    for name in SUBMODULES:
        if not (root / "external" / name / "pyproject.toml").is_file():
            raise SystemExit(f"缺少子模块 external/{name}，先执行 git submodule update --init")
    shutil.copyfile(root / "docker/finance/Dockerfile", context / "Dockerfile")
    wheels = context / "wheels"
    # 根轮子含 finance 与 xuanpu-finance 入口；内核与适配包取自子模块
    for source in (root, *(root / "external" / name for name in SUBMODULES)):
        subprocess.run(["uv", "build", "--wheel", "--out-dir", str(wheels), str(source)],
                       check=True, cwd=root)
    # 依赖清单构建时从根项目锁文件导出，与 docker/deploy.sh 同源，避免手写锁漂移
    subprocess.run(["uv", "export", "--frozen", "--no-dev", "--extra", "s3", "--no-emit-project",
                    "--no-emit-package", "taifeng", "--no-emit-package", "taifeng-sandbox",
                    "--no-emit-package", "taifeng-stores", "--no-editable",
                    "--output-file", str(context / "requirements.txt")], check=True, cwd=root)


def main() -> None:
    """构建财务镜像。"""
    root = Path(__file__).resolve().parents[2]
    with tempfile.TemporaryDirectory(prefix="xuanpu-finance-build-") as directory:
        context = Path(directory)
        prepare_context(root, context)
        subprocess.run(["docker", "build", "-t", "xuanpu-finance:2026.10.23.5", str(context)],
                       check=True)


if __name__ == "__main__":
    main()
