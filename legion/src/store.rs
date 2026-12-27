//! LEGION data model — frozen per ARCHITECTURE.md §3.
//! Atomic JSON files + audit.jsonl (house pattern). SQLite later, same shape.

use anyhow::Result;
use serde::{Deserialize, Serialize};
use serde_json::json;
use std::collections::HashMap;
use std::fs;
use std::path::{Path, PathBuf};
use std::sync::atomic::{AtomicU64, Ordering};
use std::time::{SystemTime, UNIX_EPOCH};

pub fn now_ts() -> f64 {
    SystemTime::now().duration_since(UNIX_EPOCH).map(|d| d.as_secs_f64()).unwrap_or(0.0)
}
pub fn now_iso() -> String {
    chrono::Utc::now().to_rfc3339_opts(chrono::SecondsFormat::Secs, true)
}

/// sh single-quote wrapper — safe for `ssh host "docker exec ... sh -c <cmd>"`.
pub fn sq(s: &str) -> String {
    format!("'{}'", s.replace('\'', "'\\''"))
}

/// Run a command on the docker host over ssh (BatchMode, key auth).
/// Returns (exit_code, combined stdout+stderr); ssh spawn failure is a value,
/// never a panic — environments report failed honestly.
pub fn ssh_run(host: &str, remote: &str) -> (i32, String) {
    match std::process::Command::new("ssh")
        .args(["-o", "BatchMode=yes", "-o", "ConnectTimeout=10", host, remote])
        .output()
    {
        Ok(o) => (o.status.code().unwrap_or(-1),
            format!("{}{}", String::from_utf8_lossy(&o.stdout), String::from_utf8_lossy(&o.stderr))),
        Err(e) => (-1, format!("ssh spawn failed: {e}")),
    }
}
fn iso_of(ts: f64) -> String {
    if ts <= 0.0 { return String::new(); }
    chrono::DateTime::from_timestamp(ts as i64, 0)
        .map(|d| d.to_rfc3339_opts(chrono::SecondsFormat::Secs, true))
        .unwrap_or_default()
}

static ID_COUNTER: AtomicU64 = AtomicU64::new(0);

/// Pseudo-UUID: nanos+counter+pid through xorshift, formatted UUID-ish.
/// (Real uuid crate when the build regains network access.)
pub fn new_id(prefix: &str) -> String {
    let nanos = SystemTime::now().duration_since(UNIX_EPOCH).map(|d| d.as_nanos() as u64).unwrap_or(0);
    let mut x = nanos ^ (ID_COUNTER.fetch_add(1, Ordering::Relaxed) << 24) ^ ((std::process::id() as u64) << 8);
    x ^= x << 13; x ^= x >> 7; x ^= x << 17;
    format!("{}-{:08x}-{:08x}-{:04x}", prefix, x, nanos as u32, (x >> 32) as u16)
}

// ------------------------------------------------------------- sha256 (7.2)

/// SHA-256 (FIPS 180-4), hand-rolled — crates.io is down, stdlib only.
/// Used to hash member/harness credentials at rest: stored value is
/// sha256(salt + plaintext); the plaintext is returned once over HTTP.
pub fn sha256_hex(input: &[u8]) -> String {
    const K: [u32; 64] = [
        0x428a2f98, 0x71374491, 0xb5c0fbcf, 0xe9b5dba5, 0x3956c25b, 0x59f111f1, 0x923f82a4, 0xab1c5ed5,
        0xd807aa98, 0x12835b01, 0x243185be, 0x550c7dc3, 0x72be5d74, 0x80deb1fe, 0x9bdc06a7, 0xc19bf174,
        0xe49b69c1, 0xefbe4786, 0x0fc19dc6, 0x240ca1cc, 0x2de92c6f, 0x4a7484aa, 0x5cb0a9dc, 0x76f988da,
        0x983e5152, 0xa831c66d, 0xb00327c8, 0xbf597fc7, 0xc6e00bf3, 0xd5a79147, 0x06ca6351, 0x14292967,
        0x27b70a85, 0x2e1b2138, 0x4d2c6dfc, 0x53380d13, 0x650a7354, 0x766a0abb, 0x81c2c92e, 0x92722c85,
        0xa2bfe8a1, 0xa81a664b, 0xc24b8b70, 0xc76c51a3, 0xd192e819, 0xd6990624, 0xf40e3585, 0x106aa070,
        0x19a4c116, 0x1e376c08, 0x2748774c, 0x34b0bcb5, 0x391c0cb3, 0x4ed8aa4a, 0x5b9cca4f, 0x682e6ff3,
        0x748f82ee, 0x78a5636f, 0x84c87814, 0x8cc70208, 0x90befffa, 0xa4506ceb, 0xbef9a3f7, 0xc67178f2,
    ];
    let mut h: [u32; 8] = [
        0x6a09e667, 0xbb67ae85, 0x3c6ef372, 0xa54ff53a,
        0x510e527f, 0x9b05688c, 0x1f83d9ab, 0x5be0cd19,
    ];
    // pad: 0x80, zeros to 56 mod 64, 64-bit big-endian bit length
    let bit_len = (input.len() as u64).wrapping_mul(8);
    let mut msg = input.to_vec();
    msg.push(0x80);
    while msg.len() % 64 != 56 { msg.push(0); }
    msg.extend_from_slice(&bit_len.to_be_bytes());
    for block in msg.chunks(64) {
        let mut w = [0u32; 64];
        for (i, chunk) in block.chunks(4).enumerate() {
            w[i] = u32::from_be_bytes([chunk[0], chunk[1], chunk[2], chunk[3]]);
        }
        for i in 16..64 {
            let s0 = w[i - 15].rotate_right(7) ^ w[i - 15].rotate_right(18) ^ (w[i - 15] >> 3);
            let s1 = w[i - 2].rotate_right(17) ^ w[i - 2].rotate_right(19) ^ (w[i - 2] >> 10);
            w[i] = w[i - 16].wrapping_add(s0).wrapping_add(w[i - 7]).wrapping_add(s1);
        }
        let (mut a, mut b, mut c, mut d, mut e, mut f, mut g, mut hh) =
            (h[0], h[1], h[2], h[3], h[4], h[5], h[6], h[7]);
        for i in 0..64 {
            let s1 = e.rotate_right(6) ^ e.rotate_right(11) ^ e.rotate_right(25);
            let ch = (e & f) ^ ((!e) & g);
            let t1 = hh.wrapping_add(s1).wrapping_add(ch).wrapping_add(K[i]).wrapping_add(w[i]);
            let s0 = a.rotate_right(2) ^ a.rotate_right(13) ^ a.rotate_right(22);
            let maj = (a & b) ^ (a & c) ^ (b & c);
            let t2 = s0.wrapping_add(maj);
            hh = g; g = f; f = e; e = d.wrapping_add(t1);
            d = c; c = b; b = a; a = t1.wrapping_add(t2);
        }
        h[0] = h[0].wrapping_add(a); h[1] = h[1].wrapping_add(b);
        h[2] = h[2].wrapping_add(c); h[3] = h[3].wrapping_add(d);
        h[4] = h[4].wrapping_add(e); h[5] = h[5].wrapping_add(f);
        h[6] = h[6].wrapping_add(g); h[7] = h[7].wrapping_add(hh);
    }
    let mut out = String::with_capacity(64);
    for word in h { out.push_str(&format!("{word:08x}")); }
    out
}

