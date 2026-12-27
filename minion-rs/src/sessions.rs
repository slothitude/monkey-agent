//! Session persistence — flat JSON files under `~/.minion/sessions/`,
//! same shape as the original minion so both can share the directory:
//! {id, messages, created_at, updated_at, title, cwd, model, ...}

use crate::config::{expand_tilde, Config};
use anyhow::Result;
use serde_json::{json, Value};
use std::path::{Path, PathBuf};

#[derive(Clone, Debug)]
pub struct Session {
    pub id: String,
    pub messages: Vec<Value>,
    pub title: Option<String>,
    pub created_at: f64,
    pub updated_at: f64,
    pub model: Option<String>,
    pub cwd: Option<String>,
    pub extra: Value, // other metadata preserved on save
}

pub fn sessions_dir(cfg: &Config) -> PathBuf {
    match std::env::var("MINION_SESSIONS_DIR") {
        Ok(p) if !p.is_empty() => expand_tilde(&p),
        _ => cfg.minion_home.join("sessions"),
    }
}

pub fn now_epoch() -> f64 {
    std::time::SystemTime::now()
        .duration_since(std::time::UNIX_EPOCH)
        .map(|d| d.as_secs_f64())
        .unwrap_or(0.0)
}

/// Keep the head and tail halves, eliding the middle — same shape as the
/// original's TOOL_RESULT_CHARS cap behavior.
pub fn truncate_chars(s: &str, max_chars: usize) -> String {
    let trimmed = s.trim();
    let n = trimmed.chars().count();
    if n <= max_chars {
        return trimmed.to_string();
    }
    let head: String = trimmed.chars().take(max_chars / 2).collect();
    let tail: String = trimmed.chars().skip(n - max_chars / 2).collect();
    format!(
        "{}\n[... {} chars truncated ...]\n{}",
        head,
        n - max_chars,
        tail
    )
}

/// YYYYMMDD-HHMMSS-<6 hex>, like the original's `_new_session_id`.
pub fn new_session_id() -> String {
    let stamp = chrono::Local::now().format("%Y%m%d-%H%M%S").to_string();
    let nanos = std::time::SystemTime::now()
        .duration_since(std::time::UNIX_EPOCH)
        .map(|d| d.subsec_nanos() as u64 ^ d.as_secs())
        .unwrap_or(0);
    format!("{}-{:06x}", stamp, nanos & 0xffffff)
}

pub fn short_id(session_id: &str) -> String {
    session_id.rsplit('-').next().unwrap_or(session_id).to_string()
}

/// First-user-message → filesystem-safe-ish title.
pub fn safe_title(text: &str, maxlen: usize) -> Option<String> {
    let text: String = text.split_whitespace().collect::<Vec<_>>().join(" ");
    let text: String = text.chars().filter(|c| c.is_printable()).collect();
    let mut out: String = text.chars().take(maxlen).collect();
    if text.chars().count() > maxlen {
        out = text.chars().take(maxlen - 1).collect();
        out.push('…');
    }
    if out.is_empty() { None } else { Some(out) }
}

trait Printable {
    fn is_printable(&self) -> bool;
}
impl Printable for char {
    fn is_printable(&self) -> bool {
        !self.is_control()
    }
}

fn is_empty_assistant_message(msg: &Value) -> bool {
    if msg.get("role").and_then(|r| r.as_str()) != Some("assistant") {
        return false;
    }
    if msg.get("tool_calls").and_then(|t| t.as_array()).is_some() {
        return false;
    }
    match msg.get("content") {
        None | Some(Value::Null) => true,
        Some(Value::String(s)) => s.trim().is_empty(),
        Some(Value::Array(parts)) => parts.iter().all(|p| match p {
            Value::String(s) => s.trim().is_empty(),
            Value::Object(o) => o
                .get("text")
                .and_then(|t| t.as_str())
                .map(|t| t.trim().is_empty())
                .unwrap_or(true),
            _ => true,
        }),
        _ => false,
    }
}

pub fn prune_empty_assistant_messages(messages: &mut Vec<Value>) -> usize {
    let before = messages.len();
    messages.retain(|m| !is_empty_assistant_message(m));
    before - messages.len()
}

