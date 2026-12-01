#!/usr/bin/env bash
# 在虚拟机上把部署文件包落位：Compose 叠加文件、.env、systemd 单元；可重复执行。
# 用法：install_units.sh <域名> <镜像仓库> <版本> <备份桶>（由 deploy.sh 经 SSH 调用，以 root 运行）。
set -euo pipefail

if [ "$#" -ne 4 ]; then
  echo "用法：install_units.sh <域名> <镜像仓库> <版本> <备份桶>" >&2
  exit 2
fi
DOMAIN="$1"
IMAGE="$2"
VERSION="$3"
BUCKET="$4"
BASE=/opt/xuanpu
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

install -m 0644 "$HERE/compose.gcp.yml" "$BASE/docker/compose.gcp.yml"
install -m 0644 "$HERE/Caddyfile" "$BASE/docker/Caddyfile"
chmod 0755 "$BASE/gcp/backup.sh" "$BASE/gcp/restore.sh" "$HERE/render_config.sh"

# .env 只放非密钥项，随部署整体改写。
umask 022
cat > "$BASE/docker/.env" <<ENV
IMAGE=${IMAGE}
VERSION=${VERSION}
PROXY_NETWORK=xuanpu_proxy
COMPOSE_FILE=compose.yml:compose.gcp.yml
XUANPU_DOMAIN=${DOMAIN}
ENV
install -d -m 0755 /etc/xuanpu
printf 'BUCKET=%s\n' "$BUCKET" > /etc/xuanpu/backup.env

for unit in xuanpu-config.service xuanpu-backup.service xuanpu-backup.timer; do
  install -m 0644 "$HERE/$unit" "/etc/systemd/system/$unit"
done
systemctl daemon-reload
systemctl enable xuanpu-config.service
systemctl enable --now xuanpu-backup.timer
