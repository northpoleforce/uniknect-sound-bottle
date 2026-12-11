#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
REMOTE_HOST="${1:-${BOTTLE_SSH_HOST:-}}"
PUBLIC_IP="${2:-${BOTTLE_PUBLIC_IP:-}}"
HTTPS_DOMAIN="${3:-${BOTTLE_HTTPS_DOMAIN:-}}"
EXTRA_BROKER="${4:-${BOTTLE_EXTRA_BROKER:-}}"

REMOTE_DIR="/opt/quectel-sound-bottle"
SERVICE_NAME="quectel-sound-bottle"
BIND_HOST="127.0.0.1"
BIND_PORT="${BOTTLE_BIND_PORT:-8095}"
BASE_PATH="${BOTTLE_BASE_PATH:-/bottle}"

if [[ -z "$REMOTE_HOST" || -z "$PUBLIC_IP" ]]; then
  cat <<EOF
用法: $0 <ssh-host> <public-ip> [https-domain] <extra-broker>

示例:
  $0 my-vps 203.0.113.10 203-0-113-10.sslip.io none
  $0 root@203.0.113.10 203.0.113.10 bottle.example.com private-broker.example:1883

也可通过环境变量传入:
  BOTTLE_SSH_HOST=my-vps BOTTLE_PUBLIC_IP=203.0.113.10 BOTTLE_HTTPS_DOMAIN=bottle.example.com BOTTLE_EXTRA_BROKER=none $0
EOF
  exit 1
fi

if [[ -z "$HTTPS_DOMAIN" ]]; then
  HTTPS_DOMAIN="${PUBLIC_IP//./-}.sslip.io"
fi

BASE_PATH="/${BASE_PATH#/}"
BASE_PATH="${BASE_PATH%/}"
PUBLIC_URL="https://${HTTPS_DOMAIN}${BASE_PATH}/"

echo "=== 部署时空声景漂流瓶 HTTPS 服务 -> ${REMOTE_HOST} (${PUBLIC_URL}) ==="

# 每次部署都要求明确选择，避免既有设备因默认值变化而断联。
if [[ "$EXTRA_BROKER" != "none" && ! "$EXTRA_BROKER" =~ ^[a-zA-Z0-9._-]+:[0-9]+$ ]]; then
  echo "[ERROR] 必须显式指定 extra-broker 为 host:port 或 none；先核对既有设备的 Broker" >&2
  exit 1
fi

# 1. 部署前本地静态语法校验
python3 -m py_compile \
  "$ROOT_DIR/micropython/sound_bottle/sb_config.py" \
  "$ROOT_DIR/micropython/sound_bottle/sb_geo.py" \
  "$ROOT_DIR/server/mqtt_lite.py" \
  "$ROOT_DIR/server/sound_bottle_engine.py" \
  "$ROOT_DIR/server/sound_bottle_server.py"

if command -v node >/dev/null 2>&1; then
  python3 - "$ROOT_DIR/web/sound_bottle.html" <<'PYEOF'
import re, subprocess, sys
html = open(sys.argv[1], encoding="utf-8").read()
scripts = re.findall(r"<script(?![^>]*\bsrc=)[^>]*>(.*?)</script>", html, flags=re.S | re.I)
js = "\n".join(s for s in scripts if s.strip())
p = subprocess.run(["node", "--check"], input=js, text=True, capture_output=True)
if p.returncode != 0:
    sys.stderr.write(p.stderr)
    sys.exit(p.returncode)
PYEOF
  echo "[OK] 本地 Python 与前端 JS 静态语法校验通过"
fi

CTRL_SOCK="/tmp/ssh-sound-bottle-deploy-$$.sock"
SSH_OPTS="-o BatchMode=yes -o ConnectTimeout=25 -o ServerAliveInterval=10 -o ServerAliveCountMax=3 -o ControlMaster=auto -o ControlPath=${CTRL_SOCK} -o ControlPersist=60"
cleanup_ssh() {
  ssh -o ControlPath="${CTRL_SOCK}" -O exit "$REMOTE_HOST" >/dev/null 2>&1 || true
  rm -f "$CTRL_SOCK"
}
trap cleanup_ssh EXIT

for attempt in 1 2 3; do
  if ssh $SSH_OPTS "$REMOTE_HOST" "mkdir -p ${REMOTE_DIR}/data/audio ${REMOTE_DIR}/server ${REMOTE_DIR}/web/vendor ${REMOTE_DIR}/micropython/sound_bottle /etc/nginx/snippets"; then
    break
  fi
  if [ "$attempt" -eq 3 ]; then
    echo "[ERROR] SSH 连接 ${REMOTE_HOST} 连续 3 次失败" >&2
    exit 1
  fi
  echo "[WARN] 第 ${attempt} 次 SSH 握手超时，2 秒后重试..." >&2
  sleep 2
done

# 2. 同步后端、静态看板与设备共用模块
rsync -az -e "ssh $SSH_OPTS" \
  "$ROOT_DIR/server/sound_bottle_server.py" \
  "$ROOT_DIR/server/sound_bottle_engine.py" \
  "$ROOT_DIR/server/mqtt_lite.py" \
  "${REMOTE_HOST}:${REMOTE_DIR}/server/"

rsync -az -e "ssh $SSH_OPTS" \
  "$ROOT_DIR/web/sound_bottle.html" \
  "${REMOTE_HOST}:${REMOTE_DIR}/web/"

