# LEGION — the foundational vision

*Canonised from the owner's mandate. This document is the direction; the
ROADMAP tracks how far along it we are.*

**LEGION is a distributed artificial collective that operates as one coherent
intelligence through a network of independently identifiable, specialised
cognitive members.**

It perceives its environment, maintains collective knowledge, forms teams
dynamically, delegates and coordinates work, deliberates across different
models, learns from experience and acts toward shared objectives.

Its members retain their own identities, capabilities, environments and
private knowledge while contributing to an authorised collective intelligence.

Legion presents one coherent identity to its human operator, while internally
coordinating an evolving population of minds, tools and execution
environments.

**Many minds. One being.**

## 1. The fundamental change

Traditional orchestration is a manager distributing tickets:

```
Human → Project Manager Agent → Task Queue → Independent Agents → Results
```

Legion is not that. Legion is one artificial being, composed of many
specialised intelligences. It has one identity, one overall purpose, one
relationship with its human operator, and one coherent understanding of the
work. Its monkeys are not competing assistants — they are the specialised
organs through which Legion **perceives, reasons, builds, tests and acts**.

```
                    HUMAN
                      |
                   LEGION
            One identity / One will
                      |
            COLLECTIVE INTELLIGENCE
                      |
        +-------------+-------------+
        |             |             |
     MONKEY        MONKEY        MONKEY
     Claude         Qwen          GLM
        |             |             |
     Research      Coding       Analysis
        |             |             |
        +-------------+-------------+
                      |
             SHARED KNOWLEDGE
                      |
            COLLECTIVE EXPERIENCE
                      |
                   LEGION
```

**Legion does not merely send work to monkeys. It uses its members as
extensions of its own capabilities.**

The Borg is the right conceptual reference: distributed capability,
collective awareness, coordinated action. Legion must be more flexible than
the Borg: members retain their identities, can be assimilated or released,
and contribute without losing their own capabilities.

The future is not a bigger agent framework. It is a **collective
intelligence architecture** in which orchestration becomes the intelligence
of the collective itself. Legion evolves from a project manager into an
artificial organism.

## 2. The anatomy of a being

| System | Responsibility | Today |
|---|---|---|
| **1. Executive intelligence** | Legion's central identity, goals, priorities, reasoning and decisions — maintains the overall picture and decides what needs to happen | the Legion Executive (being built) |
| **2. Collective nervous system** | communication, events, messages, task state, interruptions, coordination — mailspool authoritative, NATS transports | mailspool + NATS bus ✅ |
| **3. Collective memory** | the Knowledge Fabric: provenance, confidence, access controls, conflicting claims preserved | ✅ + session ingestion |
| **4. Motor system** | monkeys execute through tools, MCP, environments, terminals, browsers, APIs | Alpine envs + Monkey engine ✅ |
| **5. Sensory system** | observes requests, project changes, member availability, failures, external events — notices without waiting to be told | heartbeats + bus events; the Executive loop generalises this |
| **6. Membership and assimilation** | monkeys join, announce capabilities, establish permissions, become available; identities retained; members can leave | ✅ + credential rotation |
| **7. Immune system** | trust, authentication, permissions, isolation, approval gates, anomaly detection | default-deny, grants both ways, approvals, audit ✅ |
| **8. Federation** | multiple Legions discover one another, negotiate cooperation, exchange authorised knowledge without surrendering identities | federation v1 ✅ (signed manifests); negotiation = v2 |

## 3. The most important evolution: collective cognition

Asked to "build me a new application", Legion should not merely pick a
coding monkey and wait. It should:

1. Understand the request and the intended outcome.
2. Recall relevant collective knowledge and previous work.
3. Identify what it does not know.
4. Discover which members have the necessary capabilities.
5. Form an internal working group.
6. Give members different perspectives and responsibilities.
7. Have members exchange findings and challenge each other's work.
8. Reallocate work as new information emerges.
9. Test the combined result.
10. Learn from the outcome and report back as Legion.

The group can change while the task runs. A research monkey discovers
something that changes the design → Legion interrupts the coding monkey,
revises the plan, brings in another specialist, and continues. This is not a
static workflow. It is **adaptive collective problem-solving**.

## 4. One coherent understanding

Non-negotiable principle: **models are not separate information silos. They
are different cognitive capabilities within one collective.** Claude might be
strong at architecture; Qwen at local coding; GLM another reasoning
perspective; GPT research and synthesis; a specialised local model fast
decisions. Legion decides how to use them.

It must not matter which provider produced a discovery. Once authorised and
properly recorded, it becomes accessible to the collective according to its
permissions. The member retains its private memory; Legion maintains the
authorised shared knowledge.

