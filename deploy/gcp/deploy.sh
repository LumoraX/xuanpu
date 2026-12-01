#!/usr/bin/env bash
# 把指定版本部署到测试服务器：上传部署文件包，经 IAP SSH 拉镜像、先迁移、再换容器。
# 用法：deploy.sh <版本>；必填 GCP_PROJECT、XUANPU_DOMAIN、XUANPU_IMAGE（镜像仓库，不含 tag）；
# 可选 GCP_REGION、GCP_ZONE。
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO="$(cd "$HERE/../.." && pwd)"
# shellcheck source=lib.sh
. "$HERE/lib.sh"

if [ "$#" -ne 1 ] || [ -z "$1" ]; then
  log "用法：deploy.sh <版本>"
  exit 2
fi
VERSION="$1"
if ! [[ "$VERSION" =~ ^[A-Za-z0-9._-]+$ ]]; then
  log "版本只能含字母、数字、点、下划线、连字符"
  exit 2
fi
require_env GCP_PROJECT XUANPU_DOMAIN XUANPU_IMAGE
GCP_REGION="${GCP_REGION:-asia-east1}"
GCP_ZONE="${GCP_ZONE:-${GCP_REGION}-b}"
NAME="xuanpu-test"
BUCKET="${GCP_PROJECT}-xuanpu-backup"

# 部署文件包：compose、脚本、单元、Caddyfile、法律页，按虚拟机上的 /opt/xuanpu 布局摆好。
STAGE="$(mktemp -d "${TMPDIR:-/tmp}/xuanpu.XXXXXX")"
trap 'rm -rf "$STAGE"' EXIT
mkdir -p "$STAGE/docker" "$STAGE/gcp"
cp "$REPO/docker/compose.yml" "$STAGE/docker/"
cp "$HERE/backup.sh" "$HERE/restore.sh" "$HERE/lib.sh" "$STAGE/gcp/"
cp -R "$HERE/files" "$STAGE/gcp/files"
if [ -d "$REPO/deploy/legal" ]; then
  cp -R "$REPO/deploy/legal" "$STAGE/docker/legal"
fi
tar -czf "$STAGE/bundle.tgz" -C "$STAGE" docker gcp

gc() {
  gcloud "$@" --project="$GCP_PROJECT"
}

log "上传部署文件包"
gc compute scp "$STAGE/bundle.tgz" "${NAME}:/tmp/xuanpu-bundle.tgz" \
  --zone="$GCP_ZONE" --tunnel-through-iap

# 远端脚本：版本等值经环境变量传入，命令里不含密钥。
REMOTE="set -euo pipefail
sudo tar -xzf /tmp/xuanpu-bundle.tgz -C /opt/xuanpu
sudo bash /opt/xuanpu/gcp/files/install_units.sh '${XUANPU_DOMAIN}' '${XUANPU_IMAGE}' '${VERSION}' '${BUCKET}'
cd /opt/xuanpu/docker
sudo systemctl restart xuanpu-config.service
sudo docker compose pull
sudo docker compose run --rm migrate
sudo docker compose up -d
sudo docker compose ps"
log "在 ${NAME} 上部署版本 ${VERSION}"
gc compute ssh "$NAME" --zone="$GCP_ZONE" --tunnel-through-iap --command="$REMOTE"
log "完成。检查：curl -fsS https://${XUANPU_DOMAIN}/healthz"
