# LEGION — Full Program Step-Out

**Universal AI Collective · made by monkeys** 🐒
Companion to `VISION.md` (the owner's canon: one being, the eight systems,
the cognition loop, the five evolutionary stages) and `ARCHITECTURE.md`
(the freeze). This document steps every phase into concrete, house-specific
steps: what gets built, where it runs, what proves it done. Status marks:
`[x]` done · `[~]` started · `[ ]` pending.

**Evolutionary stages (VISION.md §7):** Stage 1 coordinated collective ✅ ·
Stage 2 adaptive orchestration ◐ (the Legion Executive lands now) ·
Stage 3 collective cognition ◐ · Stage 4 autonomous operation ·
Stage 5 distributed Legion ◐ (federation v1 live rog↔lappy).
The Executive follows the owner's EIC discipline: the brain's reply is a
PROPOSAL (fixed wire keys, authority-class keys rejected at the gate),
verdicts come from a deterministic evaluator, communication ≠ authority,
and every tick chains into a hash-ledger.

---

## WHERE WE ARE — Phase 0–1 complete

- [x] Phase 0 architecture freeze (`ARCHITECTURE.md` rev 2): identity law,
      envelope, permissions default-deny, knowledge fabric, army-of-monkeys
- [x] `legion-core` single binary: members, harnesses, presence (heartbeat-
      derived), discovery, mailspool messaging, tasks, environments (records),
      knowledge fabric, permissions, audit, SSE
- [x] `/v1` public API per spec §29; bearer auth (admin / harness / member);
      revoked credentials cannot reconnect
- [x] Control Centre GUI (graphite + emerald, 9 sections, emblem header + favicon)
- [x] Gate 1 **PASSED**: `tests/gate1_identity.py` 17/17 — two harnesses,
      two members, discovery, deny→allow messaging, revocation, fabric
      challenge→supersede with provenance
- [x] Windows packaging: exe carries the emblem icon + VERSIONINFO via
      dependency-free `build.rs` driving the SDK's `rc.exe` (winres-equivalent)
- [x] `monkey_member.py` assimilation connector (register/daemon/send/inbox)
- [x] Node live on rog: `http://127.0.0.1:8601` (token: set via `LEGION_TOKEN`)
- [x] Docker headless story for the sibling product (`Dockerfile` at repo root)

---

## PHASE 2 — Messaging: NATS transport (Gate 2)

**Goal:** members exchange messages through the bus without knowing each
other's network addresses; the directory stays authoritative and keeps
working when NATS is down (principle 14).

