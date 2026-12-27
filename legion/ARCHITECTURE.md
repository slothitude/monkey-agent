# LEGION — Architecture Specification (Phase 0 freeze)

**Universal AI Collective · made by monkeys** 🐒🐒🐒

> Humanity has divided artificial intelligence into separate products,
> providers, models and databases. These divisions are commercial and
> historical boundaries, not fundamental boundaries of intelligence.
> LEGION brings independent artificial intelligences into one collective
> ecosystem. Each intelligence retains its identity and individuality;
> information, knowledge, capabilities and collaboration become part of a
> common, authorised collective infrastructure.
>
> **Many minds. One collective.**

Status: FROZEN for Phase 1 (2026-12-27, rev 2). Changes require an explicit revision note below.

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
