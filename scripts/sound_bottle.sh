#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
CMD="${1:-help}"
shift || true

case "$CMD" in
  verify)
    python3 "$ROOT_DIR/tools/verify_sound_bottle.py" "$@"
    ;;
  flash)
    python3 "$ROOT_DIR/tools/deploy_sound_bottle.py" --self-test "$@"
    ;;
  start)
    BOTTLE_HOST="${BOTTLE_HOST:-127.0.0.1}"
    echo "监听地址: ${BOTTLE_HOST}:8095（控制台没有内建认证；非回环监听前请设置访问控制）"
    python3 -u "$ROOT_DIR/server/sound_bottle_server.py" --host "${BOTTLE_HOST}" --port 8095 --seed-demo "$@"
    ;;
  sim)
    python3 -u "$ROOT_DIR/server/simulate_sound_bottle.py" "$@"
    ;;
  cloud)
    bash "$ROOT_DIR/scripts/deploy_sound_bottle_cloud.sh" "$@"
    ;;
  *)
    echo "用法: $0 {verify|flash|start|sim|cloud}"
    ;;
esac
