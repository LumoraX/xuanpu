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
NAME="${XUANPU_VM_NAME:-xuanpu-test}"
# 恢复演练机设 XUANPU_BACKUP=off：不跑每晚备份，免得覆盖源机器的备份。
BACKUP="${XUANPU_BACKUP:-on}"
if [ "$BACKUP" != on ] && [ "$BACKUP" != off ]; then
  log "XUANPU_BACKUP 只能是 on 或 off"
  exit 2
fi
if ! [[ "$XUANPU_DOMAIN" =~ ^[A-Za-z0-9.-]+$ ]]; then
  log "XUANPU_DOMAIN 含不允许的字符"
  exit 2
fi
if ! [[ "$XUANPU_IMAGE" =~ ^[A-Za-z0-9._/:@-]+$ ]]; then
  log "XUANPU_IMAGE 含不允许的字符"
  exit 2
fi
if ! [[ "$NAME" =~ ^[a-z]([-a-z0-9]{0,61}[a-z0-9])?$ ]]; then
  log "XUANPU_VM_NAME 含不允许的字符"
  exit 2
fi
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

# 新机器的 startup-script 要几分钟；等它写下完成标记，最多 10 分钟，超时明说。
log "等待 ${NAME} 的启动脚本完成"
retry 5 gc compute ssh "$NAME" --zone="$GCP_ZONE" --tunnel-through-iap \
  --command='for i in $(seq 1 60); do [ -f /opt/xuanpu/.startup-done ] && exit 0; sleep 10; done; echo "启动脚本 10 分钟内没有完成（缺 /opt/xuanpu/.startup-done），看 journalctl -u google-startup-scripts" >&2; exit 1'

log "上传部署文件包"
gc compute scp "$STAGE/bundle.tgz" "${NAME}:/tmp/xuanpu-bundle.tgz" \
  --zone="$GCP_ZONE" --tunnel-through-iap

# 远端脚本：版本等值经环境变量传入，命令里不含密钥。
REMOTE="set -euo pipefail
sudo tar -xzf /tmp/xuanpu-bundle.tgz -C /opt/xuanpu
sudo bash /opt/xuanpu/gcp/files/install_units.sh '${XUANPU_DOMAIN}' '${XUANPU_IMAGE}' '${VERSION}' '${BUCKET}' '${BACKUP}' '${NAME}'
cd /opt/xuanpu/docker
before=\$(sudo sha256sum /run/xuanpu/config.json 2>/dev/null || true)
sudo systemctl restart xuanpu-config.service
after=\$(sudo sha256sum /run/xuanpu/config.json)
sudo docker compose pull
# 第一版的运行时数据库角色：数据库健康之后、迁移之前建好（幂等），迁移建的表才自动授权给它。
sudo docker compose up -d --wait postgres
sudo bash /opt/xuanpu/gcp/files/ensure_app_role.sh
sudo docker compose run --rm migrate
sudo docker compose up -d
# 配置文件是单文件挂载，重新渲染换了 inode，容器要重启才看到新配置（不重启 docker 本身）。
if [ \"\$before\" != \"\$after\" ]; then sudo docker compose restart platform; fi
sudo docker compose ps"
log "在 ${NAME} 上部署版本 ${VERSION}"
gc compute ssh "$NAME" --zone="$GCP_ZONE" --tunnel-through-iap --command="$REMOTE"
log "完成。检查：curl -fsS https://${XUANPU_DOMAIN}/healthz"