/// True when a value already looks like a stored sha256 hash (64 lowercase hex) —
/// guards the plaintext → hash migration against double-hashing.
pub fn is_stored_cred_hash(s: &str) -> bool {
    s.len() == 64 && s.bytes().all(|b| b.is_ascii_digit() || (b'a'..=b'f').contains(&b))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn sha256_known_vectors() {
        assert_eq!(
            sha256_hex(b""),
            "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855"
        );
        // FIPS 180-4 test vector. NOTE: the abc digest's true tail is
        // ...ff61f20015ad (verified against FIPS + .NET SHA256) — the
        // ...c61a91f6084f tail quoted elsewhere is a corrupted variant.
        assert_eq!(
            sha256_hex(b"abc"),
            "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad"
        );
    }

    /// 7.3: the manifest signature scheme must survive the full wire
    /// round-trip — serialize {node,members} once → sign → serve that same
    /// body with the sig appended → pull side parses the response and
    /// re-canonicalizes {node,members} → digest must match. serde_json's
    /// default object map is order-deterministic, so re-serialization of the
    /// parsed values is byte-identical to what was signed.
    #[test]
    fn federation_manifest_signature_roundtrip() {
        let node = serde_json::json!({
            "name": "rog", "impl": "legion-core", "ts": "2026-01-01T00:00:00Z"
        });
        let members = vec![
            serde_json::json!({ "id": "m-1", "name": "monkey", "capabilities": ["coding"],
                                "presence": "available", "member_type": "native" }),
            serde_json::json!({ "id": "m-2", "name": "big-llm", "capabilities": [],
                                "presence": "administrative", "member_type": "remote" }),
        ];
        let secret = "hunter2";
        let canonical =
            serde_json::to_string(&serde_json::json!({ "node": node, "members": members })).unwrap();
        let sig = sha256_hex(format!("{secret}{canonical}").as_bytes());
        // serve: canonical body + sig appended (as federation_manifest does)
        let mut served: serde_json::Value = serde_json::from_str(&canonical).unwrap();
        served["sig"] = serde_json::json!(sig);
        let wire = serde_json::to_string(&served).unwrap();
        // pull: parse the response and verify exactly as the pull route does
        let got: serde_json::Value = serde_json::from_str(&wire).unwrap();
        let canonical2 = serde_json::to_string(&serde_json::json!({
            "node": got["node"].clone(), "members": got["members"].clone()
        })).unwrap();
        assert_eq!(canonical2, canonical);
        assert_eq!(sha256_hex(format!("{secret}{canonical2}").as_bytes()), got["sig"]);
        // and a wrong secret must not verify
        assert_ne!(sha256_hex(format!("nope{canonical2}").as_bytes()), got["sig"]);
        // federated.json storage round-trip
        let fed = FederatedNode {
            url: "http://localhost:8601".into(), name: "rog".into(),
            fetched_at: "2026-01-01T00:00:00Z".into(),
            members: vec![FederatedMember {
                id: "m-1".into(), name: "monkey".into(),
                capabilities: vec!["coding".into()], presence: "available".into(),
            }],
        };
        let txt = serde_json::to_string_pretty(&vec![&fed]).unwrap();
        let back: Vec<FederatedNode> = serde_json::from_str(&txt).unwrap();
        assert_eq!(back.len(), 1);
        assert_eq!(back[0].members[0].name, "monkey");
        assert_eq!(back[0].members[0].presence, "available");
    }
}

