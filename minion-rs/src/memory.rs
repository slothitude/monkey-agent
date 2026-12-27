//! Graph auto-memory — a tiny local knowledge graph at
//! ~/.minion/memory/graph.json.
//!
//! - Nodes: durable facts/entities (label, type, content), deduped by label.
//! - Edges: typed relations between nodes (works_on / uses / prefers / …).
//! - Auto: after each completed turn the engine runs a small background
//!   extraction call and merges what it learned (memory_note event → GUI).
//! - Retrieval: keyword-scored seeds + 1-hop graph expansion, injected as a
//!   context block before each model call. No embeddings, no network —
//!   just token overlap plus graph adjacency, in the house chunk-graph style.

use anyhow::Result;
use serde_json::{json, Value};
use std::path::{Path, PathBuf};

#[derive(Clone, Debug)]
pub struct Node {
    pub id: String,
    pub label: String,
    pub ntype: String,
    pub content: String,
    pub created_at: f64,
    pub updated_at: f64,
    pub hits: u64,
}

#[derive(Clone, Debug)]
pub struct Edge {
    pub src: String,
    pub dst: String,
    pub rel: String,
    pub created_at: f64,
}

pub struct MemoryStore {
    pub nodes: Vec<Node>,
    pub edges: Vec<Edge>,
    path: PathBuf,
}

fn memory_dir(minion_home: &Path) -> PathBuf {
    minion_home.join("memory")
}

fn graph_path(minion_home: &Path) -> PathBuf {
    memory_dir(minion_home).join("graph.json")
}

fn now() -> f64 {
    std::time::SystemTime::now()
        .duration_since(std::time::UNIX_EPOCH)
        .map(|d| d.as_secs_f64())
        .unwrap_or(0.0)
}

fn norm_label(s: &str) -> String {
    s.split_whitespace()
        .collect::<Vec<_>>()
        .join(" ")
        .to_lowercase()
}

fn tokenize(s: &str) -> Vec<String> {
    s.to_lowercase()
        .split(|c: char| !c.is_alphanumeric())
        .filter(|t| t.len() >= 2)
        .map(String::from)
        .collect()
}

/// Plain JSON, human-greppable, atomic write — same policy as sessions.
impl MemoryStore {
    pub fn load(minion_home: &Path) -> MemoryStore {
        let path = graph_path(minion_home);
        let mut store = MemoryStore { nodes: Vec::new(), edges: Vec::new(), path: path.clone() };
        if let Ok(text) = std::fs::read_to_string(&path) {
            if let Ok(v) = serde_json::from_str::<Value>(&text) {
                if let Some(items) = v.get("nodes").and_then(|n| n.as_array()) {
                    for it in items {
                        let (Some(id), Some(label)) = (
                            it.get("id").and_then(|x| x.as_str()),
                            it.get("label").and_then(|x| x.as_str()),
                        ) else { continue };
                        store.nodes.push(Node {
                            id: id.to_string(),
                            label: label.to_string(),
                            ntype: it
                                .get("type")
                                .and_then(|x| x.as_str())
                                .unwrap_or("fact")
                                .to_string(),
                            content: it
                                .get("content")
                                .and_then(|x| x.as_str())
                                .unwrap_or("")
                                .to_string(),
                            created_at: it.get("created_at").and_then(|x| x.as_f64()).unwrap_or(0.0),
                            updated_at: it.get("updated_at").and_then(|x| x.as_f64()).unwrap_or(0.0),
                            hits: it.get("hits").and_then(|x| x.as_u64()).unwrap_or(0),
                        });
                    }
                }
                if let Some(items) = v.get("edges").and_then(|e| e.as_array()) {
                    for it in items {
                        let (Some(src), Some(dst)) = (
                            it.get("src").and_then(|x| x.as_str()),
                            it.get("dst").and_then(|x| x.as_str()),
                        ) else { continue };
                        store.edges.push(Edge {
                            src: src.to_string(),
                            dst: dst.to_string(),
                            rel: it.get("rel").and_then(|x| x.as_str()).unwrap_or("related").to_string(),
                            created_at: it.get("created_at").and_then(|x| x.as_f64()).unwrap_or(0.0),
                        });
                    }
                }
            }
        }
        store
    }

    pub fn save(&self) -> Result<()> {
        std::fs::create_dir_all(self.path.parent().unwrap_or(Path::new(".")))?;
        let data = json!({
            "nodes": self.nodes.iter().map(|n| json!({
                "id": n.id, "label": n.label, "type": n.ntype, "content": n.content,
                "created_at": n.created_at, "updated_at": n.updated_at, "hits": n.hits,
            })).collect::<Vec<_>>(),
            "edges": self.edges.iter().map(|e| json!({
                "src": e.src, "dst": e.dst, "rel": e.rel, "created_at": e.created_at,
            })).collect::<Vec<_>>(),
        });
        let tmp = self.path.with_extension("json.tmp");
        std::fs::write(&tmp, serde_json::to_string_pretty(&data)?)?;
        std::fs::rename(&tmp, &self.path)?;
        Ok(())
    }

