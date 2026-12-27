#!/usr/bin/env bash
# ============================================================================
# lappy-build.sh — build LEGION core for Linux ON LAPPY (row 7.6 prep).
#
# WHY: rog (Windows) has no linux-gnu target / cross-linker. Lappy
# (aaron@192.168.0.33, Ubuntu) has docker + network: the build stage
# rust:1-bookworm pulls serde/serde_json/anyhow/chrono from crates.io HERE.
#
# ONE-TIME — put the source on lappy. Run FROM ROG, in the repo's PARENT dir:
#   rsync -av --delete \
#     --exclude 'target/' --exclude 'legion-node/' --exclude 'backups/' \
#     --exclude 'dist/'  --exclude '__pycache__/' \
#     ./legion/ aaron@192.168.0.33:~/legion/
#   (no rsync on rog? `scp -r ./legion aaron@192.168.0.33:~/` works, then
#    on lappy: rm -rf ~/legion/target)
#
# THEN ON LAPPY:   bash ~/legion/deploy/lappy-build.sh
#
# Produces:
#   - image  legion-core:latest            (deploy/Dockerfile, context = repo root)
#   - binary <repo>/legion-core-linux      (raw ELF for docker-less hosts: pi/VPS;
#           extracted from the image so binary and image are the SAME build)
# ============================================================================
set -euo pipefail
step() { printf '\n==> %s\n' "$*"; }

REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$REPO"

step "0/4 sanity: repo root + docker"
[ -f Cargo.toml ] || { echo "FATAL: no Cargo.toml at $REPO — rsync the legion/ tree first"; exit 1; }
sudo docker info >/dev/null || { echo "FATAL: 'sudo docker' not working on this host"; exit 1; }

step "1/4 docker build (context=$REPO)"
# Matches deploy/Dockerfile exactly: COPY Cargo.toml Cargo.lock build.rs, src/,
# ui/, assets/ (ui/ + assets/ are include_str!/include_bytes!-embedded).
sudo docker build -f deploy/Dockerfile -t legion-core:latest .

step "2/4 proof: image present"
sudo docker images legion-core

step "3/4 extract raw linux binary -> $REPO/legion-core-linux"
sudo docker rm -f legion-extract >/dev/null 2>&1 || true
sudo docker create --name legion-extract legion-core:latest
sudo docker cp legion-extract:/usr/local/bin/legion-core ./legion-core-linux
sudo docker rm legion-extract >/dev/null
chmod +x ./legion-core-linux
file ./legion-core-linux 2>/dev/null || ls -lh ./legion-core-linux

step "4/4 done — next steps"
cat <<'EOF'

  pi :  scp legion-core-linux deploy/deploy-node.sh az@192.168.0.236:/tmp/
        then on pi:  cd /tmp && sudo LEGION_TOKEN=... LEGION_BUS_TOKEN=... \
                     bash deploy-node.sh --binary
  vps:  TODO — ssh lappy->VPS NOT confirmed (rog->VPS works via ~/.ssh/oracle_a1);
        check that leg before shipping the binary there (see deploy/FEDERATION.md).

  Optional smoke run on lappy (docker path; fill both tokens first).
  NOTE the --entrypoint override: the stock ENTRYPOINT binds 127.0.0.1 INSIDE
  the container, which `docker -p` cannot forward — --listen-all (0.0.0.0) is
  what makes the node LAN-reachable. Flags replace the ENTRYPOINT's env logic,
  so LEGION_BUS_URL/LEGION_BUS_TOKEN become --nats/--nats-token directly:
  # sudo docker run -d --name legion-lappy -p 8601:8601 \
  #   -v /opt/legion-data:/data \
  #   -e LEGION_TOKEN='<admin-token>' \
  #   --entrypoint /usr/local/bin/legion-core \
  #   legion-core:latest --port 8601 --data /data --listen-all \
  #     --nats 'nats://137.23.15.204:8784' --nats-token '<bus-token>'
  # curl http://127.0.0.1:8601/health
EOF