// ------------------------------------------------------------- entities

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct Harness {
    pub id: String,
    pub name: String,
    #[serde(default)] pub host: String,
    #[serde(default)] pub endpoint: String,
    #[serde(default = "default_active")] pub status: String, // active|suspended|revoked
    #[serde(default)] pub credential: String,
    #[serde(default)] pub last_heartbeat: f64,
    #[serde(default = "now_iso")] pub created_at: String,
}
fn default_active() -> String { "active".into() }
impl Harness {
    pub fn online(&self) -> bool { self.status == "active" && now_ts() - self.last_heartbeat < 90.0 }
}

pub const MEMBER_TYPES: [&str; 4] = ["native", "external", "remote", "service"];
pub const PRESENCE_SELF: [&str; 6] = ["registered", "provisioning", "online", "busy", "idle", "unavailable"];
pub const ADMIN_STATES: [&str; 3] = ["suspended", "revoked", "failed"];

// ---- Brain profiles (Master Spec §12) ---------------------------------------
//
// A model is not a member; a model is a resource a member may use. The
// profile is member-owned CONFIGURATION: which model(s) the member may use,
// in which mode, through which interface, and what to do when the primary is
// unavailable. It rides on the member — it never defines the member: changing
// the model never changes the member's identity. Big-LLM stays an EXTERNAL
// gateway (integrated, never absorbed); the profile points at models, it
// does not embed the gateway.

/// mode ∈ one_shot|agent|vision
pub const BRAIN_MODES: [&str; 3] = ["one_shot", "agent", "vision"];
/// fallback policy ∈ stop|next|loop
pub const BRAIN_FALLBACKS: [&str; 3] = ["stop", "next", "loop"];

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct BrainProfile {
    /// primary model — "" = none set (the member runs on designation only)
    #[serde(default)]
    pub primary: String,
    /// alternative models, tried per the fallback policy
    #[serde(default)]
    pub alternatives: Vec<String>,
    /// one_shot | agent | vision (default one_shot)
    #[serde(default = "default_brain_mode")]
    pub mode: String,
    /// interface binding — "" = auto
    #[serde(default)]
    pub interface: String,
    /// stop | next | loop (default stop)
    #[serde(default = "default_brain_fallback")]
    pub fallback: String,
}
fn default_brain_mode() -> String { "one_shot".into() }
fn default_brain_fallback() -> String { "stop".into() }

impl Default for BrainProfile {
    fn default() -> Self {
        BrainProfile {
            primary: String::new(),
            alternatives: Vec::new(),
            mode: default_brain_mode(),
            interface: String::new(),
            fallback: default_brain_fallback(),
        }
    }
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct Member {
    pub id: String,
    pub name: String,
    #[serde(default)] pub description: String,
    #[serde(default = "default_type")] pub member_type: String, // native|external|remote|service
    pub harness_id: String,
    #[serde(default)] pub model: String,
    #[serde(default)] pub environment_id: String,
    #[serde(default)] pub capabilities: Vec<String>,
    #[serde(default)] pub endpoints: Vec<String>,
    #[serde(default = "default_registered")] pub presence_self: String,
    #[serde(default)] pub admin_status: String, // "" | suspended | revoked | failed
    #[serde(default)] pub credential: String,
    #[serde(default)] pub auth_identity: String,
    #[serde(default = "now_iso")] pub created_at: String,
    #[serde(default)] pub last_heartbeat: f64,
    // MFS v1 (monkey fingerprinting): lineage + portable identity.
    // parent_id "" = original; fingerprint_sig "" = no fingerprint minted;
    // personality is a free-form trait map — BTreeMap so the canonical
    // serialization of a fingerprint is deterministic across nodes.
    #[serde(default)] pub parent_id: String,
    #[serde(default)] pub fingerprint_sig: String,
    #[serde(default)] pub personality: std::collections::BTreeMap<String, String>,
    // Brain profile (Master Spec §12): a model is not a member; a model is a
    // resource a member may use. Serde defaults keep every pre-profile
    // members.json loadable byte-for-byte unchanged — an absent profile
    // loads as {primary "", alternatives [], mode one_shot, interface "",
    // fallback stop}.
    #[serde(default)] pub brain_profile: BrainProfile,
}
fn default_type() -> String { "native".into() }
fn default_registered() -> String { "registered".into() }

impl Member {
    /// Presence = policy, not self-report (ARCHITECTURE §2.6).
    pub fn effective_presence(&self) -> String {
        if ADMIN_STATES.contains(&self.admin_status.as_str()) {
            return self.admin_status.clone();
        }
        if PRESENCE_SELF.contains(&self.presence_self.as_str())
            && self.presence_self != "registered"
            && self.presence_self != "provisioning"
            && now_ts() - self.last_heartbeat > 90.0
        {
            return "offline".into();
        }
        self.presence_self.clone()
    }
    pub fn available(&self) -> bool {
        matches!(self.effective_presence().as_str(), "online" | "idle")
    }
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct Environment {
    pub id: String,
    pub member_id: String,
    #[serde(default = "default_kind")] pub kind: String, // alpine-oci
    #[serde(default = "default_created")] pub state: String, // created|provisioning|running|stopped|suspended|destroyed
    #[serde(default)] pub host: String,
    #[serde(default)] pub notes: String,
    #[serde(default = "now_iso")] pub created_at: String,
}
fn default_kind() -> String { "alpine-oci".into() }
fn default_created() -> String { "created".into() }

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct TaskEvent { pub ts: String, pub event: String, pub detail: String }

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct Task {
    pub id: String,
    pub title: String,
    #[serde(default)] pub description: String,
    #[serde(default)] pub capability_required: String,
    pub requester_id: String,
    #[serde(default)] pub assignee_id: String,
    #[serde(default = "default_open")] pub status: String,
    #[serde(default)] pub result: String,
    #[serde(default)] pub history: Vec<TaskEvent>,
    #[serde(default = "now_iso")] pub created_at: String,
    #[serde(default)] pub updated_at: String,
}
fn default_open() -> String { "open".into() }

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct Group {
    pub id: String,
    pub name: String,
    #[serde(default)] pub member_ids: Vec<String>,
    #[serde(default)] pub created_by: String,
    #[serde(default = "now_iso")] pub created_at: String,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct Message {
    pub message_id: String,
    pub from: String,
    pub to: String,
    #[serde(rename = "type", default = "default_hello")]
    pub mtype: String,
    #[serde(default)] pub reply_to: String,
    pub conversation_id: String,
    pub timestamp: String,
    #[serde(default)] pub payload: Value,
    #[serde(default)] pub metadata: Value,
    #[serde(default = "default_accepted")] pub status: String, // accepted|delivered
    #[serde(default)] pub seq: u64,
}
fn default_hello() -> String { "member.hello".into() }
fn default_accepted() -> String { "accepted".into() }

pub type Value = serde_json::Value;

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct PermRule {
    pub id: String,
    #[serde(default)] pub from: String, // member id or *
    #[serde(default)] pub to: String,
    #[serde(default = "default_message")] pub action: String, // message|discover|task
    #[serde(default = "default_true")] pub allow: bool,
    #[serde(default = "now_iso")] pub created_at: String,
}
fn default_message() -> String { "message".into() }
fn default_true() -> bool { true }

/// One tamper-evident evidence record (8.5). Every audited action —
/// proposals, authorisations, actions, outcomes, verification — chains:
/// hash = sha256(prev_hash|seq|ts|kind|detail). Legacy lines (no hash
/// fields) predate the chain and are counted honestly, never faked.
#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct AuditEvent {
    pub ts: String,
    pub kind: String,
    pub detail: String,
    #[serde(default)] pub seq: u64,
    #[serde(default)] pub prev_hash: String,
    #[serde(default)] pub hash: String,
}

impl AuditEvent {
    /// The canonical pre-image this record's hash covers.
    fn chain_preimage(&self) -> String {
        format!("{}|{}|{}|{}|{}", self.prev_hash, self.seq, self.ts, self.kind, self.detail)
    }
    fn chain_hash(&self) -> String { sha256_hex(self.chain_preimage().as_bytes()) }
}

// ---- Approval queue (5.4) ---------------------------------------------------

/// An approval.request envelope opened as a pending row for the admin queue.
#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct Approval {
    pub id: String,
    pub from: String,
    pub subject: String,
    pub detail: String,
    pub status: String, // pending|approved|denied
    pub created_at: String,
    pub decided_by: String,
    pub decided_at: String,
}

