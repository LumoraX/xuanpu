"""验证镜像发布失败不会改变部署版本或携带私有配置，部署环境信息只来自 .env。"""
from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
SUBMODULES = ('taifeng', 'taifeng-sandbox', 'taifeng-stores')


def _prepare_checkout(tmp_path: Path, env_file: str) -> tuple[Path, Path]:
    """搭一个只含发布脚本与假构建输入的仓库副本，并放好假的 uv、docker。"""
    checkout = tmp_path / 'checkout'
    directory = checkout / 'docker'
    directory.mkdir(parents=True)
    script = ROOT / 'docker/deploy.sh'
    assert script.is_file(), '需要实现发布脚本'
    shutil.copy(script, directory / 'deploy.sh')
    for name in ['Dockerfile', 'trial_tickets.py', 'ticket-api.py']:
        (directory / name).write_text('构建输入')
    (checkout / 'examples/ticket-api').mkdir(parents=True)
    (checkout / 'examples/ticket-api/server.py').write_text('样例输入')
    (checkout / 'config.json').write_text('must-not-enter-image')
    (directory / '.env').write_text(env_file)
    # 内核与适配包的子模块只放占位 pyproject，构建由假 uv 接管
    for package in SUBMODULES:
        (checkout / 'external' / package).mkdir(parents=True)
        (checkout / 'external' / package / 'pyproject.toml').write_text('占位')
    binaries = tmp_path / 'bin'
    binaries.mkdir()
    uv = binaries / 'uv'
    uv.write_text('''#!/bin/bash
set -eu
while [[ $# -gt 0 ]]; do
 case "$1" in
 --out-dir) mkdir -p "$2"; touch "$2/test.whl"; exit;;
 --output-file) echo 'locked-runtime-dependency' > "$2"; exit;;
 esac
 shift
done
''')
    docker = binaries / 'docker'
    docker.write_text('''#!/bin/bash
set -eu
echo "$*" >> "$DOCKER_CALLS"
if [[ "$1" == buildx && "$2" == build ]]; then
 context="${!#}"
 if find "$context" -name config.json | read -r; then exit 90; fi
 test -f "$context/requirements.txt"
 test -f "$context/wheels/test.whl"
fi
if [[ "$1" == push && "$PUSH_FAILS" == yes ]]; then exit 19; fi
''')
    uv.chmod(0o755)
    docker.chmod(0o755)
    return directory, binaries


def _run_deploy(tmp_path: Path, env_file: str, *, push_fails: bool = False,
                image: str | None = 'registry/example',
                missing_submodule: str | None = None) -> tuple[subprocess.CompletedProcess[str], Path]:
    """在隔离副本里跑发布脚本，返回结果与部署目录；可指定一个子模块模拟未初始化。"""
    directory, binaries = _prepare_checkout(tmp_path, env_file)
    if missing_submodule is not None:
        shutil.rmtree(directory.parent / 'external' / missing_submodule)
    env = {key: value for key, value in os.environ.items() if key != 'IMAGE'}
    env.update(PATH=f'{binaries}:{os.environ["PATH"]}', PUSH_FAILS='yes' if push_fails else 'no',
               VERSION='release-test', DOCKER_CALLS=str(tmp_path / 'docker-calls.log'))
    if image is not None:
        env['IMAGE'] = image
    result = subprocess.run(['bash', str(directory / 'deploy.sh')], env=env,
                            capture_output=True, text=True, check=False)
    return result, directory


@pytest.mark.parametrize('push_fails', [True, False])
def test_release_version_is_written_only_after_push(tmp_path: Path, push_fails: bool) -> None:
    """构建器隔离输入且成功发布后才替换 Compose 版本文件；其余部署配置项原样保留。"""
    result, directory = _run_deploy(
        tmp_path, 'VERSION=previous\nIMAGE=registry/example\nPROXY_NETWORK=proxy-test\n', push_fails=push_fails)
    assert (result.returncode != 0) == push_fails, result.stderr
    expected = 'previous' if push_fails else 'release-test'
    env_file = (directory / '.env').read_text()
    assert f'VERSION={expected}\n' in env_file
    assert 'PROXY_NETWORK=proxy-test\n' in env_file
    assert env_file.count('IMAGE=') == 1


def test_image_falls_back_to_env_file(tmp_path: Path) -> None:
    """环境变量没给 IMAGE 时，从 docker/.env 读镜像仓库。"""
    result, directory = _run_deploy(tmp_path, 'IMAGE=registry/from-env-file\n', image=None)
    assert result.returncode == 0, result.stderr
    assert 'IMAGE=registry/from-env-file\n' in (directory / '.env').read_text()
    assert 'registry/from-env-file:release-test' in (tmp_path / 'docker-calls.log').read_text()


