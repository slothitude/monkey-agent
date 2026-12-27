# LEGION — Master Architecture Specification

**Universal AI Collective · contract-governed · made by monkeys** 🐒🐒🐒

> Humanity has divided artificial intelligence into separate products,
> providers, models and databases. These divisions are commercial and
> historical boundaries, not fundamental boundaries of intelligence.
> LEGION brings independent artificial intelligences into one collective
> ecosystem. Each intelligence retains its identity and individuality;
> information, knowledge, capabilities and collaboration become part of a
> common, authorised collective infrastructure.
>
> **Many minds. One being. Everything is a contract.**

Status: **rev 3 — the Master Architecture Specification** (2026-12-28).
This document is the reference against which every implementation decision
is tested. §0–§8 remain the Phase-0/1 frozen core; §9–§17 are the
contract-governed organism. VISION.md carries the owner's mandates as
narrative; this document carries them as LAW. Changes require an explicit
revision note and, for the five constitutional principles, an owner decision.

## The five constitutional principles (protected)

1. **One being, many minds.**
2. **Everything is a contract.**
3. **Models are interchangeable resources.**
4. **Authority is separate from intelligence.**
5. **Every consequential action produces evidence.**

## 0a. The Army of Monkeys (member-template law)

**Monkey is the agent implementation. A Monkey is an individual member.
Many Monkeys form part of LEGION.**

- Monkey is a *repeatable member blueprint*: one codebase (minion-rs engine +
  GUI), many isolated identities and environments.
- Each running instance = one LEGION member with its own permanent identity,
  harness, environment, `MINION_HOME` (sessions, memory, providers), MCP tools
  and specialisation (architecture / rust / python / testing / research /
  security / docs …).
- Members are equal regardless of template: Claude-based agents, Qwen agents,
  GLM agents and external services join through the same assimilation contract.
- The connector `legion/monkey_member.py` performs assimilation + heartbeat +
  mailbox for any Monkey instance (Gate-3 seed for other templates).
- LEGION never assumes a member's internal architecture — only the contract.

## 0b. The Collective Knowledge Fabric (frozen v1)

Core system alongside Directory and Messaging: **what does the collective know?**

Five mechanisms (spec §5 of the vision): ingestion, normalisation,
provenance, retrieval, consolidation. Phase-1 realisation:

- **KnowledgeItem**: `title, content, kind(fact|decision|research|code|
  conversation|experience), contributed_by(member), source(provenance string),
  confidence(0..1), tags[], status(active|challenged|superseded), supersedes,
  verifications[](ts, by_member, verdict support|challenge|verify, note)`.
- **Provenance is mandatory** — every item records its origin.
- **Conflicting claims are preserved, never merged**: a challenged item keeps
  its content, gains `challenged` status and the challenge note; a replacement
  is a NEW item linked by `supersedes`. No silent truth-merging, ever.
- **Retrieval**: scored substring search over title/tags/content, public to
  authenticated members (per-item ACLs arrive with Phase 6 private knowledge).
- **Consolidation**: challenge / verify / supersede are first-class API
  operations, audited, provenance kept.

## 0. The one non-negotiable principle

**Every AI that joins LEGION becomes an independently identifiable, addressable
and manageable member of the collective.**

Identity is permanent. Models, providers, environments and transports are
replaceable. Discovery never implies permission. The human administrator is
authoritative.

## 1. Frozen terminology

| Term | Meaning |
|---|---|
| **Member** | An individual AI participant (native / external / remote / service) |
| **Harness** | The AI user: identity, authority, credentials, execution context |
| **Environment** | A member's isolated runtime (Alpine/OCI when natively executing) |
| **Node** | One machine's LEGION deployment (federation comes after Gate 3) |
| **Assimilation** | The act of joining: register → credential → capabilities → presence |
| **Control Centre** | The human administration GUI |

A member's identity must never depend on: model name, provider, container id,
IP address, hostname, OS, or transport. (Principle: identity survives all of it.)