// ---- Contracts (contract-governance slice 1) --------------------------------
//
// The EIC pattern applied to the collective: orchestration becomes contract
// interpretation. A contract is an AUTHORISED RESPONSIBILITY with defined
// boundaries — obligations, permissions, prohibitions — that a member can
// hold and work inside. Delegation through a contract is decided by the
// deterministic kernel in main.rs, never by whoever holds the credentials.
//
// LEDGER DISCIPLINE (slice 1 honesty): contract lifecycle events live in the
// per-record `history` Vec and audit.jsonl only. They deliberately do NOT go
// into executive-ledger.jsonl — that hash chain is the Executive's
// deliberation record, not a general event log. The unified hash-chained
// evidence ledger (EIC §14.2 style) is a later slice.

pub const CONTRACT_KINDS: [&str; 4] = ["project", "work", "membership", "relationship"];
pub const CONTRACT_STATUS: [&str; 6] =
    ["draft", "active", "suspended", "fulfilled", "breached", "cancelled"];

/// Delegation/lifecycle trail on a contract — same shape as Task.history.
#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct ContractEvent { pub ts: String, pub event: String, pub detail: String }

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct Contract {
    pub id: String,
    #[serde(default)] pub kind: String, // project|work|membership|relationship
    pub title: String,
    #[serde(default)] pub objective: String,
    pub owner_id: String, // a member id, or the admin pseudo-id "admin"
    #[serde(default)] pub parent_id: String, // "" for roots — nested loops
    #[serde(default)] pub participants: Vec<String>, // member ids
    #[serde(default)] pub obligations: Vec<String>,
    #[serde(default)] pub permissions: Vec<String>, // granted action verbs, e.g. "task"
    #[serde(default)] pub prohibitions: Vec<String>, // forbidden action substrings
    #[serde(default)] pub conditions: Vec<String>,
    #[serde(default)] pub evidence: Vec<String>, // appended: deliverable/test references
    #[serde(default)] pub completion: String,    // acceptance criteria
    #[serde(default = "default_draft")] pub status: String,
    #[serde(default)] pub history: Vec<ContractEvent>,
    #[serde(default = "now_iso")] pub created_at: String,
    #[serde(default)] pub updated_at: String,
    /// monotonic creation sequence — created_at has one-second resolution, so
    /// same-second ties order by this (deterministic state law)
    #[serde(default)] pub seq: u64,
}
fn default_draft() -> String { "draft".into() }

// ---- Collective Knowledge Fabric (ARCHITECTURE §0b) ------------------------

pub const KNOWLEDGE_KINDS: [&str; 6] =
    ["fact", "decision", "research", "code", "conversation", "experience"];
