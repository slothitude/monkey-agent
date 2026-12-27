# LEGION federation — operator runbook (rows 7.3 + 7.6)

**Honest status:** federation v1 (the manifest exchange + `/v1/federation/pull`)
**has landed** in the core (owner-approved; roadmap 7.3). Set
`LEGION_FED_SECRET` on every participating node and step 5 works today.
The rehearsal legs 0–4 below cover the fleet build; cross-node MESSAGING
remains federation v2.

## 1. What federation v1 IS

- **Signed node-directory manifest exchange** between independent LEGION
  nodes. A manifest is one node's directory slice: member **names**,
  **capabilities**, **presence** — nothing else. **No credentials, no messages,
  no mailspool** cross nodes in v1. Cross-node **messaging is federation v2**
  (not designed yet).
- Each node **signs** its manifest with `LEGION_FED_SECRET` — one shared
  secret, the same value fleet-wide. A puller verifies the signature before
  merging anything; unsigned/garbage manifests are dropped.
- **Merged discovery marking:** pulled members appear in `/v1/discovery`
  marked as federated (foreign node origin), so the Control Centre can tell
  local members from remote ones. Local identity stays node-local
  (ARCHITECTURE.md).

## 2. How rog pulls a remote manifest

On rog, against rog's own node (`<tok>` = rog's admin token, the remote node
must be LAN-reachable — `--listen-all` is on for both deploy paths):

    curl -s -X POST http://127.0.0.1:8601/v1/federation/pull \
      -H "Authorization: Bearer <tok>" \
      -d '{"url":"http://192.168.0.33:8601","secret":"<LEGION_FED_SECRET>"}'

Then verify the merge:

    curl -s -H "Authorization: Bearer <tok>" http://127.0.0.1:8601/v1/discovery

Remote members show up with the federated marker. Repeat with the pi's URL to
complete the mesh of manifests.

## 3. Fleet env vars (same story on every host)

| Var | Value | Notes |
|---|---|---|
| `LEGION_TOKEN` | fleet admin token | same value for the rehearsal; node reads it from env (`LEGION_TOKEN_FILE` is **not** implemented in core) |
| `LEGION_BUS_URL` | `nats://137.23.15.204:8784` | the fleet NATS bus, hosted on VPS house-node-x86 |
| `LEGION_BUS_TOKEN` | bus token | omit → node runs bus-less (mailspool only) |
| `LEGION_FED_SECRET` | one secret, fleet-wide | federation v1 signing; commented out in deploy files until 7.3 ships |

Keep tokens/secret out of shell history (leading-space prefix or a prompt).

## 4. Rehearsal runbook — first fleet: rog + lappy + pi

**Leg 0 — build kit (one-time, on lappy).** From rog, in the repo's parent
dir, ship the source (excludes `target/ legion-node/ backups/ dist/ __pycache__/`):

    rsync -av --delete \
      --exclude 'target/' --exclude 'legion-node/' --exclude 'backups/' \
      --exclude 'dist/'  --exclude '__pycache__/' \
      ./legion/ aaron@192.168.0.33:~/legion/

Then on lappy: `bash ~/legion/deploy/lappy-build.sh` → proof line
`sudo docker images legion-core` + a raw `legion-core-linux` in the repo root.

**Leg 1 — rog (already running).** Verify only:

    curl http://127.0.0.1:8601/health     # {"ok":true,...,"transport":...}

`transport` shows the NATS join state; rog's `run-legion.bat` maps
`LEGION_BUS_TOKEN` → `--nats nats://137.23.15.204:8784 --nats-token ...`.

**Leg 2 — lappy (docker).** On lappy (see `lappy-build.sh` for the exact
smoke-run command — the `--entrypoint … --listen-all` override is required,
the stock entrypoint binds loopback *inside* the container):

    sudo docker run -d --name legion-node --restart unless-stopped \
      -p 8601:8601 -v /var/lib/legion:/data -e LEGION_TOKEN='<admin-token>' \
      --entrypoint /usr/local/bin/legion-core legion-core:latest \
      --port 8601 --data /data --listen-all \
      --nats nats://137.23.15.204:8784 --nats-token '<bus-token>'

Or just `sudo LEGION_TOKEN=... LEGION_BUS_TOKEN=... bash deploy/deploy-node.sh --docker`.

**Leg 3 — pi (raw binary).** From lappy (same LAN):

    scp ~/legion/legion-core-linux ~/legion/deploy/deploy-node.sh az@192.168.0.236:/tmp/

On pi (needs sudo; exports the systemd path from `deploy-node.sh`):

    cd /tmp && sudo env LEGION_TOKEN=<admin-token> LEGION_BUS_TOKEN=<bus-token> \
      bash deploy-node.sh --binary

**Leg 4 — verify each leg.** `/health` per node, then discovery with the token:

    curl http://192.168.0.52:8601/health   # rog
    curl http://192.168.0.33:8601/health   # lappy
    curl http://192.168.0.236:8601/health  # pi
    curl -s -H "Authorization: Bearer <tok>" http://127.0.0.1:8601/v1/discovery   # per host

All three nodes on the same bus join one collective presence; the bus lives on
the VPS, so every node needs outbound reach to `137.23.15.204:8784`.

**Step 5 — federate (only once 7.3 is live in rog's binary):** the §2 pull,
once per remote node, then re-check `/v1/discovery` for the federated markers.

## 5. Honest TODO

- **VPS node leg:** unverified. SSH lappy→VPS is **not confirmed** (rog→VPS
  works with `~/.ssh/oracle_a1`). Before shipping the binary there, test
  `ssh ubuntu@137.23.15.204` from lappy; otherwise scp the binary from rog.
  The VPS already hosts the bus, so its node is optional for rehearsal v1.
- **Cross-node messaging is federation v2** — v1 shares presence/capability
  directories only. Don't promise mail across nodes.
- `deploy/legion-core.service` mentions `LEGION_TOKEN_FILE`; core reads the
  `LEGION_TOKEN` env var instead. `deploy-node.sh` handles this honestly
  (`/etc/legion/token` is an env file).