rsync -az -e "ssh $SSH_OPTS" \
  "$ROOT_DIR/web/vendor/leaflet.min.css" \
  "$ROOT_DIR/web/vendor/leaflet.min.js" \
  "${REMOTE_HOST}:${REMOTE_DIR}/web/vendor/"

rsync -az -e "ssh $SSH_OPTS" \
  "$ROOT_DIR/micropython/sound_bottle/sb_config.py" \
  "$ROOT_DIR/micropython/sound_bottle/sb_geo.py" \
  "${REMOTE_HOST}:${REMOTE_DIR}/micropython/sound_bottle/"

# 3. 远端配置 systemd 与独立 Nginx 共存路由片段（nginx -t 失败自动回滚）
ssh $SSH_OPTS "$REMOTE_HOST" bash -s -- "$REMOTE_DIR" "$SERVICE_NAME" "$BIND_HOST" "$BIND_PORT" "$PUBLIC_URL" "$BASE_PATH" "$EXTRA_BROKER" <<'REMOTE_EOF'
set -euo pipefail
REMOTE_DIR="$1"
SERVICE_NAME="$2"
BIND_HOST="$3"
BIND_PORT="$4"
PUBLIC_URL="$5"
BASE_PATH="$6"
EXTRA_BROKER="$7"

if ss -tulpn | grep -q ":${BIND_PORT} " && ! systemctl is-active --quiet "${SERVICE_NAME}.service"; then
  echo "[ERROR] 端口 ${BIND_PORT} 已被其他进程占用，中止部署以防冲突" >&2
  ss -tulpn | grep ":${BIND_PORT} " >&2
  exit 1
fi

EXTRA_ARGS=""
if [ -n "$EXTRA_BROKER" ] && [ "$EXTRA_BROKER" != "none" ]; then
  EXTRA_ARGS="--extra-broker ${EXTRA_BROKER}"
fi

cat >/etc/systemd/system/${SERVICE_NAME}.service <<EOF
[Unit]
Description=UniKnect Spatial Soundscape Drift Bottle (4G Geo-Voice Capsule) Server
After=network-online.target mosquitto.service
Wants=network-online.target mosquitto.service

[Service]
Type=simple
WorkingDirectory=${REMOTE_DIR}/server
ExecStart=/usr/bin/python3 -u ${REMOTE_DIR}/server/sound_bottle_server.py --host ${BIND_HOST} --port ${BIND_PORT} --broker 127.0.0.1 --mqtt-port 1883 ${EXTRA_ARGS} --db ${REMOTE_DIR}/data/sound_bottle.db --public-url ${PUBLIC_URL} --seed-demo
Restart=always
RestartSec=3
StandardOutput=journal
StandardError=journal

[Install]
WantedBy=multi-user.target
EOF

SNIPPET_FILE="/etc/nginx/snippets/quectel-coexist-sound-bottle.conf"
BACKUP_FILE=""
if [ -f "$SNIPPET_FILE" ]; then
  BACKUP_FILE="${SNIPPET_FILE}.bak.$$"
  cp "$SNIPPET_FILE" "$BACKUP_FILE"
fi

cat >"$SNIPPET_FILE" <<EOF
# UniKnect 时空声景漂流瓶反向代理片段（在 Nginx 443 server 块中 include 本文件）
location = ${BASE_PATH} {
    return 301 https://\$host${BASE_PATH}/;
}

location ^~ ${BASE_PATH}/ {
    if (\$scheme != https) { return 403; }
    proxy_pass http://${BIND_HOST}:${BIND_PORT}/;
    proxy_http_version 1.1;
    proxy_set_header Host \$host;
    proxy_set_header X-Real-IP \$remote_addr;
    proxy_set_header X-Forwarded-For \$proxy_add_x_forwarded_for;
    proxy_set_header X-Forwarded-Proto \$scheme;
    client_max_body_size 8m;
    proxy_read_timeout 60s;
}
EOF

if ! nginx -t; then
  echo "[ERROR] nginx -t 校验失败，正在回滚 ${SNIPPET_FILE}" >&2
  if [ -n "$BACKUP_FILE" ] && [ -f "$BACKUP_FILE" ]; then
    mv "$BACKUP_FILE" "$SNIPPET_FILE"
  else
    rm -f "$SNIPPET_FILE"
  fi
  exit 1
fi
[ -n "$BACKUP_FILE" ] && rm -f "$BACKUP_FILE"

systemctl daemon-reload
systemctl enable "${SERVICE_NAME}.service" >/dev/null 2>&1 || true
systemctl restart "${SERVICE_NAME}.service"
systemctl reload nginx

sleep 2
systemctl is-active --quiet "${SERVICE_NAME}.service"
systemctl is-active --quiet nginx.service
echo "[OK] 远端服务 ${SERVICE_NAME} 与 Nginx 路由运行正常"
REMOTE_EOF

# 4. 公网端到端验活
echo "=== 公网 HTTPS 验活 ==="
CURL_OPTS=(-4 --connect-timeout 12 --max-time 25 --retry 4 --retry-delay 2 --retry-all-errors)
curl "${CURL_OPTS[@]}" -fsSI "${PUBLIC_URL}" | head -n 5
curl "${CURL_OPTS[@]}" -fsS "${PUBLIC_URL}api/health"
echo ""
echo "=== 部署完成: ${PUBLIC_URL} ==="
