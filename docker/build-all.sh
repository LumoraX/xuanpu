#!/usr/bin/env bash
# 一键打包全部玄圃 Docker 镜像：主平台镜像（xuanpu）+ 静态插件市场镜像（xuanpu-market）
# + 可选办公沙盒镜像（BUILD_OFFICE_SANDBOX=1）。
#
# 用法示例：
#   # 本地构建测试（载入本机 Docker，不推送）
#   OUTPUT_MODE=load MARKET_DOMAIN=market.example.com ./docker/build-all.sh
#   # 构建并推送到镜像仓库
#   IMAGE=registry.example.com/ns/xuanpu MARKET_IMAGE=registry.example.com/ns/xuanpu-market \
#     MARKET_DOMAIN=market.example.com OUTPUT_MODE=push ./docker/build-all.sh
set -euo pipefail

DOCKER_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_DIR="$(cd "$DOCKER_DIR/.." && pwd)"
ENV_FILE="${ENV_FILE:-$REPO_DIR/.env}"

env_value() {
  if [[ -f "$ENV_FILE" ]]; then sed -n "s/^$1=//p" "$ENV_FILE" | tail -n 1; fi
}

IMAGE="${IMAGE:-$(env_value IMAGE)}"
MARKET_IMAGE="${MARKET_IMAGE:-$(env_value MARKET_IMAGE)}"
OFFICE_SANDBOX_IMAGE="${OFFICE_SANDBOX_IMAGE:-$(env_value OFFICE_SANDBOX_IMAGE)}"
MARKET_DOMAIN="${MARKET_DOMAIN:-$(env_value MARKET_DOMAIN)}"
STACK_DIR="${STACK_DIR:-$(env_value STACK_DIR)}"
STACK_DIR="${STACK_DIR:-$REPO_DIR/.stack-data}"
PLATFORM="${PLATFORM:-$(env_value PLATFORM)}"
PLATFORM="${PLATFORM:-linux/amd64}"
OUTPUT_MODE="${OUTPUT_MODE:-$(env_value OUTPUT_MODE)}"
OUTPUT_MODE="${OUTPUT_MODE:-load}"
VERSION="${VERSION:-$(env_value VERSION)}"
VERSION="${VERSION:-$(TZ=Asia/Shanghai date '+%Y.%m.%d.%H%M%S').$(git -C "$REPO_DIR" rev-parse --short HEAD)}"

[[ -n "$IMAGE" ]] || IMAGE="xuanpu/platform"
[[ -n "$MARKET_IMAGE" ]] || MARKET_IMAGE="xuanpu/market"
[[ -n "$MARKET_DOMAIN" ]] || {
  echo "需要 MARKET_DOMAIN（如 market.example.com），可在环境变量或 .env 中设置" >&2
  exit 2
}

MARKET_KEY_FILE="${MARKET_KEY_FILE:-$STACK_DIR/keys/market.key}"
MARKET_PUB_FILE="${MARKET_PUB_FILE:-$STACK_DIR/keys/market.pub}"

echo "==> [1/2] 构建主平台镜像：${IMAGE}:${VERSION}（platform=${PLATFORM}, mode=${OUTPUT_MODE}）"
IMAGE="$IMAGE" VERSION="$VERSION" PLATFORM="$PLATFORM" OUTPUT_MODE="$OUTPUT_MODE" \
  bash "$DOCKER_DIR/deploy.sh"

echo "==> [2/2] 构建插件市场镜像：${MARKET_IMAGE}:${VERSION}（domain=${MARKET_DOMAIN}）"
market_args=(
  --image "$MARKET_IMAGE"
  --version "$VERSION"
  --key "$MARKET_KEY_FILE"
  --public-out "$MARKET_PUB_FILE"
  --keygen-if-missing
  --market-domain "$MARKET_DOMAIN"
  --platform "$PLATFORM"
)
if [[ "$OUTPUT_MODE" == "push" ]]; then
  market_args+=(--push)
fi
uv run python "$DOCKER_DIR/market/build_market_image.py" "${market_args[@]}"

if [[ "${BUILD_OFFICE_SANDBOX:-0}" == "1" ]]; then
  OFFICE_IMAGE="${OFFICE_SANDBOX_IMAGE:-xuanpu/office-sandbox}"
  echo "==> [可选] 构建办公沙盒镜像：${OFFICE_IMAGE}:${VERSION}"
  tmp_office="$(mktemp -d "${TMPDIR:-/tmp}/xuanpu-office.XXXXXX")"
  trap 'rm -rf "$tmp_office"' EXIT
  cp "$DOCKER_DIR/office-sandbox.Dockerfile" "$DOCKER_DIR/office-requirements.lock" "$tmp_office/"
  docker buildx build --platform "$PLATFORM" --file "$tmp_office/office-sandbox.Dockerfile" \
    --tag "${OFFICE_IMAGE}:${VERSION}" --output type=docker "$tmp_office"
  if [[ "$OUTPUT_MODE" == "push" ]]; then
    docker push "${OFFICE_IMAGE}:${VERSION}"
  fi
fi

echo ""
echo "全部镜像构建完成："
echo "  IMAGE=${IMAGE}"
echo "  MARKET_IMAGE=${MARKET_IMAGE}"
echo "  VERSION=${VERSION}"
echo "  MARKET_PUBLIC_KEY=$(cat "$MARKET_PUB_FILE")"