    /// Add (or refresh) a node by normalized label. Returns (id, created?).
    pub fn add(&mut self, label: &str, ntype: &str, content: &str) -> (String, bool) {
        let norm = norm_label(label);
        if let Some(existing) = self.nodes.iter_mut().find(|n| norm_label(&n.label) == norm) {
            existing.updated_at = now();
            existing.hits += 1;
            if !content.is_empty() && content != existing.content {
                existing.content = content.to_string();
            }
            if !ntype.is_empty() {
                existing.ntype = ntype.to_string();
            }
            return (existing.id.clone(), false);
        }
        let id = format!("m{}", self.next_counter());
        self.nodes.push(Node {
            id: id.clone(),
            label: label.trim().to_string(),
            ntype: if ntype.is_empty() { "fact".into() } else { ntype.to_string() },
            content: content.to_string(),
            created_at: now(),
            updated_at: now(),
            hits: 0,
        });
        (id, true)
    }

    fn next_counter(&self) -> u64 {
        self.nodes
            .iter()
            .filter_map(|n| n.id.strip_prefix('m').and_then(|s| s.parse::<u64>().ok()))
            .max()
            .unwrap_or(0)
            + 1
    }

    pub fn link(&mut self, src: &str, dst: &str, rel: &str) {
        if src == dst {
            return;
        }
        let exists = self.edges.iter().any(|e| {
            e.src == src && e.dst == dst && e.rel == rel
        });
        if !exists {
            self.edges.push(Edge {
                src: src.to_string(),
                dst: dst.to_string(),
                rel: if rel.is_empty() { "related".into() } else { rel.to_string() },
                created_at: now(),
            });
        }
    }

    pub fn node(&self, id: &str) -> Option<&Node> {
        self.nodes.iter().find(|n| n.id == id)
    }

    /// Keyword-scored seeds, expanded 1-hop. Returns scored nodes + the edges
    /// between the returned set.
    pub fn search(&mut self, query: &str, limit: usize) -> (Vec<(String, f64)>, Vec<Value>) {
        let tokens = tokenize(query);
        let mut scores: Vec<(String, f64)> = Vec::new();
        if !self.nodes.is_empty() {
            for n in &self.nodes {
                let mut score = 0.0;
                if !tokens.is_empty() {
                    let label_toks = tokenize(&n.label);
                    let content_toks = tokenize(&n.content);
                    for t in &tokens {
                        if label_toks.iter().any(|lt| lt == t) {
                            score += 3.0;
                        } else if label_toks.iter().any(|lt| lt.starts_with(t.as_str())) {
                            score += 1.5;
                        }
                        if content_toks.iter().any(|ct| ct == t) {
                            score += 1.0;
                        }
                    }
                }
                // recency + usage nudges so fresh/used memories surface first
                score += (n.hits as f64) * 0.05;
                scores.push((n.id.clone(), score));
            }
            scores.sort_by(|a, b| b.1.partial_cmp(&a.1).unwrap_or(std::cmp::Ordering::Equal));
            let seeds = &scores[..scores.len().min(8)];
            let seed_map: std::collections::HashMap<String, f64> =
                seeds.iter().cloned().collect();
            // expand 1-hop neighbors with decay
            let mut expanded = seed_map.clone();
            for e in &self.edges {
                if let Some(s) = seed_map.get(&e.src) {
                    *expanded.entry(e.dst.clone()).or_insert(0.0) += s * 0.5;
                }
                if let Some(s) = seed_map.get(&e.dst) {
                    *expanded.entry(e.src.clone()).or_insert(0.0) += s * 0.5;
                }
            }
            let mut merged: Vec<(String, f64)> = expanded.into_iter().filter(|(_, s)| *s > 0.0).collect();
            merged.sort_by(|a, b| b.1.partial_cmp(&a.1).unwrap_or(std::cmp::Ordering::Equal));
            merged.truncate(limit.max(1));
            // count hits for surfaced nodes
            let surfaced: Vec<String> = merged.iter().map(|(id, _)| id.clone()).collect();
            for n in &mut self.nodes {
                if surfaced.contains(&n.id) {
                    n.hits += 1;
                }
            }
            let set: std::collections::HashSet<&str> =
                surfaced.iter().map(String::as_str).collect();
            let edges = self
                .edges
                .iter()
                .filter(|e| set.contains(e.src.as_str()) && set.contains(e.dst.as_str()))
                .map(|e| json!({"src": e.src, "dst": e.dst, "rel": e.rel}))
                .collect();
            return (merged, edges);
        }
        (scores, Vec::new())
    }