pub const KNOWLEDGE_STATUS: [&str; 3] = ["active", "challenged", "superseded"];

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct Verification {
    pub ts: String,
    pub by_member: String,
    pub verdict: String, // support | challenge | verify
    pub note: String,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct KnowledgeItem {
    pub id: String,
    pub title: String,
    pub content: String,
    #[serde(default = "default_fact")] pub kind: String,
    pub contributed_by: String,
    #[serde(default)] pub source: String, // provenance: origin + how obtained
    #[serde(default = "default_conf")] pub confidence: f64,
    #[serde(default)] pub tags: Vec<String>,
    #[serde(default = "default_active_s")] pub status: String,
    /// 6.1 ACL: "collective" | "private" | "project:<id>" (projects are not
    /// yet entities — visibility falls back to contributed_by ownership).
    #[serde(default = "default_access")] pub access: String,
    #[serde(default)] pub supersedes: String,
    #[serde(default)] pub verifications: Vec<Verification>,
    #[serde(default = "now_iso")] pub created_at: String,
    #[serde(default = "now_iso")] pub updated_at: String,
}
fn default_fact() -> String { "fact".into() }
fn default_conf() -> f64 { 0.5 }
fn default_active_s() -> String { "active".into() }
fn default_access() -> String { "collective".into() }

// ---- Federation v1 (roadmap 7.3): signed node-directory exchange ------------
//
// A node advertises its directory (names + capabilities + presence ONLY —
// never credentials, harness ids, or message data) as a signed manifest and
// pulls the same from peers. The federation secret itself lives ONLY in the
// LEGION_FED_SECRET environment variable of each node and is NEVER persisted
// here: federated.json stores no secret, no secret hash, nothing derived from
// it — only the public directory view the remote already advertises.

/// One member as advertised in a remote node's manifest.
#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct FederatedMember {
    pub id: String,
    pub name: String,
    #[serde(default)] pub capabilities: Vec<String>,
    #[serde(default)] pub presence: String,
}

/// A remote node's pulled manifest. `federated.json` holds one entry per
/// remote url; a pull REPLACES (upserts) the entry for its url.
#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct FederatedNode {
    pub url: String,
    pub name: String,
    pub fetched_at: String,
    pub members: Vec<FederatedMember>,
}

// ------------------------------------------------------------- store

pub struct Store {
    dir: PathBuf,
    /// 7.2: per-node salt for credential hashing (32 hex chars, salt.txt).
    pub salt: String,
    pub members: HashMap<String, Member>,
    pub harnesses: HashMap<String, Harness>,
    pub environments: HashMap<String, Environment>,
    pub tasks: HashMap<String, Task>,
    pub groups: HashMap<String, Group>,
    pub messages: Vec<Message>,
    pub perms: HashMap<String, PermRule>,
    pub knowledge: HashMap<String, KnowledgeItem>,
    pub approvals: HashMap<String, Approval>,
    pub contracts: HashMap<String, Contract>,
    pub audit: Vec<AuditEvent>,
    /// 7.3: pulled remote manifests, one per federated node url.
    pub federated: Vec<FederatedNode>,
    pub msg_seq: u64,
    /// monotonic contract creation sequence (same-second ordering tie-break)
    pub contract_seq: u64,
    /// 8.5 evidence chain: last good hash + seq, and the honest tamper record
    pub evidence_head: String,
    pub evidence_seq: u64,
    pub evidence_tamper: Option<String>,
    pub evidence_legacy: usize,
}

impl Store {
    pub fn load(dir: &Path) -> Result<Self> {
        fs::create_dir_all(dir)?;
        let mut st = Store {
            dir: dir.to_path_buf(),
            salt: Self::load_salt(dir),
            members: Self::read_map(dir.join("members.json"))?,
            harnesses: Self::read_map(dir.join("harnesses.json"))?,
            environments: Self::read_map(dir.join("environments.json"))?,
            tasks: Self::read_map(dir.join("tasks.json"))?,
            groups: Self::read_map(dir.join("groups.json"))?,
            messages: Self::read_messages(dir.join("messages.jsonl"))?,
            perms: Self::read_map(dir.join("permissions.json"))?,
            knowledge: Self::read_map(dir.join("knowledge.json"))?,
            approvals: Self::read_map(dir.join("approvals.json"))?,
            contracts: Self::read_map(dir.join("contracts.json"))?,
            audit: Self::read_audit(dir.join("audit.jsonl"))?,
            federated: Self::read_federated(dir.join("federated.json"))?,
            msg_seq: 0,
            contract_seq: 0,
            evidence_head: String::new(),
            evidence_seq: 0,
            evidence_tamper: None,
            evidence_legacy: 0,
        };
        // seq must RESUME above the stored history — a restart resetting the
        // counter to 0 would hand out seqs below old messages and make
        // since=<old-max> polls (connectors, bridges) permanently blind.
        st.msg_seq = st.messages.iter().map(|m| m.seq).max().unwrap_or(0);
        st.contract_seq = st.contracts.values().map(|c| c.seq).max().unwrap_or(0);
        // 8.5: verify the evidence chain on EVERY load. Tamper is named and
        // remembered — the chain continues from the last good record, so the
        // broken link stays visible in the file forever (never silently healed).
        {
            let mut expect_prev = String::new();
            let mut expect_seq: u64 = 0;
            let mut legacy = 0usize;
            let mut tamper: Option<String> = None;
            let mut last_good = String::new();
            let mut last_good_seq: u64 = 0;
            for (i, ev) in st.audit.iter().enumerate() {
                if ev.hash.is_empty() && ev.prev_hash.is_empty() {
                    legacy += 1;
                    continue;
                }
                if tamper.is_none() {
                    let mut bad: Option<String> = None;
                    if ev.prev_hash != expect_prev {
                        bad = Some(format!(
                            "line {}: prev_hash does not link to the chain (expected {}…, got {}…)",
                            i + 1,
                            &expect_prev[..expect_prev.len().min(8)],
                            &ev.prev_hash[..ev.prev_hash.len().min(8)]));
                    } else if ev.seq != expect_seq + 1 && expect_seq != 0 {
                        bad = Some(format!(
                            "line {}: seq {} breaks the sequence (expected {})",
                            i + 1, ev.seq, expect_seq + 1));
                    } else if ev.chain_hash() != ev.hash {
                        bad = Some(format!(
                            "line {}: content hash mismatch — this record was altered",
                            i + 1));
                    }
                    if let Some(desc) = bad {
                        tamper = Some(desc);
                        continue; // keep scanning to count the undamaged tail
                    }
                }
                last_good = ev.hash.clone();
                last_good_seq = ev.seq;
                expect_prev = ev.hash.clone();
                expect_seq = ev.seq;
            }
            st.evidence_head = last_good;
            st.evidence_seq = last_good_seq;
            st.evidence_tamper = tamper;
            st.evidence_legacy = legacy;
        }
        st.migrate_credentials();
        Ok(st)
    }