## 2. Phase-0 frozen decisions (single-node first)

1. **Language/back-end:** Rust, stdlib HTTP + SSE (no async runtime yet) —
   same zero-dependency discipline as the monkey engine and big-llm. A tokio/axum
   port is allowed later behind the same `/v1` contract.
2. **Storage:** atomic JSON files + `audit.jsonl` (house pattern). SQLite is the
   Phase-7 upgrade behind the same `Store` interface.
3. **Messaging transport:** the universal envelope is transport-independent.
   Phase 1 ships an **in-process mailspool** (POST /v1/messages, recipient
   polls). NATS adapter arrives in Phase 2 behind `Transport` trait semantics —
   the directory/identity authority NEVER depends on it.
4. **Alpine environments (Phase 3):** Phase 1 carries the Environment *data
   model* and lifecycle states; actual OCI provisioning (rootless on Linux,
   WSL2-backed on Windows) lands in Phase 3.
5. **Auth:** admin token (`LEGION_TOKEN` env or `--token`) has full authority.
   Harnesses and members get credentials at registration (plaintext in Phase 1,
   stored hashes are a Phase-7 item — loopback default, honest about it).
6. **Presence:** administrative states (suspended/revoked/failed) override
   everything; otherwise self-reported state (online/busy/idle/unavailable)
   is only trusted while authenticated heartbeats are fresh (<90 s), else
   `offline`. Presence = policy, not self-report.
7. **Permissions:** default **deny** for messaging across members; admin grants
   per-pair (wildcards allowed). Discovery is read-only and default-allow for
   authenticated principals — discovery returns identity + endpoints, never
   credentials. Task assignment additionally requires an explicit
   message/task grant to the assignee.
8. **Federation:** deferred by owner decision — "build the first two-member
   LEGION before building federation." Nodes will later exchange directory
   data under federation rules; identity stays node-local until then.

## 3. Frozen data model

```
Member       id, name, description, member_type(native|external|remote|service),
             harness_id, model, environment_id?, capabilities[], endpoints[],
             presence_self, admin_status?(suspended|revoked|failed),
             credential, created_at, last_heartbeat
Harness      id, name, host, endpoint, status(active|suspended|revoked),
             credential, last_heartbeat, created_at
Environment  id, member_id, kind(alpine-oci), state(created|provisioning|running|
             stopped|suspended|destroyed), host, notes, created_at
Task         id, title, description, capability_required, requester_id,
             assignee_id?, status(open|assigned|in_progress|review|completed|
             failed|cancelled), result, history[], created_at, updated_at
Message      universal envelope (below) + delivery status(accepted|delivered)
PermRule     id, from(member|*), to(member|*), action(message|discover|task), allow
AuditEvent   ts, kind, detail   (append-only jsonl)
```

## 4. Frozen message envelope (spec §16)

```json
{
  "message_id": "msg-...", "from": "member-id", "to": "member-id",
  "type": "task.request", "reply_to": null, "conversation_id": "msg-...",
  "timestamp": "ISO-8601", "payload": {}, "metadata": {}
}
```

Message types (frozen set, extensible by revision):
`member.hello member.status member.query member.response task.request
task.accepted task.progress task.completed task.failed knowledge.offer
knowledge.request knowledge.response approval.request approval.response`

Delivery ≠ acceptance ≠ task completion — three separate recorded events.

## 5. Public API (Phase 1 surface — spec §29 minimum)

```
POST /v1/members/register        harness-cred or admin
GET  /v1/members/{id}            authenticated
PATCH /v1/members/{id}           member(self fields) / admin(all fields)
POST /v1/members/{id}/heartbeat  member/harness/admin  {presence?}
POST /v1/members/{id}/capabilities
POST /v1/members/{id}/suspend    admin      POST /v1/members/{id}/revive  admin
GET  /v1/discovery               ?capability= &name= &available=
POST /v1/messages                envelope; default-deny unless PermRule allows
GET  /v1/messages?to=&since=     recipient or admin (marks delivered)
GET  /v1/messages/recent         admin
GET  /v1/tasks · POST /v1/tasks · POST /v1/tasks/{id}/assign|progress|complete|fail
GET  /v1/environments · POST /v1/environments · POST /v1/environments/{id}/state
GET  /v1/permissions · POST /v1/permissions · DELETE /v1/permissions/{id}
GET  /v1/harnesses · POST /v1/harnesses · POST /v1/harnesses/{id}/heartbeat
GET  /v1/stats · GET /v1/activity · GET /v1/events (SSE) · GET /health
```