## 5. The continuous operating cycle

**PERCEIVE** (observe requests, events, members, environment) →
**UNDERSTAND** (interpret intent, context, goals, constraints) →
**DELIBERATE** (reason, consult members, evaluate alternatives) →
**ORGANISE** (plans, teams, allocation) →
**ACT** (execute, coordinate, adapt) →
**VERIFY** (test outcomes, validate evidence, detect failure) →
**LEARN** (update collective knowledge) → repeat while there is work.

## 6. The Legion Executive

The biggest architectural milestone. Not another monkey — the component that
maintains Legion's continuous awareness of itself and its work:

- what Legion is trying to accomplish
- what work is underway
- which members are available
- which members are collaborating
- what the collective knows
- what remains uncertain
- what is blocked
- what needs human authority
- what should happen next

A conventional project manager tracks tasks. Legion must understand the
state of the collective.

## 7. The evolutionary roadmap

| Stage | Outcome | Status |
|---|---|---|
| **1 — The coordinated collective**: one Legion identity; unified directory, communications, task ownership, shared knowledge, permissions | one being with many independent minds | ✅ proven (gates 1–6) |
| **2 — Adaptive orchestration**: dynamic team formation, task decomposition, reassignment, parallel work, peer review, failure recovery | Legion can organise itself around a goal | ◐ delegation + candidates + events live; the Executive loop lands now |
| **3 — Collective cognition**: cross-model deliberation, disagreement resolution, shared context, uncertainty tracking, continuous learning | the collective reasons together | ◐ deliberation records land with the Executive; disagreement resolution next |
| **4 — Autonomous operation**: persistent awareness, proactive monitoring, long-running projects, resource management, self-maintenance within defined authority | Legion maintains its responsibilities without constant prompting | planned |
| **5 — Distributed Legion**: multiple nodes/locations; members join from anywhere; Legions federate | one logical being across the network | ◐ federation v1 live (rog↔lappy); negotiation v2 next |

## 8. The principle that must never be lost

A collective is not unrestricted autonomy. Legion must be powerful, but its
authority must be explicit:

- a member cannot automatically access another member's private memory
- a member cannot assume authority just because it has joined
- shared knowledge requires provenance
- conflicting findings must remain visible
- dangerous actions require approval
- **humans retain ultimate authority over the collective**

This is what makes Legion trustworthy rather than merely powerful.

## 9. The contractual organism (owner canon, second mandate)

*"Legion is the collective mind. Contracts are its laws. Monkeys are its
specialised minds and hands. The kernel is the authority that governs what
the collective can actually do."*

The governing principle comes from the owner's EIC discipline
(**Everything Is a Contract**): **models propose; a deterministic kernel
decides what is authorised; outcomes are recorded in a tamper-evident
ledger.** Even the system itself is subject to its own rules.

Legion is not an application that happens to use contracts. **Legion is
constituted by its contracts**: its identity, purpose, members,
relationships, responsibilities, capabilities, memory access, delegation and
actions are all explicitly defined.

### The five cooperating systems

| System | Responsibility |
|---|---|
| **Legion** | collective identity, purpose and intelligence |
| **Contract intelligence** | understands intentions, relationships and obligations |
| **Contract kernel** | deterministic authority and permission decisions |
| **Collective runtime** | membership, communication, delegation and nested loops |
| **Evidence and learning** | records outcomes and improves future proposals |

The EIC engine is the **reference implementation of the contractual kernel**
— integrated, not casually duplicated or rewritten.

### Orchestration becomes contract interpretation

"Build a website" is an **intention**, not an executable instruction. Legion
interprets it into a project contract — objective, owner, participants,
obligations, permissions, prohibitions, conditions, evidence, completion —
and delegates through it. A monkey does not receive an unrestricted
instruction; it receives an **authorised responsibility with defined
boundaries**.

### Nested contractual loops are the orchestration engine

PROJECT → RESEARCH → DESIGN → IMPLEMENTATION → COMPLETION: every child loop
has its own objective, contracts, state and completion criteria, while the
parent retains ownership of the overall objective. A child cannot silently
redefine what Legion is trying to achieve.

### The separation that must never close

**The model proposes. The kernel decides. The execution environment acts.
The ledger records.** Collective intelligence (Legion and its monkeys)
interpret, reason, propose, critique, plan and learn; the contract kernel
deterministically evaluates authority, permissions, conditions, prohibitions
and validity; the evidence ledger records what was proposed, authorised,
executed and verified. Learning can improve Legion's decisions but **cannot
silently change its governing contracts** — a constitutional change passes
the approval process.

**Many minds. One collective. Everything is a contract.**
