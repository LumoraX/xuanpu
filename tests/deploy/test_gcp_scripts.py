"""Google Cloud 测试服务器脚本：假 gcloud / docker 放进临时 PATH，只核对调用与幂等。"""
from __future__ import annotations

import datetime
import json
import os
import re
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
GCP = ROOT / 'deploy/gcp'
SCRIPTS = [GCP / name for name in ('lib.sh', 'provision.sh', 'deploy.sh', 'backup.sh', 'restore.sh')]
FILES = [GCP / 'files' / name for name in ('render_config.sh', 'startup.sh', 'install_units.sh',
                                                'ensure_app_role.sh')]
APP_PW = '0123456789abcdef' * 3
"""假的运行时角色口令（十六进制，与 openssl rand -hex 24 同形）。"""

# 假 gcloud：把每次调用记进 calls.log；describe/list 按状态目录里的标记判断，create 写标记。
FAKE_GCLOUD = r'''#!/usr/bin/env bash
echo "$*" >> "$FAKE_STATE/calls.log"
pos=(); display=""; filter=""
for a in "$@"; do
  case "$a" in
    --display-name=*) display="${a#*=}";;
    --filter=*displayName=*) filter="${a##*displayName=}";;
    -*) ;;
    *) pos+=("$a");;
  esac
done
if [ "${pos[0]:-}" = secrets ] && [ "${pos[1]:-}" = versions ]; then
  # 只授 secretAccessor 的服务账号：没有 versions.list 权限
  if [ "${pos[2]}" = list ]; then echo "ERROR: PERMISSION_DENIED: secretmanager.versions.list" >&2; exit 1; fi
  name=""; for a in "$@"; do case "$a" in --secret=*) name="${a#*=}";; esac; done
  f="$FAKE_SECRETS/$name"
  if [ -f "$FAKE_SECRETS/.deny-$name" ]; then echo "ERROR: PERMISSION_DENIED: access" >&2; exit 1; fi
  if [ -f "$f" ]; then cat "$f"; exit 0; fi
  echo "ERROR: NOT_FOUND: Secret [$name] not found or has no enabled versions" >&2; exit 1
fi
if [ "${pos[0]:-}" = projects ] && [ "${pos[1]:-}" = get-iam-policy ]; then
  cat "$FAKE_STATE/policy.json" 2>/dev/null || echo '{"etag": "BwX"}'; exit 0; fi
if [ "${pos[0]:-}" = projects ] && [ "${pos[1]:-}" = set-iam-policy ]; then
  cp "${pos[3]}" "$FAKE_STATE/policy.json"; exit 0; fi
if [ "${pos[0]:-} ${pos[1]:-}" = "storage ls" ]; then
  if [ -f "$FAKE_STATE/ls.out" ]; then cat "$FAKE_STATE/ls.out"; exit 0; fi
  echo "ERROR: (gcloud.storage.ls) One or more URLs matched no objects." >&2; exit 1; fi
if [ "${pos[0]:-} ${pos[1]:-} ${pos[2]:-}" = "storage buckets update" ] && [ -f "$FAKE_STATE/fail_update" ]; then
  echo "ERROR: transient failure" >&2; exit 1; fi
verb=""; idx=0
for i in "${!pos[@]}"; do
  case "${pos[$i]}" in describe|create|list|list-configs|add-iam-policy-binding|update|enable|add-metadata|ssh|scp|cp)
    verb="${pos[$i]}"; idx=$i; break;; esac
done
prefix="${pos[*]:0:$idx}"
target="${pos[$((idx+1))]:-}"; target="${target%%@*}"
[ -z "$target" ] && [ -n "$display" ] && target="$display"; [ -n "$filter" ] && target="$filter"
key="$prefix $target"
case "$verb" in
  describe|list|list-configs)
    if [ -f "$FAKE_STATE/res/${key//\//_}" ]; then
      for a in "$@"; do case "$a" in --format=value\(address\)) echo 203.0.113.10; exit 0;; --format=value\(name\)) echo projects/p/x/fake-id; exit 0;; esac; done
      exit 0
    fi
    if [ "$verb" = describe ]; then
      if [ -f "$FAKE_STATE/describe_error" ]; then echo "ERROR: PERMISSION_DENIED: nope" >&2; exit 1; fi
      echo "ERROR: (gcloud) NOT_FOUND: resource was not found" >&2; exit 1
    fi
    exit 0;;
  create) mkdir -p "$FAKE_STATE/res"; : > "$FAKE_STATE/res/${key//\//_}"; echo "$key" >> "$FAKE_STATE/creates.log";;
esac
exit 0
'''


def _fake(path: Path, body: str) -> None:
    """写一个假可执行文件。"""
    path.write_text(body)
    path.chmod(0o755)