| Step | Work | Where | Notes |
|---|---|---|---|
| 2.1 | [x] Provision `nats-server` **v2.10.7** (token auth, systemd `nats-server`, monitor :8222) | **house-node-x86** (OCI VPS) | **bus: `nats://137.23.15.204:8784`** — token in `/etc/nats-server.conf` on the VPS |
| 2.1a | [!] OCI anomaly: TCP 4222 rule stored in the Default Security List (API confirms) but dataplane still rejects from every vantage (rog, retromonkey); 8784 passes clean → bus moved to 8784. Owner may raise with OCI console/support; until then **8784 is the bus port** | — | 4222 rule left in place for when it heals |
| 2.2 | [x] Subject mapping frozen: `LEGION.v1.member.<id>.inbox`, `.broadcast`, `LEGION.v1.task.<id>.events`, `LEGION.v1.node.<node>.presence`, `LEGION.v1.proof` (dev) | ARCHITECTURE note | identity never derived from subjects |
| 2.3 | [x] `NatsTransport`: stdlib TCP client (`src/nats.rs`) — wire proven rog↔VPS. **Hard-won lesson:** nats-server keys client subs by sid; a reused sid "1" silently REPLACED earlier subscriptions (diagnosed via the monitor's `/subsz?subs=1`) — unique sids fixed it | legion-core | async-nats swap-in when crates.io returns |
| 2.4 | [x] Transport integration: `--nats <url>` + `--nats-token` (env `LEGION_NATS`/`LEGION_NATS_TOKEN`); health+stats report transport state; HTTP-accepted messages publish to `LEGION.v1.member.<id>.inbox`; envelopes arriving there ingest into the mailspool tagged `metadata.via="bus"`; new members auto-subscribe | legion-core | principle 14 ✓ |
| 2.5 | [~] Delivery acks + task events over the bus (mailspool marks delivered on read; task events pending) | legion-core + connector | |
| 2.6 | [ ] Connector `daemon --nats ...` inbox subscription | connector | |
| 2.7 | [x] **Gate 2 PASSED — 8/8** (`tests/gate2_nats.py`): bus-connected boot, HTTP→bus egress, bus→mailspool ingress (via=bus), no-bus node serves, unreachable-bus node serves. The shared house bus is never taken down; unreachable-bus nodes stand in for the outage | tests | spec §38 + principle 15 ✓ |

Done when: Gate 2 prints `GATE-PASS: gate2`.

---

## PHASE 3 — Alpine environments (one AI, one Alpine)

**Goal:** every native member gets an isolated runtime; two members cannot
touch each other's private files.

| Step | Work | Where | Notes |
|---|---|---|---|
| 3.1 | [x] Environment host: WSL2 on rog is admin-gated (sandbox) → **owner picked Lappy**; docker + alpine:3.19 ready there. Network path without firewall admin: rog→lappy SSH **reverse tunnel** (:18601, loopback-bound) + **socat** 0.0.0.0:18602 on lappy → containers reach the node at `172.17.0.1:18602` (proven from inside alpine) | lappy | no elevation needed anywhere |
| 3.2 | [x] Environment Manager v1 in legion-core: `POST /v1/environments/{id}/provision` → `ssh aaron@192.168.0.33 sudo docker run -d --name legion-<id> --label legion.env=<id> alpine:3.19 sleep infinity` (state machine created→provisioning→running/failed, audited, persisted); `POST …/exec` runs `sh -c` inside the env (sq-quoted, output captured, 409 unless running); host overridable via `LEGION_DOCKER_HOST` | legion-core `store::ssh_run`/`sq` | keeps the frozen API shape |
| 3.3 | [x] Resident worker beacon: provision installs `/worker.sh` (busybox wget poll loop) inside the container — the env heartbeats **its own member from inside Alpine**, presence proven by the runtime (proven: member went online from its env). Mail handling stays exec-driven v1 | env template | |
| 3.4 | [x] Resource caps on provision: `--memory` / `--cpus` flags (default 256m/1 cpu; proven 192m/0.5), sanitised inputs; containers are default-isolated (own fs/net ns, no published ports) | env config | spec §8: no shared writable fs ✓ |
| 3.5 | [x] Lifecycle: `POST …/snapshot` (docker commit → legion-snap-<id>), `POST …/terminate` (rm -f → destroyed), `POST …/restore` (re-run from the snapshot, same container name). **Proven: a private file survived the env replacement** — identity lives in the directory, data in the snapshot | legion-core | spec §9 ✓ |
| 3.6 | [x] Linux path first (owner's call): ssh-docker driver IS the lappy path; Windows WSL2 path slots in behind the same /v1 API later | — | reversed from plan, owner's desk won |
| 3.7 | [x] **Acceptance PASSED — 7/7** (`tests/phase3_environments.py`): two members provisioned into separate Alpine containers on lappy; alpha's `/root/env-secret.txt` invisible to beta (MVP #10); the full mail loop ran INSIDE the envs via busybox wget — alpha → member.query → directory → beta → member.response "42" → alpha (MVP #9) | tests | spec §39 acceptance ✓ |

Done when: two alpine envs run side-by-side with proven isolation.

---

## PHASE 4 — Assimilation connectors & SDKs (Gate 3)

**Goal:** any existing AI joins without changing its underlying model.

| Step | Work | Notes |
|---|---|---|
| 4.1 | [x] **Harness loop v1: OpenAI-compatible shim** — `POST /v1/chat/completions` on legion-core turns any OpenAI client into a harness: `{model: "<member-name>"}` becomes member.query mail through the bus, the caller waits for the correlated member.response, an OpenAI completion comes back (**0.8 s roundtrip proven**). Auth: member bearer (grant-gated), harness bearer (speaks as its first member), admin as seed monkey. `providers.legion.json` makes it a Monkey provider | legion-core | the collective is just another brain to the outside |
| 4.2 | [x] **Monkey auto-assimilation + mail-in daemon** (`gui/legion_connector.py`, proven `tests/monkey_member_loop.py` 5/5): `MINION_LEGION_URL` turns the GUI into a collective member — one-time harness+member registration with the credential cached in `~/.minion/legion_member.json` (lost-identity recovery via admin credential rotation), heartbeats while open, member.query mail auto-answered through Monkey's OWN active provider (`~/.minion/providers.json`) and rendered in the chat window as tinted collective pills. The loop closes on both ends: chat → engine → LEGION OpenAI shim → collective (4.1), collective → connector → chat (here) | monkey gui | |
| 4.3 | [x] **External-brain bridge** `bridge_bigllm.py` — animates ONE member against big-llm (Anthropic wire) or any OpenAI endpoint (LM Studio/Monkey engine): rotates its credential, subscribes the member's inbox subject on the bus (wire keepalive: idle PING probes — an unanswered server PING disconnects after ~2 misses), heartbeats honest presence, **plus mailbox-polling safety net** deduped by message_id. Lessons: replies need the REVERSE grant too (default-deny gates both directions); a node restart must not kill the bridge (heartbeat loop tolerates connection-refused, stands down only on 401/403) | closes the loop with the owner's other project (read-only adapter) |
| 4.4 | [~] Local-model adapter: LM Studio member `lmstudio-lfm3-omni-2b` assimilated + animated by the resident bridge; remaining 5 LM Studio models + llama-swap roster enumerated on demand | LM Studio :1234 wire proven |
| 4.5 | Rust SDK crate `legion-client` (needs crates.io for deps; else copy-in module) | SDK priority list |
| 4.6 | TS SDK (single-file `legion-client.js`, fetch + SSE) for web embeds | no npm needed |
| 4.7 | [x] **Gate 3 PASSED — 7/7** (`tests/gate3_assimilate.py`, live node): the bridge animated `lmstudio-lfm3-omni-2b` — honest presence via authenticated heartbeats, explicit grants honored, `member.query` in → brain's own wire → `member.response` back with reply_to correlation, audit trail complete. Brain: LM Studio (OpenAI wire :1234, 2.3 s); big-llm gpt lane also verified on its Anthropic wire ("Paris" in 15.4 s). Lane states: gpt ✓ · deepseek/gemini/etc — CDP cold-launch failures (owner-side sweep) · mistral/huggingchat — lanes not configured | tests | spec §40 acceptance ✓ |

Done when: Gate 3 prints pass — an external brain participates as a member.

---

## PHASE 5 — Collective collaboration

| Step | Work | Notes |
|---|---|---|
| 5.1 | [x] Capability-matched candidates on task create: the 201 response carries up to 8 candidates (capability match, non-revoked, available-first, name-sorted) — discovery joins delegation | `tests/collab_wave.py` |
| 5.2 | [x] Task events over the bus: create/assign/progress/complete/fail/cancel publish to `LEGION.v1.task.<id>.events` (**proven**: a raw wire subscriber received the assigned event). The auto `task.request` envelope to the assignee + approval-queue denial remains open | ties §16 types together |
| 5.3 | [x] Results auto-contribute to the fabric: complete/fail auto-creates a knowledge item (kind experience, provenance `source: task:<id>`, contributor = assignee; **proven**: gate5 asserts the item exists and carries the result) | `tests/gate5_collab.py` |
| 5.4 | [x] Approval workflow: `approval.request` mail opens a pending queue row (`approvals.json`); `GET /v1/approvals` + `POST /v1/approvals/{id}/decide` (admin); the decision replies as an `approval.response` envelope from the seed monkey, correlated by reply_to (**proven** end-to-end in gate5). Control Centre has an Approvals view with pending badge + approve/deny | `tests/gate5_collab.py` + ui |
| 5.5 | [x] Working groups: `groups.json` store + `POST/GET /v1/groups`; addressing `to: group:<id>` fans out to every member the sender is individually granted to reach (**proven**: granted delivery + honest refusal of un-granted pairs, per-pair default-deny intact) | `tests/collab_wave.py` |
| 5.6 | [x] **Acceptance PASSED** — `tests/gate5_collab.py` 17/17: capability-matched discovery, delegation, fabric-recorded result, human approval oversight | spec §41 acceptance |

---

## PHASE 6 — Knowledge ACLs & private knowledge

| Step | Work | Notes |
|---|---|---|
| 6.1 | [x] `KnowledgeItem.access`: `collective` (default) / `project:<id>` / `private` — validated at create (400 on bad prefix); serde default keeps old data loading | frozen field addition (rev 3) |
| 6.2 | [x] Retrieval filters by ACL: admin sees all; a member sees collective + own private + own project items (projects are not yet entities — ownership by contribution is the documented simplification); harnesses act as their first owned member, else collective-only. List + search share one filter | search + SSE unchanged |
| 6.3 | [x] Conversation ingestion: `session_ingest.py` + a connector ingest loop — monkey sessions (`<home>/sessions/<id>.json`, engine shape mirrored) become **private** knowledge items, provenance `source: session:<id>`, hash-authoritative state (unchanged skipped, changed re-contributed as the newest digest; **proven**: gate63 14/14 incl. the ACL check — an outsider sees zero session items) | `tests/gate63_sessions.py` |
| 6.4 | [x] Knowledge ACL pills in Control Centre (collective faint / private amber / project blue) beside the existing status pills; challenges/supersedes already surfaced | §21: competing claims stay visible |
| 6.5 | [x] **Acceptance PASSED** — `tests/gate6_knowledge.py` 10/10: Outsider sees the collective item, cannot see private or project:alpha; OwnerA sees all three of their own | spec §42 acceptance |

---

## PHASE 7 — Production hardening

| Step | Work | Notes |
|---|---|---|
| 7.1 | [!] SQLite behind the `Store` — **deferred honestly**: rusqlite needs crates.io, which has been down all session; the JSON store stays canonical (atomic tmp+rename writes, shapes frozen). When crates.io returns, the shapes already match | needs crates.io |
| 7.2 | [x] Credential hashing — **stdlib SHA-256 (hand-rolled, test-vector-verified)** with a per-node salt; plaintext credentials stored as hashes transparently (migration on load), returned exactly once as before; rotation existed (PATCH rotate_credential), revoke = admin_status revoked | §7 security |
| 7.3 | [x] Federation v1 (**owner-approved this session**): signed node-directory manifest exchange — `GET /v1/federation/manifest` (names/capabilities/presence ONLY; sha256(secret + canonical body); no creds, no messages), `POST /v1/federation/pull` (admin; raw stdlib HTTP client, sig verified, upsert-by-url → `federated.json`), merged into discovery marked `federated: true` with node + node_url; `LEGION_FED_SECRET` env-only off-switch (403 honest). **Proven live, cross-machine rog↔lappy**: manifest → pull → bad-secret rejected → discovery merged (six members, three federated). Cross-node messaging = v2 | `deploy/FEDERATION.md` |
| 7.4 | [x] Backups: `scripts\backup_legion.ps1` — timestamped zip of the data dir, keeps the last 10; audit export rides the JSONL | |
| 7.5 | [x] Installers: `deploy\run-legion.bat`, `deploy\build-windows-zip.ps1`, `deploy\legion-core.service` (hardened systemd), `deploy\Dockerfile` (multi-stage; NATS bus external) | |
| 7.6 | [x] Live-fire: **rog + lappy both run nodes on the shared OCI bus, and they are FEDERATED** — the lappy leg is a docker image built on lappy (rust:1-bookworm; rog cannot cross-compile) running `legion-node` (:8601, bus-connected), pulled into rog's discovery over the LAN. pi/VPS legs scripted in `deploy/deploy-node.sh` + `deploy/lappy-build.sh` | §44 |

---

## PHASE 8 — the contract organism (owner canon: VISION.md §9)

Orchestration becomes contract interpretation. The EIC discipline: **models
propose; a deterministic kernel decides; the ledger records.**

- [x] 8.1 Contract records — kind project|work|membership|relationship, objective, owner, participants, obligations, permissions, prohibitions, conditions, evidence, completion; draft→active→suspended/fulfilled/breached/cancelled lifecycle; fulfil requires evidence (a contract is fulfilled on evidence, not assertion) — gate8 36/36 | the being is constituted by its contracts
- [x] 8.2 Nested loops — parent/child contracts; a child cannot outlive or redefine its parent; cancel/suspend cascade — gate8 cascade checks | coordination without losing coherence
- [x] 8.3 Delegation through contracts — `POST /v1/contracts/{id}/delegate`; deterministic kernel rules (participant, non-revoked, non-breached, verb permitted, prohibition substring refused) each 403 naming the SPECIFIC rule; a monkey receives an authorised responsibility with defined boundaries, never an unrestricted instruction — gate8 rule-by-rule refusals; the godot bridge is the living consumer | communication ≠ authority, in the collective
- [x] 8.4 Executive × contracts — the snapshot carries contract counts; breached contracts are named to the deliberation brain; the tick's proposal gate + hash ledger (landed with Executive v1) are the kernel seed — gate7 + gate9 | the Executive proposes through the collective, decides by rules
- [ ] 8.5 Evidence ledger unification — one tamper-evident chain across proposals, authorisations, actions, outcomes, verification (Executive deliberations + contract events + task outcomes); chain verified on restart | every decision has evidence
- [ ] 8.6 Constitution — the governing contracts themselves (identity law, default-deny, approval gates) become contracts subject to their own rules; learning may propose constitutional changes but only the approval process may enact them | nothing — not even Legion — is above its own rules

## PHASE 9 — the portable monkey (owner canon: VISION §10 + the MFS mandate)

- [x] 9.1 Godot bridge — the motor-system contract: a member-daemon (`bridge_godot.py`) with hands in Godot; receives a delegated build task, generates the full project, verifies with the REAL engine (headless import + run truth lines + zero script errors), completes the task with evidence. Landed + owner-reviewed: the flipper mech corrected after visual review (horizontal-axis pitch + inward yaw), self-look via movie-mode frames (the game photographs its own framebuffer — no desktop theft), gate10 15/15 | the collective builds things
- [x] 9.2 Monkey Fingerprinting System — one versioned blueprint format (`legion-monkey-fingerprint` v1), REPLICATE (same permanent id, new credentials — never copied, identity continuity incl. private fabric) and CLONE (new permanent id, selected inheritance, zero-grant default-deny birthright, lineage recorded); gate11 29/29; scanner UI in the Control Centre; §18 law | every monkey portable: file · QR · QR-GIF · video carriers ride the same format
- [x] 9.5 **LEGION Document Intelligence** — standalone organ (:8620, minion\docintel, gate12 22/22 + e2e 24/24 + exe smoke 9/9): OpenCV acquisition (quality gate, three preserved versions) → OCRia-nano + LiteParse (CPU) → verification (qwen35-vision LIVE via Lappy, 4.7s image answers; Jev on-demand; unverified never faked) → auditable records (source preserved, traceability, append-only); §19 law | LEGION can read paper
- [x] 9.3 Brain profiles — `Member.brain_profile` {primary, alternatives, mode: one_shot|agent|vision, interface, fallback: stop|next|loop}; PUT /v1/brain/{id} admin-only validate-then-apply (400s name the bad field, refused PUT applies nothing); GET /v1/members/{id}/brain with designation context; GET /v1/bigllm/models the honest external VIEW (unconfigured 503 "hidden, not faked" / unreachable 502 "models are a resource, availability is not authority" / no caching, no merging); designation-vs-profile law: the collective picks the brain (oldest executive), the profile personal and never overrides — gate13 25/25 ×2; Model Control Centre section in the member drawer | models are interchangeable resources
- [ ] 9.4 Model trust profiles + Model Development Education as a testable catalogue capability; local-preferred, Claude-optional-not-preferred (owner policy on record) | Legion's preferences come from demonstrated performance, not provider reputation

---

## THE MVP CHECKLIST (spec §44) — running score

| # | Criterion | Status |
|---|---|---|
| 1 | Human launches Control Centre | [x] |
| 2 | Harness registers itself | [x] (admin-created; GUI form) |
| 3 | Member obtains permanent identity | [x] |
| 4 | Directory finds the member | [x] |
| 5 | Member advertises capabilities | [x] |
| 6 | Presence reported correctly | [x] (heartbeat-derived; the bridge heartbeats its brain) |
| 7 | Two members communicate | [x] (mailspool + **NATS, Gate 2**) |
| 8 | Messaging across separate harnesses | [x] (Gate 1) |
| 9 | Two native members, independent Alpine envs | [x] **Phase 3 PASSED** (containers on lappy, mail loop ran inside them) |
| 10 | No cross-env private file access | [x] **proven** (alpha's secret unreadable by beta) |
| 11 | Permissions prevent unauthorised comms | [x] (default-deny proof) |
| 12 | Admin can suspend a member | [x] |
| 13 | Revoked creds cannot reconnect | [x] |
| 14 | Identity survives model replacement | [x] (model is just a field) |
| 15 | Directory runs with NATS offline | [x] **proven in Gate 2** (no-bus + unreachable-bus nodes) |

**Gates: Gate 1 ✅ 17/17 · Gate 2 ✅ 8/8 · Gate 3 ✅ 7/7 · Phase 3 ✅ 7/7 · Monkey-member ✅ 5/5 · Collab-wave ✅ 11/11 · Gate 5 ✅ 17/17 · Gate 6 ✅ 10/10 · Gate 6.3 ✅ 14/14 — MVP 15/15 COMPLETE · Phases 4–6 complete · 7.2/7.3/7.4/7.5 shipped · federation live (two-node proven).**

---

## OWNER DECISIONS (locked 2026-12-27)

1. **NATS home: OCI VPS** — house-node-x86 (137.23.15.204, Ubuntu 24.04).
   Always-on, public anchor for the collective; rog/lappy/pi connect out to it.
   Firewall: open 4222 (client) — 8222/JetStream later; token auth from day one.
2. **Phase 3 isolation on rog: WSL2-per-member** — `wsl --import legion-<member>`
   Alpine minirootfs per member; docker rootless stays the Linux-host path.
3. **Gate 3 external members: big-llm + LM Studio.** big-llm = the 7 web-brain
   lanes (Anthropic wire :8582). LM Studio = local models on :1234 —
   registered 2026-12-27: `lfm3-omni-2b, d1-omni-2b, glm-ocr, d1-2b,
   hermes4b, text-embedding-nomic-embed-text-v1.5`. Adapter:
   `legion/assimilate_locals.py` (idempotent; both services assimilated —
   node at 16 members / 13 online).

## DEPENDENCIES & RISKS (honest)

- **crates.io access** — offline all session. Everything so far is dependency-
  free by design. async-nats/rusqlite/uuid wait for network; the stdlib NATS
  client (2.3) is the house answer meanwhile.
- **WSL2 on rog** — Phase 3 prerequisite; owner confirms/enables.
- **pi DHCP drift** — .236 vs .237; verify before making pi the bus. Better:
  pin the lease on OpenWrt (192.168.0.2).
- **Docker Desktop daemon** — permission-denied from the agent sandbox;
  owner-run builds, or the CLI-on-behalf flow.
- **big-llm lane health** — gpt lane proven; claude lane cold-launch failure
  outstanding (owner-side sweep/SmartScreen check) before Gate 3 relies on it.

## DECISIONS WAITING ON THE OWNER

1. NATS home: **pi** (recommended, always-on) vs lappy vs OCI VPS?
2. Phase 3 isolation on rog: **WSL2-per-member** (recommended) vs Docker?
3. big-llm as the Gate-3 external member — fix the claude lane first, or use gpt?
