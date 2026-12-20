#!/usr/bin/env bash
# Run from the extracted release on a Linux VM. Never source a user-provided shell script.
set -euo pipefail
cd "$(dirname "$0")/.."
export AKASHA_KURE_MODEL_DIR="$PWD/models/kure-sparse-nano"
export AKASHA_KURE_OPENVINO_MODEL="$PWD/models/kure-pooled.onnx"
export AKASHA_SECRET_DIR="${AKASHA_SECRET_DIR:-/etc/akasha/private}"
export AKASHA_PUBLIC_IMAGE="${AKASHA_PUBLIC_IMAGE:-akasha-local:azure-public}"
if [[ -f SHA256SUMS ]]; then export AKASHA_CADDY_IMAGE=caddy:2-alpine; fi
config="${AKASHA_SITE_FILE:-/etc/akasha/site.env}"
if [[ ! -f "$config" ]]; then
  echo "배포 설정 파일을 준비하세요. $config" >&2
  exit 1
fi
opts=(--project-name akasha-public --env-file "$config" -f compose.yaml -f compose.capacity.yaml
      -f compose.kure.yaml -f compose.azure-d8s-v5.yaml -f compose.azure-public.yaml)
case "${1:-check}" in
  check|start)
    for f in entry_password demo_key; do
      test -s "$AKASHA_SECRET_DIR/$f" || { echo "비어 있거나 누락된 비밀 파일 $f" >&2; exit 1; }
    done
    docker compose "${opts[@]}" config --quiet
    if [[ -f SHA256SUMS ]]; then sha256sum --check --quiet SHA256SUMS; fi
    if [[ "${1:-check}" == start ]]; then
      docker compose "${opts[@]}" up -d --no-build --pull never --wait --wait-timeout 2100
    fi
    ;;
  status) docker compose "${opts[@]}" ps ;;
  logs) docker compose "${opts[@]}" logs --tail 40 akasha ;;
  stop) docker compose "${opts[@]}" stop ;;
  *) echo 'check | start | status | logs | stop' >&2; exit 2 ;;
esac