@pytest.fixture
def env(tmp_path: Path) -> dict[str, str]:
    """假 PATH 与状态目录。"""
    bindir = tmp_path / 'bin'
    bindir.mkdir()
    state = tmp_path / 'state'
    state.mkdir()
    (tmp_path / 'secrets').mkdir()
    _fake(bindir / 'gcloud', FAKE_GCLOUD)
    # 假 docker：记录调用；pg_dump 输出一段字节，其余沉默
    _fake(bindir / 'docker', '#!/usr/bin/env bash\necho "docker $*" >> "$FAKE_STATE/docker.log"\n'
          'case "$*" in *pg_dump*) [ -n "${FAKE_EMPTY_DUMP:-}" ] || printf PGDUMP;; esac\ncat >/dev/null 2>&1 </dev/null || true\n')
    _fake(bindir / 'chown', '#!/usr/bin/env bash\necho "chown $*" >> "$FAKE_STATE/chown.log"\n')
    _fake(bindir / 'sleep', '#!/usr/bin/env bash\nexit 0\n')
    app_pw = tmp_path / 'app_db_password'
    app_pw.write_text(APP_PW + '\n')
    return {'PATH': f'{bindir}:/usr/bin:/bin:/usr/local/bin', 'FAKE_STATE': str(state),
            'FAKE_SECRETS': str(tmp_path / 'secrets'), 'HOME': str(tmp_path), 'TMPDIR': str(tmp_path),
            'XUANPU_APP_PG_PASSWORD_FILE': str(app_pw)}


def _run(script: Path, args: list[str], env: dict[str, str], extra: dict[str, str] | None = None
         ) -> subprocess.CompletedProcess[str]:
    """用干净的环境跑脚本（不继承宿主的 GCP_* 变量）。"""
    full = {k: v for k, v in os.environ.items() if not k.startswith(('GCP_', 'XUANPU_', 'ALERT_', 'BUCKET'))}
    full.update(env)
    full.update(extra or {})
    return subprocess.run(['bash', str(script), *args], env=full, capture_output=True, text=True, check=False)


PROVISION_ENV = {'GCP_PROJECT': 'demo-proj', 'XUANPU_DOMAIN': 'test.example.com', 'ALERT_EMAIL': 'ops@example.com',
                 'RETRY_SLEEP': '0'}


def _calls(env: dict[str, str]) -> list[str]:
    """读出假 gcloud 的调用日志。"""
    log = Path(env['FAKE_STATE']) / 'calls.log'
    return log.read_text().splitlines() if log.exists() else []


def test_syntax_ok() -> None:
    """全部脚本 bash -n 通过。"""
    for script in [*SCRIPTS, *FILES]:
        assert script.exists(), script
        assert subprocess.run(['bash', '-n', str(script)], check=False).returncode == 0, script


def test_scripts_use_strict_mode() -> None:
    """每个脚本都 set -euo pipefail。"""
    for script in [*SCRIPTS, *FILES]:
        assert 'set -euo pipefail' in script.read_text(), script


def test_provision_requires_project(env: dict[str, str]) -> None:
    """缺 GCP_PROJECT / XUANPU_DOMAIN / ALERT_EMAIL 任一项：退出 2，不调 gcloud。"""
    for missing in ('GCP_PROJECT', 'XUANPU_DOMAIN', 'ALERT_EMAIL'):
        extra = {k: v for k, v in PROVISION_ENV.items() if k != missing}
        result = _run(GCP / 'provision.sh', [], env, extra)
        assert result.returncode == 2, (missing, result.stderr)
        assert missing in result.stderr
    assert _calls(env) == []


def test_provision_twice_is_idempotent(env: dict[str, str]) -> None:
    """第一次每类资源一条 create；第二次零 create，只剩授权绑定与开通接口，退出 0。"""
    first = _run(GCP / 'provision.sh', [], env, PROVISION_ENV)
    assert first.returncode == 0, first.stderr
    creates = (Path(env['FAKE_STATE']) / 'creates.log').read_text().splitlines()
    kinds = ['iam service-accounts', 'storage buckets', 'secrets', 'compute addresses',
             'compute firewall-rules', 'compute networks', 'compute instances', 'monitoring channels',
             'monitoring uptime', 'monitoring policies']
    for kind in kinds:
        assert any(kind in line for line in creates), kind
    assert sum('secrets' in c for c in creates) == 5
    assert sum('firewall-rules' in c for c in creates) == 2
    assert sum('compute networks' in c for c in creates) == 2  # 网络与子网
    count_after_first = len(creates)
    calls_before = len(_calls(env))

    second = _run(GCP / 'provision.sh', [], env, PROVISION_ENV)
    assert second.returncode == 0, second.stderr
    assert len((Path(env['FAKE_STATE']) / 'creates.log').read_text().splitlines()) == count_after_first
    allowed = ('describe', 'list', 'add-iam-policy-binding', 'services enable', 'get-iam-policy',
               'buckets update')
    for line in _calls(env)[calls_before:]:
        assert any(word in line for word in allowed), line


def test_provision_resource_shapes(env: dict[str, str]) -> None:
    """虚拟机规格、系统镜像、OS Login、备份桶、五个空壳密钥与授权。"""
    assert _run(GCP / 'provision.sh', [], env, PROVISION_ENV).returncode == 0
    calls = _calls(env)
    vm = next(c for c in calls if 'instances create' in c)
    assert '--machine-type=e2-standard-2' in vm
    assert '--image-family=debian-12' in vm
    assert 'enable-oslogin=TRUE' in vm
    assert '--zone=asia-east1-b' in vm
    assert 'startup-script=' in vm
    for name in ('xuanpu-master-key', 'xuanpu-root-key-hash', 'xuanpu-google-client',
                 'xuanpu-feishu-app', 'xuanpu-smtp'):
        assert any(f'secrets create {name}' in c for c in calls), name
        bind = [c for c in calls if f'secrets add-iam-policy-binding {name}' in c]
        assert bind and 'roles/secretmanager.secretAccessor' in bind[0]
    bucket = [c for c in calls if 'buckets add-iam-policy-binding' in c]
    # 备份只建对象、恢复只读：objectCreator 加 objectViewer，没有能删对象的 objectAdmin
    assert any('roles/storage.objectCreator' in c for c in bucket)
    assert any('roles/storage.objectViewer' in c for c in bucket)
    assert not any('objectAdmin' in c for c in calls)
    assert any('--lifecycle-file=' in c for c in calls)
    assert any('buckets update' in c and '--retention-period=30d' in c for c in calls)
    # 服务账号只授这两类角色，没有项目级绑定
    assert not any('projects add-iam-policy-binding' in c for c in calls)


