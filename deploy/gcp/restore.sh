#!/usr/bin/env bash
# 在一台新虚拟机上用某天（UTC）的备份恢复：下载、pg_restore、解开数据目录、启动。
# 一天里有几次备份（backup.sh 每次写一个「日期/时刻」目录）时用最晚的完整一次（有 data.tar.gz 的）。
# 用法：restore.sh <YYYY-MM-DD> [源虚拟机名，缺省 xuanpu-test]；必填 BUCKET；可选 XUANPU_DIR、XUANPU_DATA_DIR（同 backup.sh）。
# 前提：已经跑过一次 deploy.sh（Compose 文件、配置渲染、镜像都在位）。
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=lib.sh
. "$HERE/lib.sh"

if [ "$#" -lt 1 ] || [ "$#" -gt 2 ]; then
  log "用法：restore.sh <YYYY-MM-DD> [源虚拟机名]"
  exit 2
fi
DAY="$1"
SOURCE_VM="${2:-xuanpu-test}"
if ! [[ "$SOURCE_VM" =~ ^[a-z]([-a-z0-9]{0,61}[a-z0-9])?$ ]]; then
  log "源虚拟机名格式不对"
  exit 2
fi
if ! [[ "$DAY" =~ ^[0-9]{4}-[0-9]{2}-[0-9]{2}$ ]]; then
  log "日期格式必须是 YYYY-MM-DD"
  exit 2
fi
# 没传 BUCKET 就读部署时写下的 /etc/xuanpu/backup.env。
if [ -z "${BUCKET:-}" ] && [ -f "${XUANPU_BACKUP_ENV:-/etc/xuanpu/backup.env}" ]; then
  # shellcheck disable=SC1090
  . "${XUANPU_BACKUP_ENV:-/etc/xuanpu/backup.env}"
fi
require_env BUCKET
XUANPU_DIR="${XUANPU_DIR:-/opt/xuanpu/docker}"
XUANPU_DATA_DIR="${XUANPU_DATA_DIR:-$XUANPU_DIR/volumes/data}"
umask 077
WORK="$(mktemp -d "${TMPDIR:-/tmp}/xuanpu.XXXXXX")"
trap 'rm -rf "$WORK"' EXIT

# data.tar.gz 是一次备份最后上传的对象：列出它们，取时刻最晚的一次。列不到就停，不动数据库；
# gcloud 的原话一并打出来（那天没有备份与没有权限都会列不到，要能分清）。
if ! LISTING="$(gcloud storage ls "gs://${BUCKET}/${SOURCE_VM}/${DAY}/*/data.tar.gz" 2>"$WORK/ls.err")"; then
  log "gs://${BUCKET}/${SOURCE_VM}/${DAY}/ 下没有完整的备份（缺 data.tar.gz），中止恢复。gcloud：$(cat "$WORK/ls.err")"
  exit 1
fi
LATEST="$(printf '%s\n' "$LISTING" | sort | tail -n 1)"
if [ -z "$LATEST" ]; then
  log "gs://${BUCKET}/${SOURCE_VM}/${DAY}/ 下没有完整的备份（缺 data.tar.gz），中止恢复"
  exit 1
fi
RUN="${LATEST%/data.tar.gz}"
log "下载备份 ${RUN}/"
gcloud storage cp "${RUN}/postgres.dump" "$WORK/postgres.dump"
gcloud storage cp "${RUN}/data.tar.gz" "$WORK/data.tar.gz"

[ -s "$WORK/postgres.dump" ] && [ -s "$WORK/data.tar.gz" ] || { log "下载的备份为空，中止恢复"; exit 1; }

cd "$XUANPU_DIR"
log "停平台，起数据库"
docker compose stop platform
docker compose up -d postgres
# 等数据库健康；等不到就失败，不假装成功。
for _ in $(seq 1 30); do
  if docker compose exec -T postgres pg_isready -U xuanpu -d xuanpu >/dev/null 2>&1; then
    break
  fi
  sleep 2
done
docker compose exec -T postgres pg_isready -U xuanpu -d xuanpu

log "恢复数据库"
docker compose exec -T postgres pg_restore -U xuanpu -d xuanpu --clean --if-exists --no-owner --no-acl \
  < "$WORK/postgres.dump"

log "恢复数据目录（旧目录改名留底）"
if [ -e "$XUANPU_DATA_DIR" ]; then
  mv "$XUANPU_DATA_DIR" "${XUANPU_DATA_DIR}.before-restore-$(date +%s)"
fi
tar -xzf "$WORK/data.tar.gz" -C "$(dirname "$XUANPU_DATA_DIR")"
chown -R 10001:10001 "$XUANPU_DATA_DIR"

log "启动"
docker compose up -d
log "恢复完成。检查 https://<域名>/healthz，并用主人账号登录核对数据。"