Auth scheme: `Authorization: Bearer <admin-token | harness-cred | member-cred>`.
Registration returns the member credential **once**.

## 6. Assimilation contract (frozen — spec §30)

Register identity → authenticate → report availability → advertise
capabilities → receive messages → send messages → receive authorised tasks →
report progress → return results → respect revocation. A connector implements
these ten; nothing else is required to join.

## 7. Gates (owner-mandated)

- **Gate 1 — Identity:** two independent harnesses register, find each other,
  authenticate. *(this build)*
- **Gate 2 — Communication:** two isolated members exchange messages through
  directory-resolved identities (NATS adapter, Phase 2).
- **Gate 3 — Assimilation:** an external AI joins via adapter unchanged
  (Phase 4).

Gate-1 acceptance test ships as `tests/gate1_identity.py`: two harnesses,
two members, capability discovery, **deny-then-allow** messaging proof.

## 8. Made-by-monkeys branding law

LEGION is a monkey-made product. The Control Centre carries the wordmark
LEGION with the tagline **"made by monkeys"**. Graphite + emerald palette
(spec §25); the monkey keeps coral for its own apps. The maker's mark lives at
`legion/assets/legion_mark.svg`.

## Revisions

- 2026-12-27 — Phase 0 freeze for single-node Phase 1 (this document).
- 2026-12-27 rev 2 — Collective Knowledge Fabric frozen (v1, §0b); Army-of-
  Monkeys member-template law (§0a); monkey_member.py connector named the
  canonical Monkey assimilation adapter; "Collective Knowledge" added as a
  Control Centre section.
- 2026-12-28 rev 3 — **the Master Architecture Specification**: the
  contract-governed organism (§9–§17) added on top of the frozen core; the
  five constitutional principles declared; the four flagged specification
  issues resolved in §17.4; credential law updated (§13 — hash-at-rest
  landed 2026-12-27, superseding the plaintext phase-1 compromise).

# PART II — THE CONTRACT-GOVERNED ORGANISM (rev 3)

## 9. Contracts (the constitutional layer)

**Everything consequential is a contract.** Orchestration is contract
interpretation: a monkey receives an authorised responsibility with defined
boundaries, never an unrestricted instruction.

### 9.1 The record

`Contract { id, kind: project|work|membership|relationship, title,
objective, owner_id (member or "admin"), parent_id (nested loops),
participants, obligations, permissions (granted verbs, e.g. "task"),
prohibitions (forbidden substrings), conditions, evidence (timestamped
appends), completion (acceptance criteria), status: draft|active|suspended|
fulfilled|breached|cancelled, history, created_at, updated_at, seq }` —
`seq` is monotonic; same-second creation ties order deterministically.

### 9.2 Lifecycle law

draft → active (admin) → suspended | fulfilled | breached | cancelled.
**A contract is fulfilled on evidence, not assertion** — fulfil refuses
with 409 `evidence-required` while evidence is empty. Cancel/suspend
CASCADE recursively to non-terminal children (audited `contract-cascade`).
A child cannot outlive or redefine its parent: creation requires the parent
to exist and be active.

### 9.3 The delegation kernel (deterministic, binds EVERY caller including admin)