def test_missing_image_stops_before_build(tmp_path: Path) -> None:
    """环境变量与 docker/.env 都没有 IMAGE 时直接报错，不带任何默认仓库去构建。"""
    result, _ = _run_deploy(tmp_path, 'PROXY_NETWORK=proxy-test\n', image=None)
    assert result.returncode == 2
    assert '需要 IMAGE' in result.stderr
    assert not (tmp_path / 'docker-calls.log').exists()


@pytest.mark.parametrize('package', SUBMODULES)
def test_missing_submodule_stops_before_build(tmp_path: Path, package: str) -> None:
    """子模块未初始化时直接报错，不打出缺内核的镜像。"""
    result, _ = _run_deploy(tmp_path, 'IMAGE=registry/example\n', missing_submodule=package)
    assert result.returncode == 2
    assert f'缺少子模块 external/{package}' in result.stderr
    assert not (tmp_path / 'docker-calls.log').exists()


def test_compose_requires_proxy_network_from_env() -> None:
    """Compose 的外部代理网络名必须由 .env 给出，不在仓库里写默认值。"""
    compose = (ROOT / 'docker/compose.yml').read_text()
    assert 'name: ${PROXY_NETWORK:?' in compose
    example = (ROOT / 'docker/.env.example').read_text()
    for key in ['IMAGE=', 'VERSION=', 'PROXY_NETWORK=']:
        assert key in example


def test_deploy_env_is_ignored_and_template_lists_server_keys() -> None:
    """服务器定位信息只放在被忽略的 docker/deploy.env，仓库只带占位模板。"""
    ignored = (ROOT / '.gitignore').read_text().splitlines()
    assert 'deploy.env' in ignored
    example = (ROOT / 'docker/deploy.env.example').read_text()
    for key in ['DEPLOY_HOST=', 'DEPLOY_SERVER_IP=', 'DEPLOY_PUBLIC_URL=', 'DEPLOY_SERVER_DIR=']:
        assert key in example
    # 模板只能用文档保留地址与示例域名
    assert 'DEPLOY_SERVER_IP=203.0.113.' in example
    assert 'example.com' in example


def _fake_uv_with_call_log(binaries: Path) -> None:
    """把假 uv 换成会记录每次调用参数与工作目录的版本。"""
    uv = binaries / 'uv'
    uv.write_text('''#!/bin/bash
set -eu
echo "$PWD :: $*" >> "$UV_CALLS"
out=""; file=""
while [[ $# -gt 0 ]]; do
 case "$1" in
 --out-dir) out="$2";;
 --output-file) file="$2";;
 esac
 shift
done
if [[ -n "$out" ]]; then mkdir -p "$out"; touch "$out/test.whl"; fi
if [[ -n "$file" ]]; then echo 'locked-runtime-dependency' > "$file"; fi
''')


def _deploy_with_uv_log(tmp_path: Path, **extra: str) -> tuple[subprocess.CompletedProcess[str], list[str]]:
    """跑发布脚本并返回假 uv 记录的调用行。"""
    directory, binaries = _prepare_checkout(tmp_path, 'IMAGE=registry/example\n')
    _fake_uv_with_call_log(binaries)
    env = {key: value for key, value in os.environ.items() if key != 'IMAGE'}
    env.update(PATH=f'{binaries}:{os.environ["PATH"]}', PUSH_FAILS='no', VERSION='release-test',
               DOCKER_CALLS=str(tmp_path / 'docker-calls.log'), UV_CALLS=str(tmp_path / 'uv-calls.log'), **extra)
    result = subprocess.run(['bash', str(directory / 'deploy.sh')], env=env,
                            capture_output=True, text=True, check=False)
    return result, (tmp_path / 'uv-calls.log').read_text().splitlines()


def test_deploy_builds_root_wheel_and_exports_without_project(tmp_path: Path) -> None:
    """镜像只构建仓库根的一个轮子；依赖导出排除项目本身，且不再引用 packages/。"""
    result, calls = _deploy_with_uv_log(tmp_path)
    assert result.returncode == 0, result.stderr
    assert not any('packages/' in call for call in calls)
    root_builds = [c for c in calls if ' build ' in c and '--wheel' in c and '/external/' not in c]
    assert len(root_builds) == 1
    assert root_builds[0].split(' :: ')[0].endswith('checkout')
    export = next(c for c in calls if ' export ' in c)
    assert '--no-emit-project' in export
    assert '--all-packages' not in export and '--no-emit-workspace' not in export


