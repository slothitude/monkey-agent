//! The data model: identities, harnesses, audit. File-backed, atomic writes.
//!
//! Phase-1 store: JSON files (agents.json, harnesses.json, audit.jsonl) with
//! tmp+rename atomic writes — the same pattern as Monkey's sessions/memory.
//! Stable IDs; the store swaps to SQLite/PostgreSQL later without touching
//! the API shape.

use anyhow::Result;
use serde::{Deserialize, Serialize};
use std::collections::HashMap;
use std::fs;
use std::path::{Path, PathBuf};
use std::sync::atomic::{AtomicU64, Ordering};
use std::time::{SystemTime, UNIX_EPOCH};

pub fn now_ts() -> f64 {
    SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map(|d| d.as_secs_f64())
        .unwrap_or(0.0)
}

pub fn now_iso() -> String {
    chrono::Utc::now().to_rfc3339_opts(chrono::SecondsFormat::Secs, true)
}

/// Pseudo-UUID v4 from nanos + counter + pid mixed through xorshift.
/// Honest note: random-looking, collision-safe for a local directory;
/// swap to the uuid crate when the build gains network access.
static ID_COUNTER: AtomicU64 = AtomicU64::new(0);

pub fn new_id(prefix: &str) -> String {
    let nanos = SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map(|d| d.as_nanos() as u64)
        .unwrap_or(0);
    let mut x = nanos
        ^ (ID_COUNTER.fetch_add(1, Ordering::Relaxed) << 24)
        ^ (std::process::id() as u64) << 8;
    x ^= x << 13;
    x ^= x >> 7;
    x ^= x << 17;
    let hex = format!("{:016x}", x);
    let hex2 = format!("{:016x}", nanos as u64);
    format!(
        "{}-{}{}-{}-{}-{}",
        prefix,
        &hex[0..4],
        &hex2[0..4],
        &hex[4..8],
        &hex2[4..12],
        &hex[8..16]
    )
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct Harness {
    pub id: String,
    pub name: String,
    #[serde(default)]
    pub host: String,
    #[serde(default)]
    pub endpoint: String,
    #[serde(default)]
    pub status: String, // active | suspended | revoked
    #[serde(default)]
    pub credential: String, // harness token (Phase 1: plaintext local)
    #[serde(default)]
    pub last_heartbeat: f64,
    #[serde(default = "now_iso")]
    pub created_at: String,
}

impl Harness {
    pub fn online(&self) -> bool {
        self.status == "active" && (now_ts() - self.last_heartbeat) < 90.0
    }
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct Agent {
    pub id: String,
    pub name: String,
    #[serde(default)]
    pub description: String,
    pub harness_id: String,
    #[serde(default)]
    pub capabilities: Vec<String>,
    #[serde(default)]
    pub endpoint: String,
    #[serde(default = "offline")]
    pub presence: String, // online | offline
    #[serde(default)]
    pub auth_identity: String,
    #[serde(default)]
    pub enabled: bool,
    #[serde(default = "now_iso")]
    pub created_at: String,
    #[serde(default)]
    pub last_seen: f64,
}

fn offline() -> String {
    "offline".into()
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct AuditEvent {
    pub ts: String,
    pub kind: String,
    pub detail: String,
}

pub struct Store {
    dir: PathBuf,
    pub agents: HashMap<String, Agent>,
    pub harnesses: HashMap<String, Harness>,
    pub audit: Vec<AuditEvent>,
}

impl Store {
    pub fn load(dir: &Path) -> Result<Self> {
        fs::create_dir_all(dir)?;
        let store = Store {
            dir: dir.to_path_buf(),
            agents: Self::read_map(dir.join("agents.json"))?,
            harnesses: Self::read_map(dir.join("harnesses.json"))?,
            audit: Self::read_audit(dir.join("audit.jsonl"))?,
        };
        Ok(store)
    }

    fn read_map<T: for<'de> Deserialize<'de> + Clone>(p: PathBuf) -> Result<HashMap<String, T>> {
        if !p.exists() {
            return Ok(HashMap::new());
        }
        let raw = fs::read_to_string(&p)?;
        let items: Vec<T> = serde_json::from_str(&raw)?;
        Ok(items.into_iter().map(|x| {
            let id = Self::id_of(&x);
            (id, x)
        }).collect())
    }

    // Serde generics can't reach struct fields; serialize to Value for the id.
    fn id_of<T: Serialize>(x: &T) -> String {
        let v = serde_json::to_value(x).unwrap_or(serde_json::Value::Null);
        v.get("id")
            .and_then(|i| i.as_str())
            .unwrap_or_default()
            .to_string()
    }

    fn read_audit(p: PathBuf) -> Result<Vec<AuditEvent>> {
        if !p.exists() {
            return Ok(Vec::new());
        }
        let mut out = Vec::new();
        for line in fs::read_to_string(&p)?.lines() {
            if let Ok(ev) = serde_json::from_str::<AuditEvent>(line) {
                out.push(ev);
            }
        }
        Ok(out)
    }

    pub fn write_agents(&self) -> Result<()> {
        let mut items: Vec<&Agent> = self.agents.values().collect();
        items.sort_by(|a, b| a.name.cmp(&b.name));
        Self::write_atomic(self.dir.join("agents.json"), &serde_json::to_string_pretty(&items)?)
    }

    pub fn write_harnesses(&self) -> Result<()> {
        let mut items: Vec<&Harness> = self.harnesses.values().collect();
        items.sort_by(|a, b| a.name.cmp(&b.name));
        Self::write_atomic(self.dir.join("harnesses.json"), &serde_json::to_string_pretty(&items)?)
    }

    pub fn append_audit(&mut self, kind: &str, detail: &str) -> Result<()> {
        let ev = AuditEvent { ts: now_iso(), kind: kind.into(), detail: detail.into() };
        println!("[audit] {} {}", ev.kind, ev.detail);
        use std::io::Write;
        let mut f = fs::OpenOptions::new()
            .create(true).append(true).open(self.dir.join("audit.jsonl"))?;
        writeln!(f, "{}", serde_json::to_string(&ev)?)?;
        self.audit.push(ev);
        if self.audit.len() > 5000 {
            self.audit.drain(0..2000);
        }
        Ok(())
    }

    pub fn write_atomic(p: PathBuf, content: &str) -> Result<()> {
        let tmp = p.with_extension("tmp");
        fs::write(&tmp, content)?;
        fs::rename(&tmp, &p)?;
        Ok(())
    }

    /// First-run seed: the directory registers its own house, honestly.
    pub fn seed_if_empty(&mut self) -> Result<()> {
        if !self.harnesses.is_empty() {
            return Ok(());
        }
        let h = Harness {
            id: new_id("h"),
            name: "house-desktop-01".into(),
            host: "rog (windows 11)".into(),
            endpoint: "stdio://".into(),
            status: "active".into(),
            credential: new_id("cred"),
            last_heartbeat: now_ts(),
            created_at: now_iso(),
        };
        self.harnesses.insert(h.id.clone(), h.clone());
        let defs = [
            ("monkey", "The Monkey coding agent (minion-rs engine + tkinter GUI)", vec!["coding", "file-processing", "system-administration"]),
            ("big-llm-gpt", "big-llm web brain lane — chatgpt.com", vec!["communication", "model-inference"]),
            ("big-llm-claude", "big-llm web brain lane — claude.ai", vec!["communication", "model-inference"]),
            ("big-llm-deepseek", "big-llm web brain lane — chat.deepseek.com", vec!["communication", "model-inference"]),
            ("directory-server", "Agent Directory itself", vec!["communication"]),
        ];
        for (name, desc, caps) in defs {
            let id = new_id("a");
            self.agents.insert(id.clone(), Agent {
                id,
                name: name.into(),
                description: desc.into(),
                harness_id: h.id.clone(),
                capabilities: caps,
                endpoint: "stdio://".into(),
                presence: "offline".into(),
                auth_identity: String::new(),
                enabled: true,
                created_at: now_iso(),
                last_seen: 0.0,
            });
        }
        self.write_agents()?;
        self.write_harnesses()?;
        self.append_audit("seed", "first run — house-desktop-01 + 5 identities registered")?;
        Ok(())
    }
}