def test_zone_follows_region(env: dict[str, str]) -> None:
    """GCP_REGION 变了，缺省 zone 跟着变。"""
    assert _run(GCP / 'provision.sh', [], env, {**PROVISION_ENV, 'GCP_REGION': 'us-central1'}).returncode == 0
    vm = next(c for c in _calls(env) if 'instances create' in c)
    assert '--zone=us-central1-b' in vm


def test_firewall_ssh_only_from_iap(env: dict[str, str]) -> None:
    """22 端口只对 IAP 段开；80/443 对全网。"""
    assert _run(GCP / 'provision.sh', [], env, PROVISION_ENV).returncode == 0
    rules = [c for c in _calls(env) if 'firewall-rules create' in c]
    ssh = [c for c in rules if 'tcp:22' in c]
    assert len(ssh) == 1
    assert '--source-ranges=35.235.240.0/20' in ssh[0]
    assert '0.0.0.0/0' not in ssh[0]
    web = [c for c in rules if 'tcp:80,tcp:443' in c or 'tcp:80,443' in c]
    assert len(web) == 1 and '--source-ranges=0.0.0.0/0' in web[0]
    assert 'tcp:22' not in web[0]


def test_uptime_check_targets_healthz(env: dict[str, str]) -> None:
    """可用性检查打 https://域名/healthz，告警通道是邮件。"""
    assert _run(GCP / 'provision.sh', [], env, PROVISION_ENV).returncode == 0
    calls = _calls(env)
    up = next(c for c in calls if 'monitoring uptime create' in c)
    assert 'host=test.example.com' in up and '--path=/healthz' in up and '--protocol=https' in up
    ch = next(c for c in calls if 'channels create' in c)
    assert '--type=email' in ch and 'email_address=ops@example.com' in ch


def _backup_env(env: dict[str, str], tmp_path: Path) -> dict[str, str]:
    """备份脚本的目录与桶。"""
    data = tmp_path / 'data'
    data.mkdir()
    (data / 'a.txt').write_text('hello')
    return {**env, 'BUCKET': 'my-bucket', 'VM_NAME': 'xuanpu-test', 'XUANPU_DIR': str(tmp_path), 'XUANPU_DATA_DIR': str(data)}


def test_backup_uploads_dated_objects(env: dict[str, str], tmp_path: Path) -> None:
    """pg_dump 与 data_dir 打包两个对象，放在「日期/这次运行的时刻」下，先库后目录。

    桶只写不删（还有保留期）：同一天再跑一次不能覆盖，所以每次运行一个新目录。
    """
    result = _run(GCP / 'backup.sh', [], _backup_env(env, tmp_path))
    assert result.returncode == 0, result.stderr
    today = datetime.datetime.now(datetime.UTC).date().isoformat()
    cps = [c for c in _calls(env) if c.startswith('storage cp')]
    assert len(cps) == 2
    run = re.compile(rf'gs://my-bucket/xuanpu-test/{today}/(\d{{6}}Z)/(postgres\.dump|data\.tar\.gz)$')
    matches = [run.search(c) for c in cps]
    assert all(matches), cps
    assert [m.group(2) for m in matches if m] == ['postgres.dump', 'data.tar.gz']
    assert len({m.group(1) for m in matches if m}) == 1
    docker = (Path(env['FAKE_STATE']) / 'docker.log').read_text()
    assert 'pg_dump' in docker and '-Fc' in docker


def test_backup_requires_bucket(env: dict[str, str], tmp_path: Path) -> None:
    """没有 BUCKET：退出 2。"""
    benv = _backup_env(env, tmp_path)
    del benv['BUCKET']
    assert _run(GCP / 'backup.sh', [], benv).returncode == 2


def test_restore_argument_checks(env: dict[str, str], tmp_path: Path) -> None:
    """无参数、日期格式错、缺 BUCKET：都退出 2，且不调 gcloud。"""
    benv = _backup_env(env, tmp_path)
    assert _run(GCP / 'restore.sh', [], benv).returncode == 2
    assert _run(GCP / 'restore.sh', ['2026/11/30'], benv).returncode == 2
    assert _run(GCP / 'restore.sh', ['../etc'], benv).returncode == 2
    assert _run(GCP / 'restore.sh', ['2026-11-30', 'Bad_Name'], benv).returncode == 2
    no_bucket = {k: v for k, v in benv.items() if k != 'BUCKET'} | {'XUANPU_BACKUP_ENV': str(tmp_path / 'none.env')}
    assert _run(GCP / 'restore.sh', ['2026-11-30'], no_bucket).returncode == 2
    assert _calls(env) == []


