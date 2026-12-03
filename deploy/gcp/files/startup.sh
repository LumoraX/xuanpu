#!/usr/bin/env bash
# 虚拟机的 startup-script（元数据）：装 Docker 与 Compose 插件、AppArmor 工具，备好目录与数据库口令。
# 每次开机都会跑，必须可重复执行。部署文件包与配置渲染由 deploy.sh 之后落位。
set -euo pipefail

BASE=/opt/xuanpu
export DEBIAN_FRONTEND=noninteractive

if ! command -v docker >/dev/null 2>&1; then
  apt-get update
  apt-get install -y ca-certificates curl gnupg jq
  install -m 0755 -d /etc/apt/keyrings
  curl -fsSL https://download.docker.com/linux/debian/gpg -o /etc/apt/keyrings/docker.asc
  chmod a+r /etc/apt/keyrings/docker.asc
  echo "deb [arch=$(dpkg --print-architecture) signed-by=/etc/apt/keyrings/docker.asc] https://download.docker.com/linux/debian $(. /etc/os-release && echo "$VERSION_CODENAME") stable" \
    > /etc/apt/sources.list.d/docker.list
  apt-get update
  apt-get install -y docker-ce docker-ce-cli containerd.io docker-compose-plugin
fi

# 配置渲染用 python3，数据库口令用 openssl：显式装，不依赖镜像自带。
if ! command -v python3 >/dev/null 2>&1 || ! command -v openssl >/dev/null 2>&1; then
  apt-get update
  apt-get install -y python3 openssl
fi

# 平台容器的 AppArmor 配置要 apparmor_parser 加载（install_units.sh）；Debian 12 通常自带 apparmor，
# apparmor-utils（aa-status 等排查工具）不自带：都显式装。
if ! command -v apparmor_parser >/dev/null 2>&1 || ! command -v aa-status >/dev/null 2>&1; then
  apt-get update
  apt-get install -y apparmor apparmor-utils
fi

# 渲染密钥要用 gcloud；GCE 的 Debian 镜像通常自带，没有就装。
if ! command -v gcloud >/dev/null 2>&1; then
  apt-get install -y google-cloud-cli
fi

install -d -m 0755 "$BASE" "$BASE/docker" "$BASE/gcp"
install -d -m 0700 "$BASE/docker/secrets"
# 数据库口令只在首次生成；之后改它要连数据库一起改。
if [ ! -f "$BASE/docker/secrets/postgres_password" ]; then
  (umask 077; openssl rand -hex 24 > "$BASE/docker/secrets/postgres_password")
  chmod 0644 "$BASE/docker/secrets/postgres_password"
fi
# 第一版核心存储的运行时角色 xuanpu_app 的口令：只在首次生成，只有 root 能读。
# 角色由 deploy.sh 经 ensure_app_role.sh 建，配置由 render_config.sh 渲染。
install -d -m 0755 /etc/xuanpu
if [ ! -f /etc/xuanpu/app_db_password ]; then
  (umask 077; openssl rand -hex 24 > /etc/xuanpu/app_db_password)
fi
chmod 0600 /etc/xuanpu/app_db_password
install -d -m 0755 -o 10001 -g 10001 "$BASE/docker/volumes/data"
install -d -m 0755 "$BASE/docker/volumes/postgres"

docker network inspect xuanpu_proxy >/dev/null 2>&1 || docker network create xuanpu_proxy

# 部署包已经落位过，则开机时把单元也重新启用（单元文件跟着部署走）。
if [ -x "$BASE/gcp/files/install_units.sh" ] && [ -f "$BASE/docker/.env" ]; then
  set -a
  # shellcheck disable=SC1091
  . "$BASE/docker/.env"
  set +a
  bucket="$(sed -n 's/^BUCKET=//p' /etc/xuanpu/backup.env)"
  "$BASE/gcp/files/install_units.sh" "$XUANPU_DOMAIN" "$IMAGE" "$VERSION" "$bucket" "$XUANPU_BACKUP" "$XUANPU_VM_NAME"
fi

# 全部做完才写标记；deploy.sh 等这个标记再上传部署包。
touch "$BASE/.startup-done"