fn session_path(cfg: &Config, session_id: &str) -> PathBuf {
    sessions_dir(cfg).join(format!("{}.json", session_id))
}

pub fn save(cfg: &Config, session: &mut Session) -> Result<()> {
    let dir = sessions_dir(cfg);
    std::fs::create_dir_all(&dir)?;
    prune_empty_assistant_messages(&mut session.messages);
    session.updated_at = now_epoch();
    let path = session_path(cfg, &session.id);

    // Preserve metadata written earlier (partial writes must not clobber).
    let mut data: Value = std::fs::read_to_string(&path)
        .ok()
        .and_then(|t| serde_json::from_str::<Value>(&t).ok())
        .filter(|v| v.is_object())
        .unwrap_or_else(|| json!({}));
    let obj = data.as_object_mut().unwrap();
    obj.insert("id".into(), json!(session.id));
    obj.insert("messages".into(), Value::Array(session.messages.clone()));
    obj.entry("created_at")
        .or_insert(json!(session.created_at));
    obj.insert("updated_at".into(), json!(session.updated_at));
    if let Some(t) = &session.title {
        obj.insert("title".into(), json!(t));
    }
    if let Some(m) = &session.model {
        obj.insert("model".into(), json!(m));
    }
    if let Some(c) = &session.cwd {
        obj.insert("cwd".into(), json!(c));
    }
    if let (Some(eo), Some(no)) = (data.as_object_mut(), session.extra.as_object()) {
        for (k, v) in no {
            if !v.is_null() {
                eo.insert(k.clone(), v.clone());
            }
        }
    }
    let tmp = path.with_extension("json.tmp");
    std::fs::write(&tmp, serde_json::to_string(&data)?)?;
    std::fs::rename(&tmp, &path)?;
    Ok(())
}

pub fn load(cfg: &Config, session_id: &str) -> Option<Session> {
    let path = session_path(cfg, session_id);
    let text = std::fs::read_to_string(path).ok()?;
    let data: Value = serde_json::from_str(&text).ok()?;
    from_json_value(data, session_id)
}

fn from_json_value(data: Value, fallback_id: &str) -> Option<Session> {
    if !data.is_object() {
        return None;
    }
    let mut messages = data
        .get("messages")?
        .as_array()
        .cloned()
        .unwrap_or_default();
    prune_empty_assistant_messages(&mut messages);
    let id = data
        .get("id")
        .and_then(|i| i.as_str())
        .unwrap_or(fallback_id)
        .to_string();
    let preview = messages
        .iter()
        .find(|m| m.get("role").and_then(|r| r.as_str()) == Some("user"))
        .and_then(|m| m.get("content"))
        .and_then(|c| c.as_str())
        .and_then(|s| safe_title(s, 60));
    Some(Session {
        id: id.clone(),
        title: data
            .get("title")
            .and_then(|t| t.as_str())
            .map(String::from)
            .or(preview),
        created_at: data.get("created_at").and_then(|c| c.as_f64()).unwrap_or(0.0),
        updated_at: data.get("updated_at").and_then(|c| c.as_f64()).unwrap_or(0.0),
        model: data.get("model").and_then(|m| m.as_str()).map(String::from),
        cwd: data.get("cwd").and_then(|c| c.as_str()).map(String::from),
        extra: data.clone(),
        messages,
    })
}

pub fn new_session(_cfg: &Config, model: &str) -> Session {
    let cwd = std::env::current_dir()
        .unwrap_or_else(|_| PathBuf::from("."))
        .display()
        .to_string();
    Session {
        id: new_session_id(),
        messages: Vec::new(),
        title: None,
        created_at: now_epoch(),
        updated_at: now_epoch(),
        model: Some(model.to_string()),
        cwd: Some(cwd),
        extra: json!({}),
    }
}

/// Attach the system prompt once, at the front.
pub fn ensure_system_prompt(session: &mut Session, system: &str) {
    let has_system = session
        .messages
        .first()
        .map(|m| m.get("role").and_then(|r| r.as_str()) == Some("system"))
        .unwrap_or(false);
    if !has_system {
        session.messages.insert(0, json!({"role": "system", "content": system}));
    }
}