def _listing(env: dict[str, str], bucket: str, vm: str, runs: list[str]) -> None:
    """让假 gcloud storage ls 列出这些次备份的 data.tar.gz（data.tar.gz 最后上传，在即完整）。"""
    lines = [f'gs://{bucket}/{vm}/2026-11-30/{run}/data.tar.gz' for run in runs]
    (Path(env['FAKE_STATE']) / 'ls.out').write_text('\n'.join(lines) + '\n')


def test_restore_without_backup_that_day_fails(env: dict[str, str], tmp_path: Path) -> None:
    """那天没有完整的备份：说清楚并失败，不下载、不动数据库。"""
    result = _run(GCP / 'restore.sh', ['2026-11-30'], _backup_env(env, tmp_path))
    assert result.returncode == 1
    assert '没有完整的备份' in result.stderr
    assert not [c for c in _calls(env) if c.startswith('storage cp')]
    assert not (Path(env['FAKE_STATE']) / 'docker.log').exists()


def test_restore_downloads_and_restores(env: dict[str, str], tmp_path: Path) -> None:
    """按日期下载两个对象，pg_restore 带 --clean --if-exists，数据目录被解开。"""
    benv = _backup_env(env, tmp_path)
    # 假 gcloud storage cp：把源文件内容伪造成目标文件
    cp_script = Path(env['PATH'].split(':')[0]) / 'gcloud'
    body = cp_script.read_text().replace(
        'verb=""; idx=0',
        'if [ "${pos[0]:-}" = storage ] && [ "${pos[1]:-}" = cp ]; then\n'
        '  case "${pos[3]}" in *data.tar.gz) mkdir -p "$FAKE_STATE/pk/data"; cp "$FAKE_STATE/calls.log" "$FAKE_STATE/pk/data/"; tar -czf "${pos[3]}" -C "$FAKE_STATE/pk" data ;; *) printf DUMP > "${pos[3]}";; esac\n'
        '  exit 0; fi\nverb=""; idx=0', 1)
    cp_script.write_text(body)
    _listing(env, 'my-bucket', 'xuanpu-test', ['010203Z', '235959Z'])
    result = _run(GCP / 'restore.sh', ['2026-11-30'], benv)
    assert result.returncode == 0, result.stderr
    cps = [c for c in _calls(env) if c.startswith('storage cp')]
    # 同一天有几次备份时用最晚完整的那次
    assert any('gs://my-bucket/xuanpu-test/2026-11-30/235959Z/postgres.dump' in c for c in cps)
    assert any('gs://my-bucket/xuanpu-test/2026-11-30/235959Z/data.tar.gz' in c for c in cps)
    docker = (Path(env['FAKE_STATE']) / 'docker.log').read_text()
    assert re.search(r'pg_restore .*--clean --if-exists', docker)
    assert 'up -d' in docker
    assert (Path(benv['XUANPU_DATA_DIR']) / 'calls.log').exists()


def test_render_config_builds_private_json(env: dict[str, str], tmp_path: Path) -> None:
    """从假密钥渲染出 0600 的 config.json；密钥值不出现在 gcloud 参数与输出里。"""
    secrets = Path(env['FAKE_SECRETS'])
    master = 'QUJDREVGR0hJSktMTU5PUFFSU1RVVldYWVowMTIzNDU='
    (secrets / 'xuanpu-master-key').write_text(master)
    (secrets / 'xuanpu-root-key-hash').write_text('a' * 64)
    (secrets / 'xuanpu-smtp').write_text(json.dumps({'smtp': {'host': 'mail.example.com'}}))
    run_dir = tmp_path / 'run'
    pwfile = tmp_path / 'pw'
    pwfile.write_text('s3cret-pw\n')
    envfile = tmp_path / 'env'
    envfile.write_text('XUANPU_DOMAIN=test.example.com\n')
    extra = {'XUANPU_RUN_DIR': str(run_dir), 'XUANPU_PG_PASSWORD_FILE': str(pwfile),
             'XUANPU_ENV_FILE': str(envfile)}
    result = _run(GCP / 'files/render_config.sh', [], env, extra)
    assert result.returncode == 0, result.stderr
    out = run_dir / 'config.json'
    assert oct(out.stat().st_mode & 0o777) == '0o600'
    cfg = json.loads(out.read_text())
    assert cfg['master_keys'] == {'k1': master} and cfg['primary_master_key'] == 'k1'
    assert cfg['root_key_hash'] == 'a' * 64
    assert cfg['public_url'] == 'https://test.example.com'
    assert 's3cret-pw' in cfg['control_plane']['postgres']['dsn']
    assert cfg['smtp'] == {'host': 'mail.example.com'}
    for text in (result.stdout, result.stderr, '\n'.join(_calls(env))):
        assert master not in text and 's3cret-pw' not in text
    assert not [p for p in run_dir.iterdir() if p.name != 'config.json']


def test_render_config_fails_without_required_secret(env: dict[str, str], tmp_path: Path) -> None:
    """主密钥还没填：渲染失败，不留半成品配置。"""
    run_dir = tmp_path / 'run'
    pwfile = tmp_path / 'pw'
    pwfile.write_text('x')
    envfile = tmp_path / 'env'
    envfile.write_text('XUANPU_DOMAIN=test.example.com\n')
    extra = {'XUANPU_RUN_DIR': str(run_dir), 'XUANPU_PG_PASSWORD_FILE': str(pwfile),
             'XUANPU_ENV_FILE': str(envfile)}
    result = _run(GCP / 'files/render_config.sh', [], env, extra)
    assert result.returncode != 0
    assert not (run_dir / 'config.json').exists()


