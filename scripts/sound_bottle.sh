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
    python3 -u "$ROOT_DIR/server/sound_bottle_server.py" --host 0.0.0.0 --port 8095 --seed-demo "$@"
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