fn session_summary_from_file(_cfg: &Config, path: &Path) -> Option<Value> {
    let text = std::fs::read_to_string(path).ok()?;
    let data: Value = serde_json::from_str(&text).ok()?;
    from_json_value(data, path.file_stem()?.to_string_lossy().as_ref())
        .map(|s| summary_value(&s))
}

fn summary_value(s: &Session) -> Value {
    let n = s
        .messages
        .iter()
        .filter(|m| m.get("role").and_then(|r| r.as_str()) != Some("system"))
        .count();
    json!({
        "id": s.id,
        "short": short_id(&s.id),
        "title": s.title.clone().unwrap_or_else(|| "(empty)".into()),
        "updated_at": s.updated_at,
        "n": n,
        "model": s.model,
        "cwd": s.cwd,
    })
}

fn summary_matches(summary: &Value, query: &str) -> bool {
    if query.is_empty() {
        return true;
    }
    let q = query.to_lowercase();
    ["title", "id", "short"].iter().any(|k| {
        summary
            .get(k)
            .and_then(|v| v.as_str())
            .map(|s| s.to_lowercase().contains(&q))
            .unwrap_or(false)
    })
}

/// Newest-first session summaries (filesystem mtime ordering, like the original).
pub fn list(cfg: &Config, limit: usize, query: Option<&str>) -> Vec<Value> {
    let dir = sessions_dir(cfg);
    let mut files: Vec<(std::time::SystemTime, PathBuf)> = Vec::new();
    if let Ok(entries) = std::fs::read_dir(&dir) {
        for entry in entries.flatten() {
            let path = entry.path();
            if path.extension().and_then(|e| e.to_str()) != Some("json") {
                continue;
            }
            if let Ok(meta) = entry.metadata() {
                if let Ok(mtime) = meta.modified() {
                    files.push((mtime, path));
                }
            }
        }
    }
    files.sort_by(|a, b| b.0.cmp(&a.0));
    let mut out = Vec::new();
    for (_, path) in files {
        if let Some(summary) = session_summary_from_file(cfg, &path) {
            if !summary_matches(&summary, query.unwrap_or("")) {
                continue;
            }
            out.push(summary);
            if out.len() >= limit {
                break;
            }
        }
    }
    out
}

pub fn delete(cfg: &Config, session_id: &str) -> bool {
    std::fs::remove_file(session_path(cfg, session_id)).is_ok()
}

/// Resolve a user-typed target: full id, 1-based index into recents,
/// unique prefix, short id suffix, or exact title.
pub fn resolve_target(cfg: &Config, target: &str) -> Option<String> {
    let target = target.trim();
    if target.is_empty() {
        return None;
    }
    let recents = list(cfg, 50, None);
    let ids: Vec<String> = recents
        .iter()
        .filter_map(|s| s.get("id").and_then(|i| i.as_str()).map(String::from))
        .collect();
    if let Ok(idx) = target.parse::<usize>() {
        if (1..=ids.len()).contains(&idx) {
            return Some(ids[idx - 1].clone());
        }
    }
    if ids.iter().any(|i| i == target) {
        return Some(target.to_string());
    }
    let prefixed: Vec<&String> = ids.iter().filter(|i| i.starts_with(target)).collect();
    if prefixed.len() == 1 {
        return Some(prefixed[0].clone());
    }
    let suffixed: Vec<&String> = ids
        .iter()
        .filter(|i| i.ends_with(&format!("-{}", target)) || short_id(i) == target)
        .collect();
    if suffixed.len() == 1 {
        return Some(suffixed[0].clone());
    }
    let titled: Vec<String> = recents
        .iter()
        .filter(|s| {
            s.get("title").and_then(|t| t.as_str()) == Some(target)
        })
        .filter_map(|s| s.get("id").and_then(|i| i.as_str()).map(String::from))
        .collect();
    if titled.len() == 1 {
        return Some(titled[0].clone());
    }
    None
}