def test_deploy_argument_check(env: dict[str, str]) -> None:
    """deploy.sh 缺版本或缺环境变量：退出 2。"""
    assert _run(GCP / 'deploy.sh', [], env, PROVISION_ENV).returncode == 2
    assert _run(GCP / 'deploy.sh', ['v1'], env, {k: v for k, v in PROVISION_ENV.items() if k != 'GCP_PROJECT'}
                ).returncode == 2


def test_deploy_runs_pull_migrate_up_in_order(env: dict[str, str]) -> None:
    """经 IAP SSH：先拉镜像、再迁移、最后 up -d。"""
    extra = {**PROVISION_ENV, 'XUANPU_IMAGE': 'reg.example.com/xuanpu'}
    result = _run(GCP / 'deploy.sh', ['v1.2.3'], env, extra)
    assert result.returncode == 0, result.stderr
    ssh = [c for c in _calls(env) if 'compute ssh' in c]
    assert ssh and all('--tunnel-through-iap' in c for c in ssh)
    assert '.startup-done' in ssh[0]  # 先等启动脚本
    # --command 是多行脚本，日志里占多行，所以取整份日志从 ssh 起的文本
    joined = '\n'.join(_calls(env)[_calls(env).index(ssh[1]):])
    assert joined.index('pull') < joined.index('run --rm migrate') < joined.index('up -d\n')
    # 第一版的运行时角色：数据库健康之后、迁移之前建
    assert (joined.index('pull') < joined.index('up -d --wait postgres')
            < joined.index('ensure_app_role.sh') < joined.index('run --rm migrate'))
    assert 'v1.2.3' in joined


def test_compose_overlay_shape() -> None:
    """compose.gcp.yml 含 caddy，配置挂载指向 /run/xuanpu/config.json 的宿主路径。"""
    text = (GCP / 'files/compose.gcp.yml').read_text()
    assert 'caddy:' in text and '"80:80"' in text and '"443:443"' in text
    assert 'source: /run/xuanpu/config.json' in text and 'create_host_path: false' in text
    caddy = (GCP / 'files/Caddyfile').read_text()
    assert 'reverse_proxy xuanpu-platform:8420' in caddy and '/legal/' in caddy and 'try_files {path} {path}.md' in caddy


def test_timer_runs_daily_0330() -> None:
    """备份定时器每天 03:30。"""
    assert '03:30' in (GCP / 'files/xuanpu-backup.timer').read_text()


def test_config_service_not_required_by_docker() -> None:
    """配置单元只排在 docker 之前，不被 docker 依赖，重渲染不会牵动 docker。"""
    unit = (GCP / 'files/xuanpu-config.service').read_text()
    assert 'Before=docker.service' in unit and 'RequiredBy' not in unit
    assert 'WantedBy=multi-user.target' in unit


def test_network_is_dedicated(env: dict[str, str]) -> None:
    """虚拟机与防火墙都在专用网络，没有任何规则对别处开 22。"""
    assert _run(GCP / 'provision.sh', [], env, PROVISION_ENV).returncode == 0
    calls = _calls(env)
    assert any('networks create xuanpu-net' in c and '--subnet-mode=custom' in c for c in calls)
    vm = next(c for c in calls if 'instances create' in c)
    assert '--network=xuanpu-net' in vm and '--subnet=xuanpu-subnet' in vm
    rules = [c for c in calls if 'firewall-rules create' in c]
    assert rules and all('--network=xuanpu-net' in c for c in rules)
    assert not any('network=default' in c for c in calls)
    for c in rules:
        if 'tcp:22' in c:
            assert '--source-ranges=35.235.240.0/20' in c


def test_retention_reapplied_every_run(env: dict[str, str]) -> None:
    """保留策略每次运行都重设（幂等），中途失败的下一次补上；被攻破的虚拟机删不掉备份。"""
    assert _run(GCP / 'provision.sh', [], env, PROVISION_ENV).returncode == 0
    assert _run(GCP / 'provision.sh', [], env, PROVISION_ENV).returncode == 0
    assert len([c for c in _calls(env) if '--retention-period=30d' in c]) == 2


def test_lifecycle_retried_after_partial_failure(env: dict[str, str]) -> None:
    """桶建好但第一次设生命周期失败：下一次运行补上。"""
    state = Path(env['FAKE_STATE'])
    (state / 'fail_update').write_text('')
    assert _run(GCP / 'provision.sh', [], env, PROVISION_ENV).returncode != 0
    (state / 'fail_update').unlink()
    before = len([c for c in _calls(env) if '--lifecycle-file=' in c])
    assert _run(GCP / 'provision.sh', [], env, PROVISION_ENV).returncode == 0
    assert len([c for c in _calls(env) if '--lifecycle-file=' in c]) > before


def test_vm_name_configurable(env: dict[str, str]) -> None:
    """XUANPU_VM_NAME 让同一项目能再开一台（恢复演练）。"""
    assert _run(GCP / 'provision.sh', [], env, PROVISION_ENV).returncode == 0
    assert _run(GCP / 'provision.sh', [], env, {**PROVISION_ENV, 'XUANPU_VM_NAME': 'xuanpu-restore'}).returncode == 0
    vms = [c for c in _calls(env) if 'instances create' in c]
    assert len(vms) == 2 and 'instances create xuanpu-restore' in vms[1]


