//! Configuration from env vars + `~/.env`, mirroring the original minion.
//! Single source (base_url / api_key / model) — multi-source routing is a
//! documented v1 deviation.

use anyhow::{anyhow, Context, Result};
use serde_json::{json, Value};
use std::path::PathBuf;

pub const GENERIC_MODEL_IDS: [&str; 5] = [
    "local-model",
    "model",
    "auto",
    "unknown",
    "gpt-3.5-turbo",
];

#[derive(Clone, Debug)]
pub struct Config {
    pub base_url: String,
    pub api_key: String,
    pub model: String,
    pub yolo: bool,
    pub max_tokens: i64,
    pub tool_result_chars: usize,
    pub read_file_lines: usize,
    pub bash_timeout_secs: u64,
    pub minion_home: PathBuf,
    pub cwd: PathBuf,
}

pub fn expand_tilde(path: &str) -> PathBuf {
    if path == "~" {
        return dirs::home_dir().unwrap_or_else(|| PathBuf::from("."));
    }
    if let Some(rest) = path.strip_prefix("~/").or_else(|| path.strip_prefix("~\\")) {
        if let Some(home) = dirs::home_dir() {
            return home.join(rest);
        }
    }
    PathBuf::from(path)
}

/// Load `~/.env` (or `$MINION_ENV_FILE`) into the environment without
/// clobbering vars already set — same rules as the original minion.
pub fn load_env_file() {
    let path = std::env::var("MINION_ENV_FILE").unwrap_or_else(|_| "~/.env".into());
    let path = expand_tilde(&path);
    let Ok(text) = std::fs::read_to_string(&path) else {
        return;
    };
    for raw in text.lines() {
        let line = raw.trim();
        if line.is_empty() || line.starts_with('#') || !line.contains('=') {
            continue;
        }
        let mut parts = line.splitn(2, '=');
        let key = parts.next().unwrap_or("").trim();
        let val = parts.next().unwrap_or("").trim();
        let mut key = key.to_string();
        let mut val = val.to_string();
        if let Some(stripped) = key.strip_prefix("export ") {
            key = stripped.trim().to_string();
        }
        if key.is_empty() || std::env::var_os(&key).is_some() {
            continue;
        }
        if val.len() >= 2
            && ((val.starts_with('\'') && val.ends_with('\''))
                || (val.starts_with('"') && val.ends_with('"')))
        {
            val = val[1..val.len() - 1].to_string();
        }
        std::env::set_var(&key, &val);
    }
}

fn env_or(name: &str, default: &str) -> String {
    std::env::var(name).ok().filter(|v| !v.is_empty()).unwrap_or_else(|| default.to_string())
}

fn env_int(name: &str, default: i64) -> i64 {
    std::env::var(name).ok().and_then(|v| v.parse().ok()).unwrap_or(default)
}

fn env_usize(name: &str, default: usize) -> usize {
    std::env::var(name).ok().and_then(|v| v.parse().ok()).unwrap_or(default)
}

/// Shorten a server-advertised model id that looks like a local file path
/// (`/models/Foo-Q4_K_M.gguf` → `Foo-Q4_K_M`), same as the original.
pub fn clean_model_id(advertised: &str) -> String {
    let lower_exts = [".gguf", ".bin", ".safetensors"];
    let lower = advertised.to_lowercase();
    if !lower_exts.iter().any(|ext| lower.ends_with(ext)) {
        return advertised.to_string();
    }
    let name = advertised.rsplit('/').next().unwrap_or(advertised);
    // strip "-00001-of-00009" shard suffixes
    let re_shard = |s: &str| -> String {
        // crude scan: find "-<5digits>-of-<5digits>" before a boundary
        let bytes = s.as_bytes();
        let mut out = s.to_string();
        let mut i = 0;
        while i + 15 <= bytes.len() {
            if bytes[i] == b'-'
                && bytes[i + 1..i + 6].iter().all(|b| b.is_ascii_digit())
                && bytes[i + 6..i + 10] == *b"-of-"
                && bytes[i + 10..i + 15].iter().all(|b| b.is_ascii_digit())
            {
                out = format!("{}{}", &s[..i], s[i + 15..].trim_start_matches(['-', '.']));
                break;
            }
            i += 1;
        }
        out
    };
    let mut name = re_shard(name);
    for ext in lower_exts {
        if name.to_lowercase().ends_with(ext) {
            name.truncate(name.len() - ext.len());
            break;
        }
    }
    name
}

