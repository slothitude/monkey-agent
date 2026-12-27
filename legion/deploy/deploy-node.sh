#!/usr/bin/env bash
# ============================================================================
# deploy-node.sh — install/upgrade a LEGION core node on a Linux host (row 7.6).
# Run ON the target: lappy / pi / VPS. Two paths (auto-detected; --docker / --binary):
#   docker : local image legion-core:latest (built by deploy/lappy-build.sh; move via
#            `sudo docker save legion-core:latest | ssh <host> 'sudo docker load'`)
#   binary : installs ./legion-core-linux (scp'd from lappy) to /opt/legion + hardened
#            systemd unit modeled on deploy/legion-core.service
# Fleet env: LEGION_TOKEN (admin; required unless /etc/legion/token exists), LEGION_BUS_URL
#   (default nats://137.23.15.204:8784), LEGION_BUS_TOKEN (omit => bus-less), LEGION_FED_SECRET
#   (federation v1, same value fleet-wide; see deploy/FEDERATION.md — commented until 7.3).
# Idempotent: rerun = reconfigure + RESTART; node data (/var/lib/legion) survives.
# ============================================================================
set -euo pipefail
step() { printf '\n==> %s\n' "$*"; }
MODE=auto
case "${1:-}" in --docker) MODE=docker ;; --binary) MODE=binary ;; "") ;; *) echo "usage: $0 [--docker|--binary]"; exit 2 ;; esac
[ "$(uname -s)" = "Linux" ] || { echo "FATAL: Linux hosts only"; exit 1; }
BUS_URL="${LEGION_BUS_URL:-nats://137.23.15.204:8784}"
BUS_TOKEN="${LEGION_BUS_TOKEN:-}"
PORT=8601
DATA_DIR=/var/lib/legion
SUDO=""; [ "$(id -u)" -eq 0 ] || SUDO="sudo"
DOCKER=""
if docker info >/dev/null 2>&1; then DOCKER="docker"
elif $SUDO docker info >/dev/null 2>&1; then DOCKER="sudo docker"
fi
if [ "$MODE" = auto ]; then if [ -n "$DOCKER" ]; then MODE=docker; else MODE=binary; fi; fi
step "mode=$MODE  bus=$BUS_URL  data=$DATA_DIR"

install_docker() {
  [ -n "$DOCKER" ] || { echo "FATAL: no working docker here — run with --binary"; exit 1; }
  if ! $DOCKER image inspect legion-core:latest >/dev/null 2>&1; then
    echo "FATAL: image legion-core:latest not on this host."
    echo "  from lappy: sudo docker save legion-core:latest | ssh $USER@<host> 'sudo docker load'"
    exit 1
  fi
  step "docker: data dir + (re)create container"
  $SUDO mkdir -p "$DATA_DIR"
  $DOCKER rm -f legion-node >/dev/null 2>&1 || true
  args=( run -d --name legion-node --restart unless-stopped
         -p "$PORT:8601" -v "$DATA_DIR:/data"
         -e "LEGION_TOKEN=${LEGION_TOKEN:?export LEGION_TOKEN first}" )
  if [ -n "$BUS_TOKEN" ]; then args+=( -e "LEGION_BUS_TOKEN=$BUS_TOKEN" ); fi
  # federation v1 (7.3): LEGION_FED_SECRET env line, commented until it ships:
  # if [ -n "${LEGION_FED_SECRET:-}" ]; then args+=( -e "LEGION_FED_SECRET=$LEGION_FED_SECRET" ); fi
  # --entrypoint override: stock ENTRYPOINT binds 127.0.0.1 in-container — `docker -p` cannot forward that.
  args+=( --entrypoint /usr/local/bin/legion-core legion-core:latest
          --port "$PORT" --data /data --listen-all --nats "$BUS_URL" )
  if [ -n "$BUS_TOKEN" ]; then args+=( --nats-token "$BUS_TOKEN" ); fi
  $DOCKER "${args[@]}"
}