def test_audit_logs_merge_is_idempotent(env: dict[str, str]) -> None:
    """数据访问审计日志：第一次写回策略，第二次不再 set-iam-policy。"""
    assert _run(GCP / 'provision.sh', [], env, PROVISION_ENV).returncode == 0
    sets = [c for c in _calls(env) if 'set-iam-policy' in c]
    assert len(sets) == 1
    policy = json.loads((Path(env['FAKE_STATE']) / 'policy.json').read_text())
    by_service = {c['service']: {x['logType'] for x in c['auditLogConfigs']} for c in policy['auditConfigs']}
    assert set(by_service) == {'iap.googleapis.com', 'oslogin.googleapis.com',
                               'secretmanager.googleapis.com', 'compute.googleapis.com'}
    assert all(v == {'ADMIN_READ', 'DATA_READ', 'DATA_WRITE'} for v in by_service.values())
    assert _run(GCP / 'provision.sh', [], env, PROVISION_ENV).returncode == 0
    assert len([c for c in _calls(env) if 'set-iam-policy' in c]) == 1


def test_describe_error_other_than_not_found_is_fatal(env: dict[str, str]) -> None:
    """describe 因权限失败：不去创建，直接失败。"""
    (Path(env['FAKE_STATE']) / 'describe_error').write_text('')
    result = _run(GCP / 'provision.sh', [], env, PROVISION_ENV)
    assert result.returncode != 0
    assert not (Path(env['FAKE_STATE']) / 'creates.log').exists()


def test_deploy_validates_domain_and_image(env: dict[str, str]) -> None:
    """域名与镜像含引号、空格等：退出 2，不调 gcloud。"""
    base = {**PROVISION_ENV, 'XUANPU_IMAGE': 'reg.example.com/xuanpu'}
    assert _run(GCP / 'deploy.sh', ['v1'], env, {**base, 'XUANPU_IMAGE': "x'; rm -rf /"}).returncode == 2
    assert _run(GCP / 'deploy.sh', ['v1'], env, {**base, 'XUANPU_DOMAIN': 'a b;c'}).returncode == 2
    assert _calls(env) == []


def test_backup_fails_on_empty_dump(env: dict[str, str], tmp_path: Path) -> None:
    """pg_dump 输出为空：失败，不上传。"""
    result = _run(GCP / 'backup.sh', [], _backup_env(env, tmp_path), {'FAKE_EMPTY_DUMP': '1'})
    assert result.returncode != 0
    assert not [c for c in _calls(env) if c.startswith('storage cp')]


def test_restore_reads_bucket_from_env_file(env: dict[str, str], tmp_path: Path) -> None:
    """没给 BUCKET 时读 backup.env；到下载那一步才会调 gcloud。"""
    benv = _backup_env(env, tmp_path)
    del benv['BUCKET']
    (tmp_path / 'backup.env').write_text('BUCKET=from-file\n')
    _listing(env, 'from-file', 'xuanpu-test', ['010203Z'])
    _run(GCP / 'restore.sh', ['2026-11-30'], benv, {'XUANPU_BACKUP_ENV': str(tmp_path / 'backup.env')})
    assert any('gs://from-file/xuanpu-test/2026-11-30/010203Z/postgres.dump' in c for c in _calls(env))


def test_render_config_optional_unset_is_skipped(env: dict[str, str], tmp_path: Path) -> None:
    """可选密钥没有版本（NOT_FOUND）：跳过并渲染成功；不需要 versions.list 权限。"""
    secrets = Path(env['FAKE_SECRETS'])
    (secrets / 'xuanpu-master-key').write_text('QUJDREVGR0hJSktMTU5PUFFSU1RVVldYWVowMTIzNDU=')
    (secrets / 'xuanpu-root-key-hash').write_text('b' * 64)
    result = _render(env, tmp_path)
    assert result.returncode == 0, result.stderr
    assert '跳过' in result.stderr
    assert not any('versions list' in c for c in _calls(env))


def test_render_config_optional_other_error_is_fatal(env: dict[str, str], tmp_path: Path) -> None:
    """可选密钥读取因权限失败：不当成“没设置”，渲染失败且不留配置。"""
    secrets = Path(env['FAKE_SECRETS'])
    (secrets / 'xuanpu-master-key').write_text('QUJDREVGR0hJSktMTU5PUFFSU1RVVldYWVowMTIzNDU=')
    (secrets / 'xuanpu-root-key-hash').write_text('b' * 64)
    (secrets / '.deny-xuanpu-smtp').write_text('')
    result = _render(env, tmp_path)
    assert result.returncode != 0
    assert 'PERMISSION_DENIED' in result.stderr
    assert not (tmp_path / 'run' / 'config.json').exists()


def _render(env: dict[str, str], tmp_path: Path) -> subprocess.CompletedProcess[str]:
    """跑 render_config.sh（运行目录、口令文件、.env 都在临时目录）。"""
    pwfile = tmp_path / 'pw'
    pwfile.write_text('pw')
    envfile = tmp_path / 'env'
    envfile.write_text('XUANPU_DOMAIN=test.example.com\n')
    return _run(GCP / 'files/render_config.sh', [], env, {
        'XUANPU_RUN_DIR': str(tmp_path / 'run'), 'XUANPU_PG_PASSWORD_FILE': str(pwfile),
        'XUANPU_ENV_FILE': str(envfile)})