def test_load_mode_outputs_docker_without_push(tmp_path: Path) -> None:
    """OUTPUT_MODE=load 时只载入本地镜像，不推送。"""
    result, _ = _deploy_with_uv_log(tmp_path, OUTPUT_MODE='load')
    assert result.returncode == 0, result.stderr
    docker_calls = (tmp_path / 'docker-calls.log').read_text().splitlines()
    assert any(c.startswith('buildx build') and '--output type=docker' in c for c in docker_calls)
    assert not any(c.startswith('push') for c in docker_calls)


def test_docker_dir_has_no_packages_references() -> None:
    """docker/ 下的脚本与 Dockerfile 不再引用已不存在的 packages/ 目录。"""
    for path in (ROOT / 'docker').rglob('*'):
        if path.is_file() and path.suffix in {'', '.sh', '.py', '.yml', '.yaml', '.in', '.lock', '.Dockerfile'}:
            assert 'packages/' not in path.read_text(), path


def test_finance_image_installs_root_wheel() -> None:
    """财务镜像从白名单上下文里的根轮子安装，并带上 s3 依赖。"""
    dockerfile = (ROOT / 'docker/finance/Dockerfile').read_text()
    assert 'wheels/' in dockerfile and 'xuanpu' in dockerfile
    builder = (ROOT / 'docker/finance/build_image.py').read_text()
    assert '"--extra", "s3"' in builder
    assert 'packages' not in builder
    assert 'requirements.txt' in dockerfile and not (ROOT / 'docker/finance/requirements.lock').exists()


def test_office_sandbox_has_document_chart_deps_and_cjk_font() -> None:
    """办公沙盒带上文档、表格、画图依赖与中文字体。"""
    requirements = (ROOT / 'docker/office-requirements.in').read_text()
    for package in ('openpyxl==', 'python-docx==', 'matplotlib=='):
        assert package in requirements
    dockerfile = (ROOT / 'docker/office-sandbox.Dockerfile').read_text()
    assert 'fonts-noto-cjk' in dockerfile and '--no-install-recommends' in dockerfile


def test_finance_context_has_four_wheels_and_requirements(tmp_path: Path) -> None:
    """财务镜像上下文含根轮子、三个子模块轮子与导出的依赖清单，且不带仓库配置。"""
    import importlib.util
    spec = importlib.util.spec_from_file_location('build_image', ROOT / 'docker/finance/build_image.py')
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    checkout = tmp_path / 'checkout'
    (checkout / 'docker/finance').mkdir(parents=True)
    (checkout / 'docker/finance/Dockerfile').write_text('FROM scratch')
    (checkout / 'config.json').write_text('must-not-enter-image')
    for package in SUBMODULES:
        (checkout / 'external' / package).mkdir(parents=True)
        (checkout / 'external' / package / 'pyproject.toml').write_text('占位')
    binaries = tmp_path / 'bin'
    binaries.mkdir()
    uv = binaries / 'uv'
    uv.write_text('''#!/bin/bash
set -eu
echo "$*" >> "$UV_CALLS"
while [[ $# -gt 0 ]]; do
 case "$1" in
 --out-dir) mkdir -p "$2"; touch "$2/$(basename "${!#}").whl"; exit;;
 --output-file) echo locked > "$2"; exit;;
 esac
 shift
done
''')
    uv.chmod(0o755)
    context = tmp_path / 'context'
    context.mkdir()
    old_path = os.environ['PATH']
    os.environ.update(PATH=f'{binaries}:{old_path}', UV_CALLS=str(tmp_path / 'uv.log'))
    try:
        module.prepare_context(checkout, context)
    finally:
        os.environ['PATH'] = old_path
    assert sorted(p.name for p in (context / 'wheels').iterdir()) == sorted(
        ['checkout.whl', *(f'{name}.whl' for name in SUBMODULES)])
    assert (context / 'requirements.txt').read_text() == 'locked\n'
    assert not list(context.rglob('config.json'))
    export = next(c for c in (tmp_path / 'uv.log').read_text().splitlines() if c.startswith('export'))
    assert '--no-emit-project' in export and '--extra s3' in export
    (checkout / 'external/taifeng/pyproject.toml').unlink()
    with pytest.raises(SystemExit, match='缺少子模块 external/taifeng'):
        module.prepare_context(checkout, tmp_path)
