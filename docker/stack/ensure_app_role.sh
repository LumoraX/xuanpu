#!/usr/bin/env bash
# 幂等初始化第一/二/三版核心存储所需的非超级用户运行时角色 xuanpu_app（NOBYPASSRLS）。
# 口令只从 Docker secrets 文件读取，经 stdin 传给 psql，不出现在命令行参数或环境变量中。
set -euo pipefail

PGHOST="${PGHOST:-xuanpu-database}"
PGPORT="${PGPORT:-5432}"
PGUSER="${PGUSER:-xuanpu}"
PGDATABASE="${PGDATABASE:-xuanpu}"
SUPER_PW_FILE="${SUPER_PW_FILE:-/run/secrets/postgres_password}"
APP_PW_FILE="${APP_PW_FILE:-/run/secrets/postgres_app_password}"

if [ ! -s "$SUPER_PW_FILE" ] || [ ! -s "$APP_PW_FILE" ]; then
  echo "[ensure_app_role] 缺少数据库口令密钥文件" >&2
  exit 1
fi

super_pw="$(tr -d '\r\n' < "$SUPER_PW_FILE")"
app_pw="$(tr -d '\r\n' < "$APP_PW_FILE")"
if ! printf '%s' "$app_pw" | grep -Eq '^[0-9A-Za-z_-]{16,}$'; then
  echo "[ensure_app_role] postgres_app_password 格式不合法（需 ≥16 位字母数字或 _-）" >&2
  exit 1
fi

export PGPASSWORD="$super_pw"
{
  printf '\\set app_password %s\n' "$app_pw"
  cat <<'SQL'
DO $$
BEGIN
  IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'xuanpu_app') THEN
    CREATE ROLE xuanpu_app LOGIN NOSUPERUSER NOBYPASSRLS;
  END IF;
END
$$;
ALTER ROLE xuanpu_app WITH LOGIN NOSUPERUSER NOBYPASSRLS PASSWORD :'app_password';
GRANT USAGE ON SCHEMA public TO xuanpu_app;
GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA public TO xuanpu_app;
GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA public TO xuanpu_app;
GRANT EXECUTE ON ALL FUNCTIONS IN SCHEMA public TO xuanpu_app;
ALTER DEFAULT PRIVILEGES FOR ROLE xuanpu IN SCHEMA public
    GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO xuanpu_app;
ALTER DEFAULT PRIVILEGES FOR ROLE xuanpu IN SCHEMA public
    GRANT USAGE, SELECT ON SEQUENCES TO xuanpu_app;
ALTER DEFAULT PRIVILEGES FOR ROLE xuanpu IN SCHEMA public
    GRANT EXECUTE ON FUNCTIONS TO xuanpu_app;
SQL
} | psql -v ON_ERROR_STOP=1 -q -h "$PGHOST" -p "$PGPORT" -U "$PGUSER" -d "$PGDATABASE"

echo "[ensure_app_role] ${PGHOST}/${PGDATABASE} 运行时角色 xuanpu_app 已就绪" >&2
