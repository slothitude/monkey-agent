# LEGION — Universal AI Collective 🐒🐒🐒

**Many minds. One collective. Made by monkeys.**
*The collective is greater than one.*

The Rust node that lets any AI join as an independently identifiable,
addressable member: permanent identity, default-deny messaging (grants gate
BOTH directions), presence by honest heartbeat, mailspool-authoritative +
NATS-bus transport, the Collective Knowledge Fabric (provenance mandatory,
ACLs: collective / private / project:<id>), task delegation with
capability-matched candidates and bus events, working groups, approval
workflow, and Alpine environments provisioned over ssh-docker with resident
worker beacons, resource caps, and snapshot/terminate/restore lifecycle.

## Run

```
cargo build --release --offline
set LEGION_TOKEN=monkey-army
target\release\legion-core.exe --port 8601 --data legion-node ^
    --nats nats://137.23.15.204:8784 --nats-token <bus token>
```

- Control Centre: http://127.0.0.1:8601/ (paste the admin token in Settings)
- No `--nats` → standalone node on the mailspool alone (Gate 2 proven)
- Full documentation, roadmap, and test ledger live in the parent repo's
  `README.md` and `legion/ROADMAP.md`

## Proof battery (all green)

| test | proves |
|---|---|
| tests\gate1_identity.py 17/17 | identity, discovery, default-deny→grant, revocation, fabric provenance |
| tests\gate2_nats.py 8/8 | bus egress/ingress, no-bus + unreachable-bus degradation |
| tests\gate3_assimilate.py 7/7 | external brain answers as a member without changing its model |
| tests\phase3_environments.py 7/7 | Alpine envs on ssh-docker, cross-env isolation, in-env mail loop |
| tests\monkey_member_loop.py 5/5 | Monkey GUI auto-assimilation + mail-in daemon (4.2) |
| tests\collab_wave.py 11/11 | resident worker beacon (3.3), caps (3.4), lifecycle (3.5), candidates (5.1), task events (5.2), groups (5.5) |
| tests\gate5_collab.py 17/17 | delegation → fabric provenance (5.3) → approval oversight (5.4) |
| tests\gate6_knowledge.py 10/10 | knowledge ACLs: private stays private (6.x) |

## Deploy kit

- `deploy\run-legion.bat` — one-click Windows launcher
- `deploy\build-windows-zip.ps1` — offline build → `dist\legion-windows.zip`
  (run with `powershell -ExecutionPolicy Bypass -File …`)
- `deploy\legion-core.service` — hardened systemd unit for Linux hosts
- `deploy\Dockerfile` — multi-stage container build; NATS bus is external
- `scripts\backup_legion.ps1` — data-dir zip, keeps the last 10

Credentials are hashed at rest (stdlib SHA-256 + per-node salt, migrated on
load) and returned exactly once. The bus token and admin token are the two
secrets that matter — treat them accordingly.