install_binary() {
  step "binary: locate legion-core-linux"
  HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
  if [ -f "$HERE/legion-core-linux" ]; then BIN_SRC="$HERE/legion-core-linux"
  elif [ -f ./legion-core-linux ]; then BIN_SRC=./legion-core-linux
  else echo "FATAL: legion-core-linux not found (scp it from lappy — see deploy/lappy-build.sh)"; exit 1
  fi
  step "binary: user + dirs + /opt/legion/legion-core"
  getent passwd legion >/dev/null || $SUDO useradd --system --home-dir /opt/legion --shell /usr/sbin/nologin legion
  $SUDO install -d -o legion -g legion -m 755 "$DATA_DIR" /opt/legion /etc/legion
  $SUDO install -m 755 "$BIN_SRC" /opt/legion/legion-core
  step "binary: /etc/legion/{token,bus.env}"
  if [ -n "${LEGION_TOKEN:-}" ]; then
    printf 'LEGION_TOKEN=%s\n' "$LEGION_TOKEN" | $SUDO tee /etc/legion/token >/dev/null
  elif [ ! -f /etc/legion/token ]; then
    echo "FATAL: export LEGION_TOKEN (no existing /etc/legion/token to keep)"; exit 1
  else echo "LEGION_TOKEN not exported — keeping existing /etc/legion/token"; fi
  printf 'LEGION_CORE_BUS_ARGS="--nats %s%s"\n' "$BUS_URL" "${BUS_TOKEN:+ --nats-token $BUS_TOKEN}" \
    | $SUDO tee /etc/legion/bus.env >/dev/null
  $SUDO chown legion:legion /etc/legion/token /etc/legion/bus.env
  $SUDO chmod 600 /etc/legion/token /etc/legion/bus.env
  step "binary: systemd unit"
  # Modeled on deploy/legion-core.service; honest delta: core reads the LEGION_TOKEN env var
  # (LEGION_TOKEN_FILE is NOT implemented in core), so the token file is an env file.
  $SUDO tee /etc/systemd/system/legion-core.service >/dev/null <<'UNIT'
[Unit]
Description=LEGION Core — Universal AI Collective node
After=network-online.target
Wants=network-online.target
[Service]
Type=simple
User=legion
Group=legion
EnvironmentFile=-/etc/legion/bus.env
EnvironmentFile=-/etc/legion/token
# federation v1 (7.3) fleet secret, SAME VALUE fleet-wide — uncomment when live:
# Environment=LEGION_FED_SECRET=<paste-fleet-secret>
ExecStart=/opt/legion/legion-core --port 8601 --data /var/lib/legion --listen-all $LEGION_CORE_BUS_ARGS
Restart=on-failure
RestartSec=3
NoNewPrivileges=true
ProtectSystem=strict
ReadWritePaths=/var/lib/legion
ProtectHome=true
PrivateTmp=true
[Install]
WantedBy=multi-user.target
UNIT
  step "binary: enable + restart (idempotent)"
  $SUDO systemctl daemon-reload
  $SUDO systemctl enable legion-core >/dev/null
  $SUDO systemctl restart legion-core
}

case "$MODE" in docker) install_docker ;; binary) install_binary ;; esac

step "verify /health on 127.0.0.1:$PORT"
UP=""
for _ in $(seq 1 20); do curl -fsS "http://127.0.0.1:$PORT/health" >/dev/null 2>&1 && { UP=1; break; }; sleep 1; done
if [ -z "$UP" ]; then
  echo "node NOT healthy — last logs:"
  if [ "$MODE" = docker ]; then $DOCKER logs --tail 30 legion-node; else $SUDO journalctl -u legion-core -n 30 --no-pager; fi
  exit 1
fi
echo "NODE UP: $(curl -fsS "http://127.0.0.1:$PORT/health")"
LAN_IP="$(hostname -I 2>/dev/null | awk '{print $1}')"
echo "from rog:  curl http://${LAN_IP:-<this-host>}:$PORT/health"
echo "discovery: curl -s -H 'Authorization: Bearer <LEGION_TOKEN>' http://127.0.0.1:$PORT/v1/discovery"