impl Config {
    pub fn load() -> Result<Self> {
        load_env_file();
        let base_url = env_or("MINION_BASE_URL", "http://localhost:8000/v1")
            .trim_end_matches('/')
            .to_string();
        let api_key = env_or("MINION_API_KEY", "sk-noop");
        // Lazy: the active provider (providers.json) owns the model; only the
        // env-trio bootstrap "local" provider falls back to this, and it is
        // resolved against the provider's endpoint on first use.
        let model = std::env::var("MINION_MODEL").ok().filter(|v| !v.is_empty()).unwrap_or_default();
        let minion_home = std::env::var("MINION_HOME")
            .map(|p| expand_tilde(&p))
            .unwrap_or_else(|_| {
                dirs::home_dir()
                    .unwrap_or_else(|| PathBuf::from("."))
                    .join(".minion")
            });
        Ok(Self {
            base_url,
            api_key,
            model,
            yolo: std::env::var("MINION_APPROVAL").as_deref() == Ok("yolo"),
            max_tokens: env_int("MINION_MAX_TOKENS", 16000),
            tool_result_chars: env_usize("MINION_TOOL_RESULT_CHARS", 20000),
            read_file_lines: env_usize("MINION_READ_FILE_LINES", 400),
            bash_timeout_secs: env_int("MINION_BASH_TIMEOUT", 180).max(1) as u64,
            minion_home,
            cwd: std::env::current_dir().unwrap_or_else(|_| PathBuf::from(".")),
        })
    }

    pub fn agent(&self) -> ureq::Agent {
        ureq::AgentBuilder::new()
            .timeout_connect(std::time::Duration::from_secs(15))
            .build()
    }

    pub fn agent_long(&self) -> ureq::Agent {
        ureq::AgentBuilder::new()
            .timeout_connect(std::time::Duration::from_secs(15))
            .timeout(std::time::Duration::from_secs(3600))
            .build()
    }
}

/// Ask the server what it's serving when MINION_MODEL is unset.
pub fn resolve_model(base_url: &str, api_key: &str) -> Result<String> {
    let url = format!("{}/models", base_url);
    let resp = ureq::get(&url)
        .set("Authorization", &format!("Bearer {}", api_key))
        .timeout(std::time::Duration::from_secs(10))
        .call()
        .context(format!("could not reach {} to resolve MINION_MODEL", base_url))?;
    let v: Value = resp.into_json().context("bad JSON from /models")?;
    let ids: Vec<String> = v
        .get("data")
        .and_then(|d| d.as_array())
        .map(|arr| {
            arr.iter()
                .filter_map(|m| m.get("id").and_then(|i| i.as_str()))
                .map(|s| s.trim().to_string())
                .collect()
        })
        .ok_or_else(|| anyhow!("server returned no models"))?;
    // Prefer a chat-ish model: skip obvious TTS/embed/rerank/image endpoints
    // when the server hosts a mixed roster (llama-swap style).
    let non_chat = |id: &str| {
        ["tts", "music", "embed", "rerank", "whisper", "image", "ocr", "d1-omni",
         "lfm3-omni", "moss", "inkling"]
            .iter()
            .any(|bad| id.to_lowercase().contains(bad))
    };
    let pick = ids
        .iter()
        .find(|id| !non_chat(id))
        .or_else(|| ids.first())
        .ok_or_else(|| anyhow!("server returned no models"))?;
    if GENERIC_MODEL_IDS.iter().any(|g| pick.eq_ignore_ascii_case(g)) {
        return Ok(pick.clone());
    }
    Ok(clean_model_id(pick))
}

pub fn hello_config(cfg: &Config) -> Value {
    json!({
        "model": cfg.model,
        "base_url": cfg.base_url,
        "yolo": cfg.yolo,
        "cwd": cfg.cwd.display().to_string(),
        "home": cfg.minion_home.display().to_string(),
    })
}