Fixed rule order, first failure wins, every refusal 403 naming its rule:
`contract-not-active` → member 404 → `not-a-participant` → `member-revoked`
→ `breached-contract-block` (lists every breached contract the member
belongs to) → `permission-absent` ("an absent permission is not a
permission") → `prohibition-hit` (case-insensitive substring over the
target task's title+description; **a prohibition cannot be overridden by
anyone**) → apply. Success: the task is created/assigned with the contract
owner as requester, the contract history records the delegation, the bus
publishes `LEGION.v1.contract.{id}.events`.

### 9.4 The proposal law (per proposal type)

A brain's reply is a PROPOSAL, never an action. Each proposal type has a
fixed wire-key set; ANY other key — especially authority-class keys
(approve, grant, revoke, rotate, force, admin, permission, secret,
delegate, suspend) — REJECTS the proposal at the gate with NO side effects.
Executive tick: {decision, title, capability_required, description, task_id,
member_id, reasoning}. Undertake: {title, completion, phases, reasoning}
with per-phase {title, capability, description}. Kernel validation
(deterministic: counts, lengths, non-emptiness) applies after the wire gate.

### 9.5 The evidence ledger

The Executive's deliberation record is a hash-chained append-only ledger
(`executive-ledger.jsonl`): each record = {seq, ts, state_hash, proposal_
hash, verdict, decision, applied, reasoning, prev_hash, hash}; the chain is
verified on load and `chain_valid` is exposed; a broken chain is REPORTED,
never rewritten. Tamper-evidence is proven (gate7). The unified evidence
ledger across ALL consequential events (contracts, tasks, delegations) is
the next ledger slice (§17 stages).

## 10. The Executive (collective cognition, v1)

The Executive is NOT another monkey — it is the component that maintains
Legion's awareness of itself. It has NO model of its own: it thinks THROUGH
the collective by deliberating with the designated brain member (first
non-revoked member carrying the `executive` capability, oldest first,
deterministic).

- `GET /v1/executive/state` (admin) — the self-state snapshot: task counts,
  unclaimed, stalled (>30m), members, approvals pending, knowledge count,
  federation counts, contract counts, generated uncertainties, brain
  designation, ledger state.
- `POST /v1/executive/tick` (admin) — PERCEIVE (snapshot) → UNDERSTAND/
  DELIBERATE (brain mail, correlated response) → gate → ORGANISE/ACT
  (apply_create | apply_assign | escalate | reject | noop) → LEARN (a
  `deliberation` knowledge item, ALWAYS recorded — even refusals).
  Governance: assign applies only on an explicit permission pass; anything
  else escalates into the human approval queue.
- `GET /v1/executive/history` (admin) — the Executive's memory of its own
  thinking (last 20 deliberations).
- `POST /v1/legion/say` — the ONE VOICE: the operator speaks to Legion as
  one being; Legion answers through the brain in first-person singular and
  returns the live work summary (active project loops + currently-working
  members). Conversation, not authority — no proposals, no side effects.
- `POST /v1/legion/undertake` (admin) — ONE objective in: the brain
  proposes the project structure, the kernel validates and creates project
  + phase contracts, selects capability-matched members, delegates through
  the shared kernel, and reports the whole structure honestly (unassigned
  phases carry reasons). **Proven: gate9 11/11 full mode** — the first-
  milestone loop.
- The continuous loop `LEGION_EXEC_TICK_SECS` is **OFF by default**
  (governance first); >0 spawns the background tick thread.

## 11. Collective memory (the fabric, frozen v1 + taxonomy)

Five frozen mechanisms stand (§0b): ingestion, normalisation, provenance,
retrieval, consolidation. **Conflicting claims are preserved, never
silently merged**; items carry provenance (source + contributor +
confidence), access (collective | private | project:<id>), verification and
challenge trails. Conversation ingestion (`session_ingest.py`) feeds member
sessions into the fabric as private items, hash-authoritative.

Long-term taxonomy (VISION §5): episodic (what happened) · semantic (what
is known) · procedural (how to do things) · project memory · contract
memory (why something was authorised) · relationship memory · performance
memory. The interface distinguishes what Legion **knows** (confidence ≥ 0.8
verified), **believes** (< 0.8), and what remains **unresolved**
(deliberations/challenges). Learning may propose; only the approval process
may change governing contracts.

