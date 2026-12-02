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
# 虚拟机名可改（恢复演练要在同一项目再开一台）；其余共享资源名固定。
NAME="${XUANPU_VM_NAME:-xuanpu-test}"
NETWORK="xuanpu-net"
SUBNET="xuanpu-subnet"
if ! [[ "$XUANPU_DOMAIN" =~ ^[A-Za-z0-9.-]+$ ]] || ! [[ "$NAME" =~ ^[a-z]([-a-z0-9]{0,61}[a-z0-9])?$ ]]; then
  log "XUANPU_DOMAIN 或 XUANPU_VM_NAME 含不允许的字符"
  exit 2
fi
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

# 备份桶只负责创建；30 天生命周期与 30 天保留策略每次运行都重设（幂等），避免“建好桶但设置失败”后永远缺规则。
# 两者相容：保留期内的对象谁都删不掉、也不能覆盖（生命周期也一样），满 30 天保留期到期，生命周期的
# Delete（age 30）随即生效，所以旧备份照常清走。保留策略不锁定（锁定不可撤回），但虚拟机的服务账号没有
# 改桶设置的权限，被攻破的虚拟机删不掉、也改不短已有的备份；只有项目管理员能解除。
create_bucket() {
  gc storage buckets create "gs://${BUCKET}" --location="$GCP_REGION" --uniform-bucket-level-access
}
apply_lifecycle() {
  cat > "$WORK/lifecycle.json" <<'JSON'
{"rule": [{"action": {"type": "Delete"}, "condition": {"age": 30}}]}
JSON
  gc storage buckets update "gs://${BUCKET}" --lifecycle-file="$WORK/lifecycle.json"
}
apply_retention() {
  gc storage buckets update "gs://${BUCKET}" --retention-period=30d
}

# 数据访问审计日志：IAP、OS Login、Secret Manager、Compute 的管理读、数据读、数据写。
# 取下项目策略，合并 auditConfigs，只有真的有变化才写回。
configure_audit_logs() {
  local policy="$WORK/iam-policy.json" rc=0
  gcloud projects get-iam-policy "$GCP_PROJECT" --format=json > "$policy"
  python3 -I - "$policy" <<'PY' || rc=$?
import json
import sys

path = sys.argv[1]
services = ["iap.googleapis.com", "oslogin.googleapis.com", "secretmanager.googleapis.com", "compute.googleapis.com"]
types = ["ADMIN_READ", "DATA_READ", "DATA_WRITE"]
policy = json.load(open(path))
configs = policy.setdefault("auditConfigs", [])
changed = False
for service in services:
    entry = next((c for c in configs if c.get("service") == service), None)
    if entry is None:
        entry = {"service": service, "auditLogConfigs": []}
        configs.append(entry)
        changed = True
    present = {c.get("logType") for c in entry.setdefault("auditLogConfigs", [])}
    for log_type in types:
        if log_type not in present:
            entry["auditLogConfigs"].append({"logType": log_type})
            changed = True
if not changed:
    sys.exit(10)
json.dump(policy, open(path, "w"))
PY
  case "$rc" in
    0) gcloud projects set-iam-policy "$GCP_PROJECT" "$policy" >/dev/null ;;
    10) log "审计日志配置已是期望状态" ;;
    *) return 1 ;;
  esac
}

# 可用性检查、邮件通道、告警策略没有按名字的 describe，用显示名过滤。
channel_name() {
  local out
  out="$(gc beta monitoring channels list --filter="displayName=${NAME}-email" --format='value(name)')" || return 1
  [ -n "$out" ] || { echo "NOT_FOUND: 邮件通道" >&2; return 1; }
  printf '%s\n' "$out"
}
uptime_id() {
  local out
  out="$(gc monitoring uptime list-configs --filter="displayName=${NAME}-healthz" --format='value(name)')" || return 1
  [ -n "$out" ] || { echo "NOT_FOUND: 可用性检查" >&2; return 1; }
  printf '%s\n' "${out##*/}"
}
policy_exists() {
  local out
  out="$(gc alpha monitoring policies list --filter="displayName=${NAME}-healthz" --format='value(name)')" || return 1
  [ -n "$out" ] || { echo "NOT_FOUND: 告警策略" >&2; return 1; }
}

create_policy() {
  local channel check_id
  channel="$(channel_name)" || return 1
  check_id="$(uptime_id)" || return 1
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
  monitoring.googleapis.com storage.googleapis.com iam.googleapis.com oslogin.googleapis.com \
  cloudresourcemanager.googleapis.com
configure_audit_logs

# 专用网络：不用 default 网络，免得它自带的 0.0.0.0/0:22、rdp、icmp 规则让“只经 IAP”落空。
ensure gc compute networks describe "$NETWORK" -- \
  gc compute networks create "$NETWORK" --subnet-mode=custom
ensure gc compute networks subnets describe "$SUBNET" --region="$GCP_REGION" -- \
  gc compute networks subnets create "$SUBNET" --network="$NETWORK" --region="$GCP_REGION" --range=10.10.0.0/24

# 服务账号：虚拟机用它读密钥、往备份桶里写新备份与读备份（不能删），不授项目级角色。
ensure gc iam service-accounts describe "$SA_EMAIL" -- \
  gc iam service-accounts create "$SA_NAME" --display-name="玄圃测试服务器"

ensure gc storage buckets describe "gs://${BUCKET}" -- create_bucket
retry 3 apply_lifecycle
retry 3 apply_retention
# 备份只要建对象（objectCreator，不含删与覆盖），恢复只要读与列（objectViewer）；不授 objectAdmin，
# 免得被攻破的虚拟机清空备份。备份因此每次写进新的「日期/时刻」目录，不覆盖旧对象（见 backup.sh）。
for role in roles/storage.objectCreator roles/storage.objectViewer; do
  retry 5 gc storage buckets add-iam-policy-binding "gs://${BUCKET}" \
    --member="serviceAccount:${SA_EMAIL}" --role="$role" >/dev/null
done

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
  gc compute firewall-rules create "${NAME}-web" --network="$NETWORK" --direction=INGRESS \
  --allow=tcp:80,tcp:443 --source-ranges=0.0.0.0/0 --target-tags="$NAME"
ensure gc compute firewall-rules describe "${NAME}-iap-ssh" -- \
  gc compute firewall-rules create "${NAME}-iap-ssh" --network="$NETWORK" --direction=INGRESS \
  --allow=tcp:22 "--source-ranges=${IAP_RANGE}" --target-tags="$NAME"

# 虚拟机：boot 盘是持久盘，删机器时保留；SSH 走 OS Login。
ensure gc compute instances describe "$NAME" --zone="$GCP_ZONE" -- \
  retry 3 gc compute instances create "$NAME" --zone="$GCP_ZONE" --network="$NETWORK" --subnet="$SUBNET" --machine-type=e2-standard-2 \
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