def test_restore_takes_source_vm_name(env: dict[str, str], tmp_path: Path) -> None:
    """第二个参数指定备份来自哪台虚拟机。"""
    _listing(env, 'my-bucket', 'xuanpu-prod', ['010203Z'])
    _run(GCP / 'restore.sh', ['2026-11-30', 'xuanpu-prod'], _backup_env(env, tmp_path))
    assert any('gs://my-bucket/xuanpu-prod/2026-11-30/010203Z/postgres.dump' in c for c in _calls(env))


def test_drill_vm_does_not_back_up(env: dict[str, str]) -> None:
    """XUANPU_BACKUP=off 传到远端的 install_units.sh；取值非法则退出 2。"""
    base = {**PROVISION_ENV, 'XUANPU_IMAGE': 'reg.example.com/xuanpu', 'XUANPU_VM_NAME': 'xuanpu-drill'}
    assert _run(GCP / 'deploy.sh', ['v1'], env, {**base, 'XUANPU_BACKUP': 'off'}).returncode == 0
    text = '\n'.join(_calls(env))
    assert "'v1' 'demo-proj-xuanpu-backup' 'off' 'xuanpu-drill'" in text
    assert _run(GCP / 'deploy.sh', ['v1'], env, {**base, 'XUANPU_BACKUP': 'maybe'}).returncode == 2


def test_install_units_backup_switch() -> None:
    """install_units.sh：on 才启用定时器，off 则关掉；参数个数固定。"""
    text = (GCP / 'files/install_units.sh').read_text()
    assert 'systemctl enable --now xuanpu-backup.timer' in text
    assert 'systemctl disable --now xuanpu-backup.timer' in text
    assert subprocess.run(['bash', str(GCP / 'files/install_units.sh'), 'a', 'b', 'c', 'd'],
                          capture_output=True, check=False).returncode == 2


def test_vm_name_max_63(env: dict[str, str]) -> None:
    """虚拟机名超过 63 个字符：退出 2。"""
    assert _run(GCP / 'provision.sh', [], env, {**PROVISION_ENV, 'XUANPU_VM_NAME': 'a' * 64}).returncode == 2
    assert _run(GCP / 'provision.sh', [], env, {**PROVISION_ENV, 'XUANPU_VM_NAME': 'a' * 63}).returncode == 0


# ---- 第一版：核心存储的两个数据库角色（终审重要问题 3） ----


def test_render_config_enables_v1_with_two_roles(env: dict[str, str], tmp_path: Path) -> None:
    """渲染出的配置开着第一版，核心存储的运行时与迁移连接串用不同角色；不开 test_auth；口令不进参数。"""
    from server.kernel.config import load_config

    secrets = Path(env['FAKE_SECRETS'])
    (secrets / 'xuanpu-master-key').write_text('QUJDREVGR0hJSktMTU5PUFFSU1RVVldYWVowMTIzNDU=')
    (secrets / 'xuanpu-root-key-hash').write_text('c' * 64)
    result = _render(env, tmp_path)
    assert result.returncode == 0, result.stderr
    cfg = json.loads((tmp_path / 'run' / 'config.json').read_text())
    core = cfg['v1']['core']
    assert cfg['v1']['enabled'] is True and 'test_auth' not in cfg['v1']
    assert core['backend'] == 'postgres'
    assert core['postgres_dsn'].startswith(f'postgresql://xuanpu_app:{APP_PW}@')
    assert core['postgres_migrate_dsn'].startswith('postgresql://xuanpu:pw@')
    assert core['postgres_migrate_dsn'] == cfg['control_plane']['postgres']['dsn']
    for text in (result.stdout, result.stderr, '\n'.join(_calls(env))):
        assert APP_PW not in text
    # 渲染结果能被平台的配置加载接受
    config = load_config(tmp_path / 'run' / 'config.json', variables={})
    assert config.v1.enabled and not config.v1.test_auth
    assert config.v1.core.postgres_dsn != config.v1.core.postgres_migrate_dsn


def test_render_config_needs_app_password(env: dict[str, str], tmp_path: Path) -> None:
    """运行时角色的口令文件缺了：渲染失败，不留配置。"""
    secrets = Path(env['FAKE_SECRETS'])
    (secrets / 'xuanpu-master-key').write_text('QUJDREVGR0hJSktMTU5PUFFSU1RVVldYWVowMTIzNDU=')
    (secrets / 'xuanpu-root-key-hash').write_text('c' * 64)
    Path(env['XUANPU_APP_PG_PASSWORD_FILE']).unlink()
    assert _render(env, tmp_path).returncode != 0
    assert not (tmp_path / 'run' / 'config.json').exists()


def _role_env(env: dict[str, str], tmp_path: Path) -> dict[str, str]:
    """跑 ensure_app_role.sh 的环境：假 docker 记下参数与标准输入。"""
    bindir = Path(env['PATH'].split(':')[0])
    _fake(bindir / 'docker', '#!/usr/bin/env bash\necho "docker $*" >> "$FAKE_STATE/docker.log"\n'
          'cat > "$FAKE_STATE/psql.stdin"\n')
    compose = tmp_path / 'compose'
    compose.mkdir(exist_ok=True)
    return {**env, 'XUANPU_COMPOSE_DIR': str(compose)}


