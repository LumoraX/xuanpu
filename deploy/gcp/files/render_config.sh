#!/usr/bin/env bash
# 开机时从 Secret Manager 取密钥，渲染 /run/xuanpu/config.json（tmpfs，0600，属主 10001）。
# 密钥只经文件与标准输入流转，不出现在命令行参数、日志或 ps 里。
# 第一版开着：核心存储用 Postgres 的两个角色——运行时 xuanpu_app（不是超级用户、没有 BYPASSRLS），
# 迁移用 Compose 的超级用户 xuanpu；旧控制面仍用 xuanpu。不开 v1.test_auth。
# 测试用的环境变量：XUANPU_RUN_DIR、XUANPU_ENV_FILE、XUANPU_PG_PASSWORD_FILE、XUANPU_APP_PG_PASSWORD_FILE。
set -euo pipefail

RUN_DIR="${XUANPU_RUN_DIR:-/run/xuanpu}"
ENV_FILE="${XUANPU_ENV_FILE:-/opt/xuanpu/docker/.env}"
PG_PASSWORD_FILE="${XUANPU_PG_PASSWORD_FILE:-/opt/xuanpu/docker/secrets/postgres_password}"
APP_PASSWORD_FILE="${XUANPU_APP_PG_PASSWORD_FILE:-/etc/xuanpu/app_db_password}"
umask 077
mkdir -p "$RUN_DIR"
chmod 0755 "$RUN_DIR"
# 工作目录建在 tmpfs 上，退出时一律清掉。
WORK="$(mktemp -d "$RUN_DIR/.work.XXXXXX")"
trap 'rm -rf "$WORK"' EXIT

# 服务账号只有 secretAccessor（没有 versions.list），所以只用 access。
# 必填密钥取不到就失败；可选密钥只有错误明确是“不存在 / 没有启用的版本”才跳过，其他错误一律失败。
fetch_required() {
  gcloud secrets versions access latest --secret="$1" > "$WORK/$1"
}
fetch_optional() {
  local err="$WORK/err.$1"
  if gcloud secrets versions access latest --secret="$1" > "$WORK/$1" 2> "$err"; then
    rm -f "$err"
    return 0
  fi
  rm -f "$WORK/$1"
  if grep -Eiq 'NOT_FOUND|no enabled versions|has no versions|was not found' "$err"; then
    echo "[render_config] 密钥 $1 还没有可用版本，跳过（对应连接不会启用）" >&2
    rm -f "$err"
    return 0
  fi
  echo "[render_config] 读取密钥 $1 失败：" >&2
  cat "$err" >&2
  return 1
}
fetch_required xuanpu-master-key
fetch_required xuanpu-root-key-hash
for name in xuanpu-google-client xuanpu-feishu-app xuanpu-smtp; do
  fetch_optional "$name"
done

DOMAIN="$(sed -n 's/^XUANPU_DOMAIN=//p' "$ENV_FILE" | head -n 1)"
if [ -z "$DOMAIN" ]; then
  echo "[render_config] $ENV_FILE 里没有 XUANPU_DOMAIN" >&2
  exit 1
fi

# 路径放在参数里，值都从文件读；可选密钥是 JSON 对象，整体合并进配置顶层。
python3 -I - "$WORK" "$DOMAIN" "$PG_PASSWORD_FILE" "$APP_PASSWORD_FILE" <<'PY'
import json
import pathlib
import sys
import urllib.parse

work, domain, pw_path = pathlib.Path(sys.argv[1]), sys.argv[2], pathlib.Path(sys.argv[3])
app_pw_path = pathlib.Path(sys.argv[4])
read = lambda name: (work / name).read_text().strip()
password = urllib.parse.quote(pw_path.read_text().strip(), safe="")
app_password = urllib.parse.quote(app_pw_path.read_text().strip(), safe="")
if not app_password:
    raise SystemExit(f"运行时角色的口令文件 {app_pw_path} 是空的")
database = "xuanpu-database:5432/xuanpu"
superuser_dsn = f"postgresql://xuanpu:{password}@{database}"
config = {
    "data_dir": "/var/lib/xuanpu",
    "root_key_hash": read("xuanpu-root-key-hash"),
    "master_keys": {"k1": read("xuanpu-master-key")},
    "primary_master_key": "k1",
    "public_url": f"https://{domain}",
    "listen": {"host": "0.0.0.0", "port": 8420},
    "control_plane": {"backend": "postgres", "postgres": {"dsn": superuser_dsn}},
    "v1": {"enabled": True, "core": {
        "backend": "postgres",
        "postgres_dsn": f"postgresql://xuanpu_app:{app_password}@{database}",
        "postgres_migrate_dsn": superuser_dsn}},
}
reserved = set(config)
for name in ("xuanpu-google-client", "xuanpu-feishu-app", "xuanpu-smtp"):
    path = work / name
    if not path.exists():
        continue
    fragment = json.loads(path.read_text())
    if not isinstance(fragment, dict):
        raise SystemExit(f"密钥 {name} 必须是 JSON 对象")
    clash = reserved & set(fragment)
    if clash:
        raise SystemExit(f"密钥 {name} 不得覆盖核心字段：{sorted(clash)}")
    config.update(fragment)
(work / "config.json").write_text(json.dumps(config, ensure_ascii=False, indent=2))
PY

chmod 0600 "$WORK/config.json"
chown 10001:10001 "$WORK/config.json"
# 同一文件系统内改名，平台永远看不到写了一半的文件。
mv "$WORK/config.json" "$RUN_DIR/config.json"
echo "[render_config] 已渲染 $RUN_DIR/config.json" >&2
