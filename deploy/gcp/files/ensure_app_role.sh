#!/usr/bin/env bash
# 第一版核心存储的两个数据库角色（见部署与运维手册「第一版配置」的 v1.core）：
# - 迁移角色：Compose 里的超级用户 xuanpu（建表、建函数，能绕过行级安全）；
# - 运行时角色：xuanpu_app，不是超级用户、没有 BYPASSRLS，主人隔离的行级安全才对它起作用。
# 幂等：角色不存在才建；每次都把属性与口令对齐、补授权。由 deploy.sh 在数据库健康之后、迁移之前调用。
# 口令只从文件读、经标准输入交给 psql，不出现在命令行参数里。
# 测试用的环境变量：XUANPU_APP_PG_PASSWORD_FILE、XUANPU_COMPOSE_DIR。
set -euo pipefail

PASSWORD_FILE="${XUANPU_APP_PG_PASSWORD_FILE:-/etc/xuanpu/app_db_password}"
COMPOSE_DIR="${XUANPU_COMPOSE_DIR:-/opt/xuanpu/docker}"

if [ ! -s "$PASSWORD_FILE" ]; then
  echo "[ensure_app_role] 缺运行时角色的口令文件 ${PASSWORD_FILE}（由 startup.sh 生成）" >&2
  exit 1
fi
password="$(tr -d '\n' < "$PASSWORD_FILE")"
# 口令由 openssl rand -hex 生成，只含十六进制字符；不是这个形状就不往 SQL 里放。
if ! [[ "$password" =~ ^[0-9a-f]{32,}$ ]]; then
  echo "[ensure_app_role] ${PASSWORD_FILE} 的内容不是十六进制口令" >&2
  exit 1
fi

cd "$COMPOSE_DIR"
# printf 是 bash 内建命令，口令不进任何进程的参数；psql 里用 :'app_password' 作为字面量引用。
{
  printf '\\set app_password %s\n' "$password"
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
ALTER DEFAULT PRIVILEGES FOR ROLE xuanpu IN SCHEMA public
    GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO xuanpu_app;
ALTER DEFAULT PRIVILEGES FOR ROLE xuanpu IN SCHEMA public
    GRANT USAGE, SELECT ON SEQUENCES TO xuanpu_app;
ALTER DEFAULT PRIVILEGES FOR ROLE xuanpu IN SCHEMA public
    GRANT EXECUTE ON FUNCTIONS TO xuanpu_app;
SQL
} | docker compose exec -T postgres psql -v ON_ERROR_STOP=1 -q -U xuanpu -d xuanpu
echo "[ensure_app_role] 运行时角色 xuanpu_app 已就绪" >&2