## 12. The model gateway boundary (Big-LLM)

**Legion owns its identity. It does not own its models.** Big-LLM is an
EXTERNAL model service (one token · three wire shapes · 553+ model
catalogue with modes) — integrated, never absorbed; its provider code
stays out of Legion's core.

- **A model is not a member. A model is a resource a member may use.**
- **Brain profiles** (the resolution of the flagged `Member.model` gap): a
  member's profile = {primary model, alternatives, mode: one shot|agent|
  vision, interface, fallback policy}. Profiles are member-owned state;
  changing the model never changes the member's identity; assignment
  changes are subject to the profile and applicable project permissions.
- **The request lifecycle**: objective → member selection → contracts
  loaded → required capabilities → brain profile check → provider
  availability → **kernel authorises** → gateway routes → response →
  validated → model+request+outcome recorded. **The gateway routes model
  requests; it never grants execution authority.**
- **Trust profiles** (owner policy): local models preferred where capable;
  open models evaluated; Claude optional, never preferred (it refuses
  model-development education — a capability Legion values). Model
  Development Education joins the catalogue as a testable capability.
- **Two hard boundaries**: authenticated service-to-service only (browser
  cookies isolated from monkeys; no open loopback), and self-healing
  restricted to predefined safe operations — anything touching software,
  credentials, permissions or system state passes an explicit authority
  policy.

## 13. Credentials & the security gate

Frozen phase-1 compromise (plaintext credentials) is **SUPERSEDED**: since
7.2 (2026-12-27) credentials are stored as salted stdlib SHA-256 hashes
(per-node salt persisted in `salt.txt`; transparent migration on load;
credentials returned exactly once; rotation + revocation unchanged). The
remaining security-gate steps, in order: (1) key-stretching KDF (argon2/
pbkdf2) when crates.io is reachable — the stdlib hash is an honest
intermediate, documented as such; (2) secret zeroisation on the issuance
path; (3) token-file support is LANDED (`LEGION_TOKEN_FILE`); (4) per-node
salt rotation runbook. Nothing plaintext is written after migration.

## 14. The operating environment (the interface)

The Control Centre presents **one intelligence, not a dashboard of bots**:
five screens — Collective (Legion's conversation + knowledge
knows/believes/unresolved) · Work (projects, nested loops, tasks) ·
Members (roster + governance & bodies drawer) · Contracts (the governance
workspace; "why was this permitted?" traces action → contract → evidence)
· Evidence (approvals, the executive ledger line, the audit trail) — with
a persistent vitals rail (active members, running projects, approvals
required, system health) and ONE universal command console (POST
/v1/legion/say) on every screen. **The design test: hide all the monkeys —
the application must still feel like one capable being.** Honest
degradation everywhere: 401 → token note, 403 → admin note, 404 → "wakes
when the node carries it".

## 15. Environments & the bridge pattern (the motor system)

Every member may own an Alpine Linux environment (ssh-docker,
resource-capped, snapshotted/restored). Members act on the world through
**bridges** — the standard member-daemon pattern (assimilate → heartbeat →
mailbox poll → act → complete/answer): `bridge_bigllm.py` gives a member an
external brain; `bridge_godot.py` gives a member hands in Godot (receives a
delegated build task, generates the full project, verifies with the real
engine headless — import + run truth lines + zero script errors — and
completes the task with evidence). Bridges are the motor-system contract:
the collective delegates; the member's environment acts; the evidence
returns as the task result.

## 16. Federation

v1 LANDED and proven cross-machine (rog ↔ lappy): signed directory
manifests (names/capabilities/presence ONLY), pull + merge into discovery
marked federated, `LEGION_FED_SECRET` env-only off-switch. Boundary law:
**names/caps/presence cross the wire; credentials and messages never do.**
Negotiated collaboration, authorised work requests and knowledge exchange
across collectives are federation v2 (VISION §10.8) — same signature
discipline, explicit per-exchange contracts.

