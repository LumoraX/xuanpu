"""一条命令安装脚本：假的 curl、uv、xuanpu 放进临时 PATH，只核对调用顺序与参数。"""
from __future__ import annotations

import os
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / 'deploy/install.sh'
WHEELS = 'xuanpu-0.1.0-py3-none-any.whl\ntaifeng-0.2.0-py3-none-any.whl\n' \
         'taifeng_sandbox-0.2.0-py3-none-any.whl\ntaifeng_stores-0.2.0-py3-none-any.whl\n'


def _fake(path: Path, body: str) -> None:
    """写一个假可执行文件。"""
    path.write_text('#!/bin/sh\n' + body)
    path.chmod(0o755)


def _setup(tmp_path: Path, *, with_uv: bool, uv_fails: bool = False) -> tuple[dict[str, str], Path]:
    """搭假 PATH，返回环境与调用日志路径。"""
    bindir = tmp_path / 'bin'
    bindir.mkdir()
    log = tmp_path / 'calls.log'
    # 假 curl：-o 写文件；安装 uv 的地址给出创建假 uv 的脚本；wheels.txt 给清单
    _fake(bindir / 'curl', f'''echo "curl $*" >> "$CALLS"
out=""; url=""
while [ $# -gt 0 ]; do
  case "$1" in -o) out="$2"; shift;; -*) ;; *) url="$1";; esac
  shift
done
case "$url" in
  *wheels.txt) body='{WHEELS.replace(chr(10), "\\n")}';;
  *astral.sh*) body='printf "#!/bin/sh\\necho \\"uv \\$*\\" >> \\"\\$CALLS\\"\\n" > "{bindir}/uv"; chmod +x "{bindir}/uv"';;
  *) body='';;
esac
if [ -n "$out" ]; then printf '%b' "$body" > "$out"; else printf '%b' "$body"; fi
''')
    if with_uv:
        _fake(bindir / 'uv', 'echo "uv $*" >> "$CALLS"\n' + ('exit 7\n' if uv_fails else ''))
    _fake(bindir / 'xuanpu', 'echo "xuanpu $*" >> "$CALLS"\n')
    env = {'PATH': f'{bindir}:/usr/bin:/bin', 'CALLS': str(log), 'HOME': str(tmp_path), 'TMPDIR': str(tmp_path),
           'XUANPU_RELEASE_URL': 'https://rel.example/dl'}
    return env, log


def _run(env: dict[str, str]) -> subprocess.CompletedProcess[str]:
    """用 sh 跑脚本（curl | sh 的形态）。"""
    return subprocess.run(['sh', str(SCRIPT)], env={**os.environ, **env}, capture_output=True,
                          text=True, check=False)


def test_syntax_ok() -> None:
    """bash 与 sh 的语法检查都通过。"""
    for shell in ('bash', 'sh'):
        assert subprocess.run([shell, '-n', str(SCRIPT)], check=False).returncode == 0


def test_installs_uv_then_wheels_then_up(tmp_path: Path) -> None:
    """没有 uv：先装 uv，再按清单装四个轮子，最后 xuanpu up 带透传参数。"""
    env, log = _setup(tmp_path, with_uv=False)
    env['XUANPU_UP_ARGS'] = '--port 9000'
    result = _run(env)
    assert result.returncode == 0, result.stderr
    calls = log.read_text().splitlines()
    assert calls[0].startswith('curl') and 'astral.sh/uv/install.sh' in calls[0]
    install = next(c for c in calls if c.startswith('uv tool install'))
    for name in ('xuanpu-0.1.0', 'taifeng-0.2.0', 'taifeng_sandbox-0.2.0', 'taifeng_stores-0.2.0'):
        assert f'https://rel.example/dl/{name}-py3-none-any.whl' in install
    assert install.count('--with') == 3
    assert any('rel.example/dl/wheels.txt' in c for c in calls)
    assert calls[-1] == 'xuanpu up --port 9000'


def test_existing_uv_skips_installer(tmp_path: Path) -> None:
    """已有 uv 时不调 uv 安装器。"""
    env, log = _setup(tmp_path, with_uv=True)
    assert _run(env).returncode == 0
    assert 'astral.sh' not in log.read_text()


def test_uv_failure_stops_before_up(tmp_path: Path) -> None:
    """uv 失败：非零退出，不执行 xuanpu up。"""
    env, log = _setup(tmp_path, with_uv=True, uv_fails=True)
    result = _run(env)
    assert result.returncode != 0
    assert 'xuanpu up' not in log.read_text()


def test_wheels_download_failure_stops(tmp_path: Path) -> None:
    """下载 wheels.txt 失败：非零退出，不执行 xuanpu up。"""
    env, log = _setup(tmp_path, with_uv=True)
    # 用会对 wheels.txt 失败的 curl 覆盖假 curl
    _fake(tmp_path / 'bin/curl', 'echo "curl $*" >> "$CALLS"\nexit 22\n')
    assert _run(env).returncode != 0
    assert 'xuanpu up' not in log.read_text()


def test_missing_wheel_in_list_stops(tmp_path: Path) -> None:
    """清单缺一个轮子：非零退出，不装也不起。"""
    env, log = _setup(tmp_path, with_uv=True)
    curl = (tmp_path / 'bin/curl').read_text().replace('taifeng_stores-0.2.0-py3-none-any.whl\\n', '')
    (tmp_path / 'bin/curl').write_text(curl)
    result = _run(env)
    assert result.returncode != 0 and 'taifeng_stores' in result.stderr
    assert 'xuanpu up' not in log.read_text()