    /// 7.2 per-node salt: 32 hex chars persisted in salt.txt, created on first
    /// run. stdlib has no rand — new_id twice + timestamp through sha256 is the
    /// accepted entropy source for this salt.
    fn load_salt(dir: &Path) -> String {
        let p = dir.join("salt.txt");
        if p.exists() {
            let s = fs::read_to_string(&p).unwrap_or_default();
            let s = s.trim().to_string();
            if !s.is_empty() { return s; }
        }
        let material = format!("{}{}{}", new_id("salt"), new_id("salt"), now_ts());
        let salt = sha256_hex(material.as_bytes())[..32].to_string();
        let _ = Self::write_atomic(p, &salt);
        salt
    }

    /// 7.2 migration: any plaintext credential (not 64 lowercase hex) becomes
    /// sha256(salt + value) in memory. write_members / write_harnesses rewrite
    /// the whole map, so the hashes persist on the first write. Idempotent —
    /// an interrupted migration re-derives the same hash from the same salt.
    fn migrate_credentials(&mut self) {
        let salt = self.salt.clone();
        let hash = |cred: &str| sha256_hex(format!("{salt}{cred}").as_bytes());
        for m in self.members.values_mut() {
            if !is_stored_cred_hash(&m.credential) {
                m.credential = hash(&m.credential);
            }
        }
        for h in self.harnesses.values_mut() {
            if !is_stored_cred_hash(&h.credential) {
                h.credential = hash(&h.credential);
            }
        }
    }

    fn read_map<T: for<'de> Deserialize<'de> + Serialize + Clone>(p: PathBuf) -> Result<HashMap<String, T>> {
        if !p.exists() { return Ok(HashMap::new()); }
        let items: Vec<T> = serde_json::from_str(&fs::read_to_string(&p)?)?;
        Ok(items.into_iter().map(|x| {
            let v = serde_json::to_value(&x).unwrap_or(Value::Null);
            let id = v.get("id").and_then(|i| i.as_str()).unwrap_or_default().to_string();
            (id, x)
        }).collect())
    }

    fn read_messages(p: PathBuf) -> Result<Vec<Message>> {
        if !p.exists() { return Ok(Vec::new()); }
        Ok(fs::read_to_string(&p)?.lines()
            .filter_map(|l| serde_json::from_str::<Message>(l).ok()).collect())
    }

    fn read_audit(p: PathBuf) -> Result<Vec<AuditEvent>> {
        if !p.exists() { return Ok(Vec::new()); }
        Ok(fs::read_to_string(&p)?.lines()
            .filter_map(|l| serde_json::from_str::<AuditEvent>(l).ok()).collect())
    }

    fn write_map<T: Serialize>(p: PathBuf, items: Vec<&T>) -> Result<()> {
        Self::write_atomic(p, &serde_json::to_string_pretty(&items)?)
    }

    pub fn write_atomic(p: PathBuf, content: &str) -> Result<()> {
        let tmp = p.with_extension("tmp");
        fs::write(&tmp, content)?;
        fs::rename(&tmp, &p)?;
        Ok(())
    }

    pub fn write_members(&self) -> Result<()> {
        let mut v: Vec<&Member> = self.members.values().collect();
        v.sort_by(|a, b| a.name.cmp(&b.name));
        Self::write_map(self.dir.join("members.json"), v)
    }
    pub fn write_harnesses(&self) -> Result<()> {
        let mut v: Vec<&Harness> = self.harnesses.values().collect();
        v.sort_by(|a, b| a.name.cmp(&b.name));
        Self::write_map(self.dir.join("harnesses.json"), v)
    }
    pub fn write_environments(&self) -> Result<()> {
        let mut v: Vec<&Environment> = self.environments.values().collect();
        v.sort_by(|a, b| a.created_at.cmp(&b.created_at));
        Self::write_map(self.dir.join("environments.json"), v)
    }
    pub fn write_tasks(&self) -> Result<()> {
        let mut v: Vec<&Task> = self.tasks.values().collect();
        v.sort_by(|a, b| b.created_at.cmp(&a.created_at));
        Self::write_map(self.dir.join("tasks.json"), v)
    }
    pub fn write_groups(&self) -> Result<()> {
        let mut v: Vec<&Group> = self.groups.values().collect();
        v.sort_by(|a, b| a.name.cmp(&b.name));
        Self::write_map(self.dir.join("groups.json"), v)
    }
    pub fn write_perms(&self) -> Result<()> {
        let mut v: Vec<&PermRule> = self.perms.values().collect();
        v.sort_by(|a, b| a.created_at.cmp(&b.created_at));
        Self::write_map(self.dir.join("permissions.json"), v)
    }

