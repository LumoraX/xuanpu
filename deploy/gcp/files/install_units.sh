#!/usr/bin/env bash
# 在虚拟机上把部署文件包落位：Compose 叠加文件、平台容器的 AppArmor 配置、.env、systemd 单元；可重复执行。
# 用法：install_units.sh <域名> <镜像仓库> <版本> <备份桶>（由 deploy.sh 经 SSH 调用，以 root 运行）。
set -euo pipefail

if [ "$#" -ne 6 ]; then
  echo "用法：install_units.sh <域名> <镜像仓库> <版本> <备份桶> <on|off> <虚拟机名>" >&2
  exit 2
fi
DOMAIN="$1"
IMAGE="$2"
VERSION="$3"
BUCKET="$4"
BACKUP="$5"
VM_NAME="$6"
if [ "$BACKUP" != on ] && [ "$BACKUP" != off ]; then
  echo "备份开关只能是 on 或 off" >&2
  exit 2
fi
BASE=/opt/xuanpu
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

install -m 0644 "$HERE/compose.gcp.yml" "$BASE/docker/compose.gcp.yml"
install -m 0644 "$HERE/Caddyfile" "$BASE/docker/Caddyfile"

# 平台容器的 AppArmor 配置（docker/compose.yml 按名字 xuanpu-platform 引用）：装 Debian 12 能解析的那份，
# -r 重新加载，重复执行无害。必须在 compose up 之前（deploy.sh 先跑本脚本）；加载失败就让部署失败，
# 不退回 docker-default（它拦 mount，bubblewrap 沙盒起不来）。
install -m 0644 "$HERE/xuanpu-platform.debian.apparmor" /etc/apparmor.d/xuanpu-platform
apparmor_parser -r /etc/apparmor.d/xuanpu-platform
chmod 0755 "$BASE/gcp/backup.sh" "$BASE/gcp/restore.sh" "$HERE/render_config.sh" "$HERE/ensure_app_role.sh"

# .env 只放非密钥项，随部署整体改写。
umask 022
cat > "$BASE/docker/.env" <<ENV
IMAGE=${IMAGE}
VERSION=${VERSION}
PROXY_NETWORK=xuanpu_proxy
COMPOSE_FILE=compose.yml:compose.gcp.yml
XUANPU_DOMAIN=${DOMAIN}
XUANPU_BACKUP=${BACKUP}
XUANPU_VM_NAME=${VM_NAME}
ENV
install -d -m 0755 /etc/xuanpu
# 运行时数据库角色的口令（同 startup.sh）：已经开着的机器不重启就拿不到 startup.sh 生成的，
# 部署时也补一次；只在不存在时生成，之后改它要连角色一起改。
if [ ! -f /etc/xuanpu/app_db_password ]; then
  (umask 077; openssl rand -hex 24 > /etc/xuanpu/app_db_password)
fi
chmod 0600 /etc/xuanpu/app_db_password
printf 'BUCKET=%s\nVM_NAME=%s\n' "$BUCKET" "$VM_NAME" > /etc/xuanpu/backup.env

for unit in xuanpu-config.service xuanpu-backup.service xuanpu-backup.timer; do
  install -m 0644 "$HERE/$unit" "/etc/systemd/system/$unit"
done
systemctl daemon-reload
systemctl enable xuanpu-config.service
if [ "$BACKUP" = on ]; then
  systemctl enable --now xuanpu-backup.timer
else
  # 演练机不备份：已启用过也要关掉。
  systemctl disable --now xuanpu-backup.timer
fi