## 17. Evolution & the decision-test protocol

### 17.1 Stages (VISION §10)

identity → collective → project intelligence → memory → operating
environment → self-development → federation → the mature organism.

### 17.2 The first milestone — PROVEN (gate9, 2026-12-28)

One objective in → governed project → capability-matched selection →
bounded delegation → failure handling (named rules) → unauthorised-action
detection (wire gate + kernel rules) → verification stand-in → evidence →
history retained. Remaining points (disagreement resolution, full
deliverable verification) are named later slices — the gate reports them
honestly rather than faking them.

### 17.3 Decision-test protocol

Every implementation decision states: (a) which constitutional principle
it serves (§ the five), (b) which contract/law constrains it, (c) what
evidence proves it. A decision that cannot name its law does not ship. A
change to the five principles or §9 requires an owner decision recorded in
the ROADMAP ledger.

### 17.4 The four flagged issues — resolutions

| Issue | Resolution |
|---|---|
| Contract kernel boundary | RESOLVED — §9 defines the record, lifecycle, kernel rules, proposal law, ledger; implemented + proven (gate8 36/36, gate9 11/11) |
| Brain profiles | RESOLVED IN SPEC — §12 defines the profile shape and law; implementation is the next slice (Member.model is deprecated as insufficient) |
| Credential storage | RESOLVED — §13 supersedes the plaintext compromise (salted hash at rest landed); KDF upgrade named as the remaining security-gate step |
| Revision history | RESOLVED — this revision block + the rev 3 header |

## 18. Monkey Identity & Fingerprinting (MIF) — identity portability law

*A clone inherits from its parent. It does not become its parent.*

One fingerprint format, two identity outcomes:

- **REPLICATE** — restore the SAME monkey on a new device/harness: same
  permanent id, identity continuity (its private fabric, groups and rules
  stay attached), **new credentials issued — never copied**. A revoked
  monkey cannot be replicated: revocation is the immune system's final
  word.
- **CLONE** — a NEW monkey: new permanent id, new cryptographic identity,
  new credential, own history, **zero permission grants at birth**
  (default-deny is the birthright), parent lineage recorded. A descendant,
  never another instance.

### 18.1 The blueprint

`legion-monkey-fingerprint` v1: identity (monkey_id, name, public_key —
keypairs arrive with MFS v2) · personality · capabilities · appearance ·
inheritance (parent_id, source_fingerprint) · integrity (algorithm,
signed_by node-id, signature). Field law: **immutable** (monkey_id,
lineage), **inheritable** (personality, appearance, specialisation,
capabilities — revalidated against contracts), **independently generated**
(id, credentials, keys, permissions, history). Integrity signature v1 =
sha256 + node salt (same-node verification is cryptographic under this
scheme); **cross-node fingerprints are refused honestly** until per-member
keypairs (MFS v2). Credentials NEVER enter a fingerprint — the QR, the
file, the QR-GIF are transport formats, not authority mechanisms.

### 18.2 Inheritance law

| Component | Default |
|---|---|
| Name, monkey id, keys, credentials, permissions | never inherited — new |
| Avatar, personality, specialisation | inheritable (selected) |
| Capabilities | selective, **revalidated** |
| Knowledge | selective, **provenance preserved** (collective/project only) |
| Private memories, conversations | **never** — the parent's mind is the parent's |
| Projects, model assignment | new / optional |
| Parent lineage | recorded, append-only |

Knowledge provenance survives inheritance: inherited items keep their
original contributor and source, marked `inherited`. The clone operation
itself is governed by an **inheritance contract** (`monkey.inheritance` —
a Legion contract, kind relationship) naming parent, child, the inherited
components, exclusions, approvals and who authorised it. **The inheritance
contract authorises creation; it does not grant the child its parent's
authority.**

### 18.3 Lineage & the state machine

