#!/usr/bin/env bash
# 每晚备份：pg_dump 加数据目录打包，上传到 gs://$BUCKET/<虚拟机名>/<日期>/。由 xuanpu-backup.timer 触发。
# 必填 BUCKET、VM_NAME（两项都由 /etc/xuanpu/backup.env 提供）；可选 XUANPU_DIR（Compose 目录，缺省 /opt/xuanpu/docker）、XUANPU_DATA_DIR（缺省 $XUANPU_DIR/volumes/data）。
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=lib.sh
. "$HERE/lib.sh"

require_env BUCKET VM_NAME
XUANPU_DIR="${XUANPU_DIR:-/opt/xuanpu/docker}"
XUANPU_DATA_DIR="${XUANPU_DATA_DIR:-$XUANPU_DIR/volumes/data}"
DAY="$(date +%F)"
umask 077
WORK="$(mktemp -d "${TMPDIR:-/tmp}/xuanpu.XXXXXX")"
trap 'rm -rf "$WORK"' EXIT

cd "$XUANPU_DIR"
log "导出数据库"
docker compose exec -T postgres pg_dump -U xuanpu -d xuanpu -Fc --no-owner --no-acl > "$WORK/postgres.dump"
[ -s "$WORK/postgres.dump" ] || { log "pg_dump 输出为空，中止备份"; exit 1; }
log "打包数据目录"
tar -czf "$WORK/data.tar.gz" -C "$(dirname "$XUANPU_DATA_DIR")" "$(basename "$XUANPU_DATA_DIR")"

[ -s "$WORK/data.tar.gz" ] || { log "数据目录打包为空，中止备份"; exit 1; }
# 对象名带日期；任何一步失败都让脚本失败，由 systemd 记下，不吞错误。
gcloud storage cp "$WORK/postgres.dump" "gs://${BUCKET}/${VM_NAME}/${DAY}/postgres.dump"
gcloud storage cp "$WORK/data.tar.gz" "gs://${BUCKET}/${VM_NAME}/${DAY}/data.tar.gz"
log "备份完成：gs://${BUCKET}/${VM_NAME}/${DAY}/"