    pub fn write_knowledge(&self) -> Result<()> {
        let mut v: Vec<&KnowledgeItem> = self.knowledge.values().collect();
        v.sort_by(|a, b| b.created_at.cmp(&a.created_at));
        Self::write_map(self.dir.join("knowledge.json"), v)
    }

    pub fn write_approvals(&self) -> Result<()> {
        let mut v: Vec<&Approval> = self.approvals.values().collect();
        v.sort_by(|a, b| b.created_at.cmp(&a.created_at));
        Self::write_map(self.dir.join("approvals.json"), v)
    }

    pub fn write_contracts(&self) -> Result<()> {
        let mut v: Vec<&Contract> = self.contracts.values().collect();
        v.sort_by(|a, b| b.created_at.cmp(&a.created_at));
        Self::write_map(self.dir.join("contracts.json"), v)
    }

    /// 7.3: pulled remote manifests (federated.json). No secret material is
    /// ever written here — see the federation section comment above.
    fn read_federated(p: PathBuf) -> Result<Vec<FederatedNode>> {
        if !p.exists() { return Ok(Vec::new()); }
        Ok(serde_json::from_str(&fs::read_to_string(&p)?)?)
    }

    pub fn write_federated(&self) -> Result<()> {
        let mut v = self.federated.clone();
        v.sort_by(|a, b| a.url.cmp(&b.url));
        Self::write_atomic(self.dir.join("federated.json"), &serde_json::to_string_pretty(&v)?)
    }

    /// EIC discipline — the executive ledger: every tick appends a
    /// hash-chained record (each record hashes the previous hash). The chain
    /// is verified on load; a broken chain is REPORTED (chain_valid=false),
    /// never silently rewritten. Append-only: nothing edits old rows.
    pub fn executive_ledger_append(&mut self, state_hash: &str, proposal_hash: &str,
                                   verdict: &str, decision: &str, applied: &Value,
                                   reasoning: &str) -> Result<Value> {
        let cut = |s: &str, n: usize| -> String {
            s.chars().take(n).collect()
        };
        let p = self.dir.join("executive-ledger.jsonl");
        let (last_hash, seq) = if p.exists() {
            let last = fs::read_to_string(&p)?
                .lines().filter(|l| !l.trim().is_empty()).last()
                .and_then(|l| serde_json::from_str::<Value>(l).ok());
            match last {
                Some(v) => (v.get("hash").and_then(|x| x.as_str())
                               .unwrap_or("").to_string(),
                            v.get("seq").and_then(|x| x.as_u64()).unwrap_or(0)),
                None => (String::new(), 0),
            }
        } else { (String::new(), 0) };
        let mut rec = json!({
            "seq": seq + 1,
            "ts": now_iso(),
            "state_hash": state_hash,
            "proposal_hash": proposal_hash,
            "verdict": verdict,
            "decision": decision,
            "applied": applied,
            "reasoning": cut(reasoning, 400),
            "prev_hash": last_hash,
        });
        let hash = sha256_hex(
            format!("{}{}", last_hash, rec.to_string()).as_bytes());
        rec["hash"] = json!(hash);
        use std::io::Write as _;
        let mut f = std::fs::OpenOptions::new().create(true).append(true).open(&p)?;
        writeln!(f, "{}", rec)?;
        Ok(rec)
    }

    /// (records newest-last, chain_valid) — the chain recomputes over every
    /// row; a single mismatch flags the whole ledger honestly.
    pub fn executive_ledger_load(&self) -> (Vec<Value>, bool) {
        let p = self.dir.join("executive-ledger.jsonl");
        if !p.exists() { return (Vec::new(), true); }
        let mut out = Vec::new();
        let mut prev = String::new();
        let mut valid = true;
        for l in fs::read_to_string(&p).unwrap_or_default().lines()
            .filter(|l| !l.trim().is_empty()) {
            let Ok(v) = serde_json::from_str::<Value>(l) else {
                valid = false; break;
            };
            let want = v.get("hash").and_then(|x| x.as_str()).unwrap_or("").to_string();
            let stated_prev = v.get("prev_hash").and_then(|x| x.as_str())
                .unwrap_or("").to_string();
            let mut check = v.clone();
            check["hash"] = json!("");
            let got = sha256_hex(
                format!("{}{}", stated_prev, check.to_string()).as_bytes());
            if stated_prev != prev || got != want { valid = false; break; }
            prev = want;
            out.push(v);
        }
        (out, valid)
    }

    /// Scored retrieval over title/tags/content (title ×3, tags ×2).
    pub fn search_knowledge(&self, q: &str, tag: &str, kind: &str) -> Vec<(&KnowledgeItem, i64)> {
        let ql = q.to_lowercase();
        let terms: Vec<&str> = ql.split_whitespace().collect();
        let mut hits: Vec<(&KnowledgeItem, i64)> = self.knowledge.values()
            .filter(|k| tag.is_empty() || k.tags.iter().any(|t| t.to_lowercase().contains(&tag.to_lowercase())))
            .filter(|k| kind.is_empty() || k.kind == kind)
            .map(|k| {
                let tl = k.title.to_lowercase();
                let cl = k.content.to_lowercase();
                let mut score = 0i64;
                if ql.is_empty() {
                    score = 1;
                } else {
                    for t in &terms {
                        if tl.contains(t) { score += 3; }
                        if k.tags.iter().any(|g| g.to_lowercase().contains(t)) { score += 2; }
                        if cl.contains(t) { score += 1; }
                    }
                }
                (k, score)
            })
            .filter(|(_, s)| *s > 0)
            .collect();
        hits.sort_by(|a, b| b.1.cmp(&a.1).then(b.0.created_at.cmp(&a.0.created_at)));
        hits.truncate(50);
        hits
    }

