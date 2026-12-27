# LEGION

> **Many minds. One collective. Made by monkeys.**
> *The collective is greater than one.*

LEGION is a **Borg-like entity**: a bunch of AI agents — monkeys 🐒 — that
function as **one being**. That being is **Legion**. He is not a framework
you configure; he is a project manager who **controls a bunch of monkeys**:
he absorbs them into the collective, learns what each can do, hands each the
work it is best at, remembers everything they learn, and answers as one
voice.

```
   you talk to LEGION ──► Legion thinks ──► Legion delegates
                                                    │
        ┌───────────────┬───────────────┬──────────┘
        ▼               ▼               ▼
     monkey-a       monkey-b       monkey-c      … every monkey keeps
   (rust, coding)  (chat, brain)  (alpine env)    its name, its body,
        │               │               │        and its own mind —
        └───────────────┴───────────────┘        the Borg never got
                         ▼                        that part right.
              results → collective memory
```

## What Legion is

- **One being, many hands.** Each monkey is an independently identifiable,
  addressable member with its own capabilities and its own body. Legion is
  the layer that makes them act as a single organism.
- **A project manager.** Give Legion a task and he matches it to the monkeys
  whose capabilities fit, delegates with your permission rules, watches
  progress events on the bus, files the result into collective memory, and
  asks a human before anything dangerous.
- **Assimilating, but honest.** Like the Borg, Legion assimilates: any AI —
  a Monkey instance, a Claude-based agent, an LM Studio brain, big-llm's
  lanes — can join as a member without changing its model. Unlike the Borg,
  assimilation is voluntary, identity is permanent, and revocation works:
  a monkey keeps its name, keeps its mind, and can leave.
- **Default-deny.** Nothing in the collective talks to anything else without
  an explicit grant — and grants gate BOTH directions. Oversight is human:
  dangerous actions open an approval request that only the admin can decide.
- **Contract-governed.** The model proposes; a deterministic kernel decides
  what is authorised; the ledger records (see `VISION.md` §9). The Executive
  thinks through the collective but its proposals pass a wire-key gate, its
  verdicts are deterministic, and every tick chains into a hash ledger.

Monkey is the agent implementation; a Monkey is an individual member; an
army of Monkeys is LEGION.

## How Legion orchestrates his monkeys

| Faculty | Mechanism | Where |
|---|---|---|
| **Assimilation** | a harness registers; a member is born with permanent identity, capabilities, and (if it has one) its own Alpine environment | `POST /v1/harnesses` → `POST /v1/members/register`; GUI auto-assimilation via `MINION_LEGION_URL`; `monkey_member.py daemon` |
| **Presence** | honest heartbeats — a member is "available" only while something alive beats for it; every env even heartbeats **from inside its own container** | `POST /v1/members/{id}/heartbeat` |
| **Discovery** | "who can do X?" — capability search across the directory; task creation returns capability-matched candidates, available monkeys first | `GET /v1/discovery?capability=rust` |
| **Delegation** | the task lifecycle: create → assign (permission-checked) → progress → complete/fail; every transition is an event on the bus (`LEGION.v1.task.<id>.events`) | `POST /v1/tasks`, `/assign`, `/progress`, `/complete` |
| **Conversation** | the node speaks OpenAI — any chat to a member becomes `member.query` mail, the member answers through its own brain, correlated by `reply_to`; Monkey's GUI auto-answers collective mail through its own provider, so the loop closes on both ends | `POST /v1/chat/completions` (shim), `gui/legion_connector.py` |
| **Memory** | the Collective Knowledge Fabric: provenance mandatory, conflicting claims preserved, never silently merged; ACLs — `collective`, `private`, `project:<id>`; a monkey's chat sessions become private fabric automatically | `POST/GET /v1/knowledge`, `session_ingest.py` |
| **Results feed the fabric** | a completed task automatically becomes a knowledge item with provenance `task:<id>` and contributor = assignee | task `complete`/`fail` |
| **Oversight** | `approval.request` mail opens a queue only the admin sees; the decision rides back as `approval.response` | `GET /v1/approvals`, `POST /v1/approvals/{id}/decide` |
| **Groups** | address `group:<id>` and the mail fans out — but only to pairs the sender is individually granted to reach; default-deny survives crowds | `POST /v1/groups`, `POST /v1/messages` |
| **Bodies** | every member can own an Alpine Linux environment (ssh-docker on a Linux host), resource-capped (`--memory/--cpus`), snapshotted/restored by the directory — identity survives body replacement | `POST /v1/environments/{id}/provision`, `/snapshot`, `/terminate`, `/restore` |
| **Federation** | collectives of collectives: nodes exchange **signed directory manifests** (names, capabilities, presence — never credentials, never messages) and each sees the others' monkeys in discovery, marked and non-actionable | `GET /v1/federation/manifest`, `POST /v1/federation/pull` |
| **Transport** | mailspool is authoritative; the NATS bus rides on top — the node serves, ingests, and delivers with the bus gone entirely | Gate 2 proven: no-bus + unreachable-bus modes |

## The proof (all green, live battery)

| battery | score | proves |
|---|---|---|
| gate1_identity | 17/17 | identity, discovery, default-deny→grant, revocation, fabric provenance |
| gate2_nats | 8/8 | bus egress/ingress; no-bus and unreachable-bus degradation |
| gate3_assimilate | 7/7 | an external brain answers as a member without changing its model |
| phase3_environments | 7/7 | Alpine envs over ssh-docker; cross-env isolation; mail inside containers |
| monkey_member_loop | 5/5 | Monkey GUI auto-assimilates; mail-in daemon answers via its own brain |
| collab_wave | 11/11 | resident worker beacons, resource caps, snapshot/terminate/restore, candidates, task events, groups |
| gate5_collab | 17/17 | delegation → fabric provenance → human approval oversight |
| gate6_knowledge | 10/10 | private knowledge stays private; collective knowledge shared |
| gate63_sessions | 14/14 | chat sessions become private fabric, once per change |

Federation v1 proven live two-node: signed manifest → pull → wrong-secret
rejected → merged discovery. Credentials are hashed at rest (stdlib
SHA-256 + per-node salt, migrated on load) and returned exactly once.

## Run it

```
cargo build --release --offline
set LEGION_TOKEN=monkey-army          # choose your own
target\release\legion-core.exe --port 8601 --data legion-node ^
    --nats nats://<bus-host>:8784 --nats-token <bus token>
```

- Control Centre: http://127.0.0.1:8601/ — paste the admin token in Settings
- No bus flags → standalone node on the mailspool alone
- `LEGION_FED_SECRET=<secret>` → federation endpoints wake up

## Deploy

- `deploy/run-legion.bat` — one-click Windows launcher
- `deploy/lappy-build.sh` — builds the Linux image + raw binary via Docker on
  any Linux host (the build stage needs crates.io once for serde/serde_json/
  anyhow/chrono)
- `deploy/deploy-node.sh` — docker or hardened-systemd install on lappy/pi/VPS
- `deploy/FEDERATION.md` — the fleet rehearsal runbook
- `scripts/backup_legion.ps1` — data-dir zip, keeps the last 10

## Honest ledger

SQLite behind the Store is designed-in (shapes match) but deferred until
crates.io is reachable from the build host. Cross-node messaging is
federation v2. The VPS/pi rehearsal legs are scripted; rog + lappy are the
proven pair.

**LEGION — the collective is greater than one. Made by monkeys. 🐒🐒🐒**