    /// The context block injected before each model call (may be empty).
    pub fn context_for(&mut self, query: &str) -> Option<String> {
        let (scored, _) = self.search(query, 10);
        let relevant: Vec<&(String, f64)> = scored.iter().filter(|(_, s)| *s > 0.0).collect();
        if relevant.is_empty() {
            return None;
        }
        let mut lines: Vec<String> = Vec::new();
        for (id, _score) in relevant.iter().take(10) {
            if let Some(n) = self.node(id) {
                lines.push(format!(
                    "• {} ({}): {}",
                    n.label,
                    n.ntype,
                    truncate_chars(&n.content, 220)
                ));
            }
        }
        if lines.is_empty() {
            return None;
        }
        Some(format!(
            "[Long-term memory — auto-collected facts about this user and their projects; \
use what's relevant, ignore anything stale]\n{}",
            lines.join("\n")
        ))
    }

    pub fn delete(&mut self, id: &str) -> bool {
        let before = self.nodes.len();
        self.nodes.retain(|n| n.id != id);
        self.edges.retain(|e| e.src != id && e.dst != id);
        before != self.nodes.len()
    }

    pub fn clear(&mut self) {
        self.nodes.clear();
        self.edges.clear();
    }

    pub fn stats(&self) -> Value {
        json!({"nodes": self.nodes.len(), "edges": self.edges.len()})
    }

    pub fn recent(&self, limit: usize) -> Vec<Value> {
        let mut nodes = self.nodes.clone();
        nodes.sort_by(|a, b| b.updated_at.partial_cmp(&a.updated_at).unwrap_or(std::cmp::Ordering::Equal));
        nodes
            .into_iter()
            .take(limit)
            .map(|n| {
                let connections = self
                    .edges
                    .iter()
                    .filter(|e| e.src == n.id || e.dst == n.id)
                    .count();
                json!({
                    "id": n.id, "label": n.label, "type": n.ntype,
                    "content": n.content, "updated_at": n.updated_at,
                    "connections": connections,
                })
            })
            .collect()
    }

    pub fn to_rows(&self) -> Vec<Value> {
        self.recent(usize::MAX)
    }
}

fn truncate_chars(s: &str, max: usize) -> String {
    if s.chars().count() <= max {
        s.to_string()
    } else {
        format!("{}…", s.chars().take(max).collect::<String>())
    }
}

/// Parse the extractor model's JSON reply (tolerates ``` fences and prose).
pub fn parse_extraction(text: &str) -> Option<(Vec<(String, String, String)>, Vec<(String, String, String)>)> {
    let mut body = text.trim();
    if let Some(start) = body.find('{') {
        if let Some(end) = body.rfind('}') {
            if end > start {
                body = &body[start..=end];
            }
        }
    }
    let v: Value = serde_json::from_str(body).ok()?;
    let mut nodes = Vec::new();
    if let Some(items) = v.get("nodes").and_then(|n| n.as_array()) {
        for it in items {
            let label = it.get("label").and_then(|x| x.as_str()).unwrap_or("");
            if label.is_empty() {
                continue;
            }
            nodes.push((
                label.chars().take(80).collect(),
                it.get("type").and_then(|x| x.as_str()).unwrap_or("fact").to_string(),
                it.get("content").and_then(|x| x.as_str()).unwrap_or("").to_string(),
            ));
        }
    }
    let mut edges = Vec::new();
    if let Some(items) = v.get("edges").and_then(|e| e.as_array()) {
        for it in items {
            let src = it.get("src").and_then(|x| x.as_str()).unwrap_or("");
            let dst = it.get("dst").and_then(|x| x.as_str()).unwrap_or("");
            if src.is_empty() || dst.is_empty() {
                continue;
            }
            edges.push((
                src.to_string(),
                dst.to_string(),
                it.get("rel").and_then(|x| x.as_str()).unwrap_or("related").to_string(),
            ));
        }
    }
    Some((nodes, edges))
}

pub const EXTRACT_SYSTEM: &str = "You maintain long-term memory for a coding agent. From the exchange below, extract only durable facts worth remembering about the user, their projects, tools, and preferences. Never store ephemeral task details, file contents, or anything already visible in the chat history itself. Respond with ONLY JSON, no prose:\n{\"nodes\":[{\"label\":\"short unique label\",\"type\":\"person|project|tool|preference|fact\",\"content\":\"one sentence\"}],\"edges\":[{\"src\":\"label\",\"dst\":\"label\",\"rel\":\"works_on|uses|prefers|part_of|related\"}]}\nReturn {\"nodes\":[],\"edges\":[]} if nothing durable. Maximum 6 nodes.";