def test_app_role_sql_is_safe_and_idempotent(env: dict[str, str], tmp_path: Path) -> None:
    """建角色：不是超级用户、没有 BYPASSRLS；不存在才建；授权照运维手册；口令经标准输入，不进参数。"""
    role_env = _role_env(env, tmp_path)
    state = Path(env['FAKE_STATE'])
    for _ in range(2):
        result = _run(GCP / 'files/ensure_app_role.sh', [], role_env)
        assert result.returncode == 0, result.stderr
    argv = (state / 'docker.log').read_text()
    assert argv.count('compose exec -T postgres psql -v ON_ERROR_STOP=1') == 2
    assert APP_PW not in argv and APP_PW not in result.stdout + result.stderr
    sql = (state / 'psql.stdin').read_text()
    assert f'\\set app_password {APP_PW}' in sql
    assert re.search(r"IF NOT EXISTS \(SELECT FROM pg_roles WHERE rolname = 'xuanpu_app'\)", sql)
    assert 'CREATE ROLE xuanpu_app LOGIN NOSUPERUSER NOBYPASSRLS;' in sql
    assert "ALTER ROLE xuanpu_app WITH LOGIN NOSUPERUSER NOBYPASSRLS PASSWORD :'app_password';" in sql
    assert 'GRANT USAGE ON SCHEMA public TO xuanpu_app;' in sql
    flat = ' '.join(sql.split())
    for grant in ('GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO xuanpu_app',
                  'GRANT USAGE, SELECT ON SEQUENCES TO xuanpu_app',
                  'GRANT EXECUTE ON FUNCTIONS TO xuanpu_app'):
        assert f'ALTER DEFAULT PRIVILEGES FOR ROLE xuanpu IN SCHEMA public {grant};' in flat
    assert 'SUPERUSER' not in sql.replace('NOSUPERUSER', '')
    assert 'BYPASSRLS' not in sql.replace('NOBYPASSRLS', '')


def test_app_role_refuses_bad_password_file(env: dict[str, str], tmp_path: Path) -> None:
    """口令文件缺了或不是十六进制：不碰数据库。"""
    role_env = _role_env(env, tmp_path)
    pw = Path(env['XUANPU_APP_PG_PASSWORD_FILE'])
    pw.write_text("x'; DROP ROLE xuanpu; --\n")
    assert _run(GCP / 'files/ensure_app_role.sh', [], role_env).returncode == 1
    pw.unlink()
    assert _run(GCP / 'files/ensure_app_role.sh', [], role_env).returncode == 1
    assert not (Path(env['FAKE_STATE']) / 'docker.log').exists()


def test_app_password_generated_once() -> None:
    """运行时角色的口令只在不存在时生成、0600：开机（startup.sh）与部署（install_units.sh）都补。"""
    for name in ('startup.sh', 'install_units.sh'):
        text = (GCP / 'files' / name).read_text()
        assert 'if [ ! -f /etc/xuanpu/app_db_password ]; then' in text, name
        assert '(umask 077; openssl rand -hex 24 > /etc/xuanpu/app_db_password)' in text, name
        assert 'chmod 0600 /etc/xuanpu/app_db_password' in text, name


# ---- Debian 上装玄圃自己的 AppArmor 配置（沙盒不落到 docker-default） ----


def test_debian_apparmor_profile_is_valid_for_apparmor3() -> None:
    """Debian 12 用的配置：名字是 xuanpu-platform，没有 AppArmor 4 才认的 abi 4.0 与 userns 规则，放开 mount。"""
    text = (GCP / 'files/xuanpu-platform.debian.apparmor').read_text()
    rules = [line.split('#', 1)[0].strip() for line in text.splitlines()]
    body = '\n'.join(rule for rule in rules if rule)
    assert 'profile xuanpu-platform' in body
    assert 'abi <abi/4.0>' not in body and 'userns' not in body
    assert 'flags=(unconfined)' not in body  # AppArmor 3.0 的解析器不认这个标志
    for rule in ('mount,', 'umount,', 'pivot_root,', 'capability,', 'file,'):
        assert rule in rules, rule
    assert 'deny' not in body


def test_install_units_loads_profile_before_compose_up() -> None:
    """install_units.sh 把配置装进 /etc/apparmor.d 并 apparmor_parser -r；deploy.sh 先跑它再起容器。"""
    text = (GCP / 'files/install_units.sh').read_text()
    assert ('install -m 0644 "$HERE/xuanpu-platform.debian.apparmor" /etc/apparmor.d/xuanpu-platform'
            in text)
    assert 'apparmor_parser -r /etc/apparmor.d/xuanpu-platform' in text
    remote = (GCP / 'deploy.sh').read_text()
    assert remote.index('install_units.sh') < remote.index('docker compose up')
    assert remote.index('install_units.sh') < remote.index('docker compose run --rm migrate')
    startup = (GCP / 'files/startup.sh').read_text()
    assert 'apt-get install -y apparmor apparmor-utils' in startup
    assert (startup.index('apt-get install -y apparmor apparmor-utils')
            < startup.index('"$BASE/gcp/files/install_units.sh" '))


def test_overlay_keeps_base_security_opt() -> None:
    """叠加文件不再改 security_opt：基础 compose 的 apparmor:xuanpu-platform 照常生效。"""
    import yaml

    overlay = yaml.safe_load((GCP / 'files/compose.gcp.yml').read_text())
    for service in overlay['services'].values():
        assert 'security_opt' not in service
    assert '!override' not in (GCP / 'files/compose.gcp.yml').read_text()
    base = (ROOT / 'docker/compose.yml').read_text()
    assert 'apparmor:xuanpu-platform' in base
