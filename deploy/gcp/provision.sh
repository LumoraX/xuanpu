#!/usr/bin/env bash
# 幂等地开通玄圃测试服务器所需的全部 Google Cloud 资源；可以放心重复执行。
# 必填：GCP_PROJECT、XUANPU_DOMAIN、ALERT_EMAIL；可选：GCP_REGION（缺省 asia-east1）、GCP_ZONE（缺省 <区域>-b）。
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=lib.sh
. "$HERE/lib.sh"

require_env GCP_PROJECT XUANPU_DOMAIN ALERT_EMAIL
GCP_REGION="${GCP_REGION:-asia-east1}"
GCP_ZONE="${GCP_ZONE:-${GCP_REGION}-b}"
NAME="xuanpu-test"
SA_NAME="xuanpu-vm"
SA_EMAIL="${SA_NAME}@${GCP_PROJECT}.iam.gserviceaccount.com"
BUCKET="${GCP_PROJECT}-xuanpu-backup"
SECRETS=(xuanpu-master-key xuanpu-root-key-hash xuanpu-google-client xuanpu-feishu-app xuanpu-smtp)
IAP_RANGE="35.235.240.0/20"
WORK="$(mktemp -d "${TMPDIR:-/tmp}/xuanpu.XXXXXX")"
trap 'rm -rf "$WORK"' EXIT

# 所有 gcloud 调用都显式带项目；标志一律写成 --标志=值。
gc() {
  gcloud "$@" --project="$GCP_PROJECT"
}

# 备份桶：统一桶级访问、30 天后自动删除。只在新建时设置生命周期。
create_bucket() {
  gc storage buckets create "gs://${BUCKET}" --location="$GCP_REGION" --uniform-bucket-level-access
  cat > "$WORK/lifecycle.json" <<'JSON'
{"rule": [{"action": {"type": "Delete"}, "condition": {"age": 30}}]}
JSON
  gc storage buckets update "gs://${BUCKET}" --lifecycle-file="$WORK/lifecycle.json"
}

# 可用性检查、邮件通道、告警策略没有按名字的 describe，用显示名过滤。
channel_name() {
  local out
  out="$(gc beta monitoring channels list --filter="displayName=${NAME}-email" --format='value(name)')"
  [ -n "$out" ] && printf '%s\n' "$out"
}
uptime_id() {
  local out
  out="$(gc monitoring uptime list-configs --filter="displayName=${NAME}-healthz" --format='value(name)')"
  [ -n "$out" ] && printf '%s\n' "${out##*/}"
}
policy_exists() {
  local out
  out="$(gc alpha monitoring policies list --filter="displayName=${NAME}-healthz" --format='value(name)')"
  [ -n "$out" ]
}

create_policy() {
  local channel check_id
  channel="$(channel_name)"
  check_id="$(uptime_id)"
  cat > "$WORK/policy.json" <<JSON
{"displayName": "${NAME}-healthz",
 "combiner": "OR",
 "conditions": [{"displayName": "healthz 连续失败",
   "conditionThreshold": {
     "filter": "metric.type=\"monitoring.googleapis.com/uptime_check/check_passed\" AND metric.label.check_id=\"${check_id}\"",
     "comparison": "COMPARISON_GT", "thresholdValue": 1, "duration": "300s",
     "aggregations": [{"alignmentPeriod": "1200s", "perSeriesAligner": "ALIGN_NEXT_OLDER",
                       "crossSeriesReducer": "REDUCE_COUNT_FALSE", "groupByFields": ["resource.label.*"]}],
     "trigger": {"count": 1}}}],
 "notificationChannels": ["${channel}"]}
JSON
  gc alpha monitoring policies create --display-name="${NAME}-healthz" --policy-from-file="$WORK/policy.json"
}

log "项目 ${GCP_PROJECT}，区域 ${GCP_REGION}，可用区 ${GCP_ZONE}"
gc services enable compute.googleapis.com secretmanager.googleapis.com iap.googleapis.com \
  monitoring.googleapis.com storage.googleapis.com iam.googleapis.com

# 服务账号：虚拟机用它读密钥、写备份桶，不授项目级角色。
ensure gc iam service-accounts describe "$SA_EMAIL" -- \
  gc iam service-accounts create "$SA_NAME" --display-name="玄圃测试服务器"

ensure gc storage buckets describe "gs://${BUCKET}" -- create_bucket
retry 5 gc storage buckets add-iam-policy-binding "gs://${BUCKET}" \
  --member="serviceAccount:${SA_EMAIL}" --role=roles/storage.objectAdmin >/dev/null

# 密钥只建空壳，值由人填；服务账号只能读这五个。
for secret in "${SECRETS[@]}"; do
  ensure gc secrets describe "$secret" -- gc secrets create "$secret" --replication-policy=automatic
  retry 5 gc secrets add-iam-policy-binding "$secret" \
    --member="serviceAccount:${SA_EMAIL}" --role=roles/secretmanager.secretAccessor >/dev/null
done

ensure gc compute addresses describe "${NAME}-ip" --region="$GCP_REGION" -- \
  gc compute addresses create "${NAME}-ip" --region="$GCP_REGION"
IP="$(gc compute addresses describe "${NAME}-ip" --region="$GCP_REGION" --format='value(address)')"

# 防火墙：网页端口对全网；SSH 只对 IAP 的固定段。
ensure gc compute firewall-rules describe "${NAME}-web" -- \
  gc compute firewall-rules create "${NAME}-web" --network=default --direction=INGRESS \
  --allow=tcp:80,tcp:443 --source-ranges=0.0.0.0/0 --target-tags="$NAME"
ensure gc compute firewall-rules describe "${NAME}-iap-ssh" -- \
  gc compute firewall-rules create "${NAME}-iap-ssh" --network=default --direction=INGRESS \
  --allow=tcp:22 "--source-ranges=${IAP_RANGE}" --target-tags="$NAME"

# 虚拟机：boot 盘是持久盘，删机器时保留；SSH 走 OS Login。
ensure gc compute instances describe "$NAME" --zone="$GCP_ZONE" -- \
  gc compute instances create "$NAME" --zone="$GCP_ZONE" --machine-type=e2-standard-2 \
  --image-family=debian-12 --image-project=debian-cloud \
  --boot-disk-size=50GB --boot-disk-type=pd-balanced --no-boot-disk-auto-delete \
  --tags="$NAME" --address="$IP" \
  --service-account="$SA_EMAIL" --scopes=cloud-platform \
  --metadata=enable-oslogin=TRUE,xuanpu-domain="$XUANPU_DOMAIN",xuanpu-bucket="$BUCKET" \
  --metadata-from-file=startup-script="$HERE/files/startup.sh"

# 监控：邮件通道 → 可用性检查 → 告警策略。
ensure channel_name -- gc beta monitoring channels create --display-name="${NAME}-email" \
  --type=email --channel-labels="email_address=${ALERT_EMAIL}"
ensure uptime_id -- gc monitoring uptime create "${NAME}-healthz" --resource-type=uptime-url \
  --resource-labels="host=${XUANPU_DOMAIN},project_id=${GCP_PROJECT}" \
  --protocol=https --path=/healthz --period=5
ensure policy_exists -- create_policy

log "完成。静态 IP：${IP}。下一步："
log "  1. 把 ${XUANPU_DOMAIN} 的 A 记录指向 ${IP}"
log "  2. 往五个密钥里各写入一个版本（见 docs/guides/test-server.md）"
log "  3. 运行 deploy/gcp/deploy.sh <版本> 部署"