The genealogy is **append-only**: {parent_id, child_id, relationship_type,
inheritance_contract_id, source_fingerprint_hash, created_at, created_by,
manifest_hash}. A parent cannot rewrite its descendants' histories; a
descendant may itself become a parent (lineage graph). Clone operations run
an observable state machine — REQUESTED → INSPECTING → PLANNING →
AWAITING_APPROVAL → APPROVED → CONSTRUCTING → VALIDATING → REGISTERING →
ACTIVE, with FAILED/CANCELLED terminals. **A failed or cancelled clone
never leaves an active or partially authorised member; if an id was
issued, it is recorded as abandoned, never silently reused.**

### 18.4 Security rules (non-negotiable)

A monkey cannot clone itself into privilege · a parent cannot transfer
permissions to a child · a clone cannot impersonate its parent · private
memories require explicit authorisation · credentials and keys are never
inherited · model selection cannot grant authority · cloning grants no
collective access by itself · every consequential operation produces
auditable evidence · the human administrator remains authoritative.

### 18.5 Controlled evolution

When a parent changes, descendants do not silently update. LEGION records
the change, identifies affected descendants, OFFERS an inheritance update,
and each descendant evaluates it against its own contracts; accepted
changes are recorded as new versions. A descendant may reject an update or
evolve differently. **Controlled inheritance, never automatic
synchronisation.**

### 18.6 MIF gates

1 fingerprint format → 2 cloning engine → 3 selective inheritance with
provenance → 4 LEGION integration through the existing assimilation
contract (independent permissions proven) → 5 QR / QR-GIF distribution
(mobile HTML bootstrapper; packet reassembly + signature verify + pinned
harness download; a QR never carries credentials, keys or blindly-run
code) → 6 lineage browsing, controlled updates, descendant management.
Acceptance = the twelve tests: distinct id · distinct key identity ·
parent unchanged · selective inheritance correct · excluded memories and
credentials absent · provenance survives · no parent permissions ·
independent auth + communication · QR restore recognises the original ·
QR clone creates new identity · lineage verifiable after both evolve ·
failed cloning creates no unauthorised active member.

*v1 surface ships as `/v1/members/{id}/fingerprint` (export),
`/v1/members/import` (replicate | clone) and `/v1/members/{id}/lineage`;
the `/v1/monkeys/*` namespace is the evolution target behind the same
authority.*

## 19. LEGION Document Intelligence (standalone organ)

A standalone service (:8620) any Monkey or human can call — it works
without Legion and records auditable evidence; Legion federation
(knowledge sync) is optional and never load-bearing. Four stages:

1. **Acquisition (OpenCV)** — paper detection (edges + contours),
   corner polygon, perspective rectification, rotation fix, shadow
   removal, adaptive threshold, denoise + sharpen. THREE versions are
   always preserved: original colour / OCR-enhanced / binary — the binary
   is never forced on the readers (thresholding destroys stamps,
   signatures, colour marks). A QUALITY GATE precedes OCR: four corners,
   blur, glare, ink brightness, resolution — a failing page returns
   "re-shoot needed", never silent garbage.
2. **Reading (OCRia-nano + LiteParse)** — 32M params, CPU: markdown,
   JSON, text, bounding boxes, table structure.
3. **Verification** — independent check of each extracted region against
   the rectified ORIGINAL crop (never the binary): vision verifier
   qwen35-vision via the Lappy gateway (proven: image in, correctness
   score out, 4.7 s); MiniCPM-OCR-Jev as the on-demand second organ
   (`DOCINTEL_JEV_URL`, score-service shape). **The active verifier is
   named in every result and in /healthz — a decision without its
   verifier is "unverified", never faked.**
4. **Decision (LEGION)** — one auditable record: source bytes (preserved)
   + sha256, the three images, quality report, extraction, per-region
   verifications, model versions, decision + reason, traceability (every
   fact → document/chunk/page/bbox). Append-only archive; DELETE refuses.

Boundary law: the vision lane states what it sees or says nothing;
the analyst lane (LFM3) proposes summaries, the record is the evidence;
no stage inherits authority from another.