    pub fn append_message(&mut self, mut m: Message) -> Result<Message> {
        self.msg_seq += 1;
        m.seq = self.msg_seq;
        use std::io::Write;
        let mut f = fs::OpenOptions::new().create(true).append(true)
            .open(self.dir.join("messages.jsonl"))?;
        writeln!(f, "{}", serde_json::to_string(&m)?)?;
        self.messages.push(m.clone());
        if self.messages.len() > 5000 { self.messages.drain(0..2000); }
        Ok(m)
    }

    /// Rewrite the mailspool after delivered-status updates (jsonl is
    /// append-only for new mail; this full rewrite only happens on reads).
    pub fn write_messages(&self) -> Result<()> {
        let content: String = self.messages.iter()
            .map(|m| serde_json::to_string(m).unwrap_or_default())
            .collect::<Vec<_>>().join("\n");
        Self::write_atomic(self.dir.join("messages.jsonl"), &content)
    }

    pub fn audit(&mut self, kind: &str, detail: &str) -> Result<()> {
        // 8.5: every audited action is a chain record. The hash covers the
        // canonical pre-image; a fork after tampering keeps the break visible.
        self.evidence_seq += 1;
        let mut ev = AuditEvent {
            ts: now_iso(),
            kind: kind.into(),
            detail: detail.into(),
            seq: self.evidence_seq,
            prev_hash: self.evidence_head.clone(),
            hash: String::new(),
        };
        ev.hash = ev.chain_hash();
        self.evidence_head = ev.hash.clone();
        println!("[audit] {} {}", ev.kind, ev.detail);
        use std::io::Write;
        let mut f = fs::OpenOptions::new().create(true).append(true)
            .open(self.dir.join("audit.jsonl"))?;
        writeln!(f, "{}", serde_json::to_string(&ev)?)?;
        self.audit.push(ev);
        if self.audit.len() > 5000 { self.audit.drain(0..2000); }
        Ok(())
    }

    /// Default-deny messaging (ARCHITECTURE §2.7). Admin bypasses upstream.
    pub fn perm_allows(&self, from: &str, to: &str, action: &str) -> bool {
        self.perms.values().any(|r| {
            r.allow && r.action == action
                && (r.from == "*" || r.from == from)
                && (r.to == "*" || r.to == to)
        })
    }

    pub fn member_public(&self, m: &Member) -> Value {
        let mut v = serde_json::to_value(m).unwrap_or(Value::Null);
        if let Some(o) = v.as_object_mut() {
            o.remove("credential"); // credentials never leave the directory
            o.insert("presence".into(), Value::String(m.effective_presence()));
            o.insert("available".into(), Value::Bool(m.available()));
            o.insert("harness_name".into(), Value::String(
                self.harnesses.get(&m.harness_id).map(|h| h.name.clone()).unwrap_or_default()));
            o.insert("last_seen_iso".into(), Value::String(iso_of(m.last_heartbeat)));
            o.insert("environment".into(), serde_json::to_value(
                self.environments.get(&m.environment_id)).unwrap_or(Value::Null));
        }
        v
    }

    /// First-run: the house node seeds itself honestly.
    pub fn seed_if_empty(&mut self) -> Result<()> {
        if !self.harnesses.is_empty() { return Ok(()); }
        // 7.2: seeded credentials are hashed at rest too — they are random
        // ids nobody is told, so only their hashes ever exist.
        let salt = self.salt.clone();
        let cred_hash = |c: String| sha256_hex(format!("{salt}{c}").as_bytes());
        let h = Harness {
            id: new_id("h"), name: "house-node-01".into(), host: "rog (windows 11)".into(),
            endpoint: "stdio://".into(), status: "active".into(),
            credential: cred_hash(new_id("cred")), last_heartbeat: now_ts(), created_at: now_iso(),
        };
        self.harnesses.insert(h.id.clone(), h.clone());
        let defs = [
            ("monkey", "The Monkey coding agent (minion-rs + tkinter GUI)", "native", vec!["coding", "file-processing", "system-administration"]),
            ("agent-messenger", "LEGION Control Centre messaging", "service", vec!["communication"]),
            ("big-llm", "big-llm web-brain gateway (7 lanes)", "remote", vec!["model-inference", "communication"]),
        ];
        for (name, desc, mtype, caps) in defs {
            let id = new_id("m");
            self.members.insert(id.clone(), Member {
                id, name: name.into(), description: desc.into(), member_type: mtype.into(),
                harness_id: h.id.clone(), model: String::new(), environment_id: String::new(),
                capabilities: caps.iter().map(|s| s.to_string()).collect(), endpoints: vec![], presence_self: "registered".into(),
                admin_status: String::new(), credential: cred_hash(new_id("cred")), auth_identity: String::new(),
                created_at: now_iso(), last_heartbeat: 0.0,
                parent_id: String::new(), fingerprint_sig: String::new(),
                personality: Default::default(),
                brain_profile: Default::default(),
            });
        }
        self.write_members()?;
        self.write_harnesses()?;
        self.audit("seed", "house-node-01 registered with 3 founding members")?;
        Ok(())
    }
}
