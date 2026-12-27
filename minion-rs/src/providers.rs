//! Provider registry — named model sources with a kind:
//!   kind "openai"    → any OpenAI-compatible /chat/completions endpoint
//!                      (OpenAI, llama.cpp, vLLM, Ollama, OpenRouter, Z.ai, …)
//!   kind "anthropic" → Anthropic Messages API (api.anthropic.com or a proxy)
//!
//! Stored in ~/.minion/providers.json so the GUI can attach/switch/edit
//! providers without restarts. Env vars (MINION_BASE_URL / MINION_MODEL /
//! MINION_API_KEY) bootstrap a "local" provider for headless use, and the
//! original's built-ins (TOGETHER_API_KEY / OPENROUTER_API_KEY /
//! ANTHROPIC_API_KEY / OPENAI_API_KEY) auto-register too.

use crate::config::{expand_tilde, Config};
use anyhow::Result;
use serde_json::{json, Value};
use std::path::PathBuf;

#[derive(Clone, Debug)]
pub struct Provider {
    pub name: String,
    pub kind: String, // "openai" | "anthropic"
    pub base_url: String,
    pub api_key: String,
    pub model: Option<String>,
}

impl Provider {
    pub fn to_json(&self, redact: bool) -> Value {
        let key = if redact {
            let n = self.api_key.len();
            if n <= 8 {
                "••••".to_string()
            } else {
                format!("{}••••{}", &self.api_key[..4], &self.api_key[n - 4..])
            }
        } else {
            self.api_key.clone()
        };
        json!({
            "name": self.name,
            "kind": self.kind,
            "base_url": self.base_url,
            "api_key": key,
            "model": self.model,
        })
    }

    pub fn from_json(v: &Value) -> Option<Provider> {
        let name = v.get("name")?.as_str()?.to_string();
        if name.is_empty() {
            return None;
        }
        Some(Provider {
            name,
            kind: match v.get("kind").and_then(|k| k.as_str()) {
                Some("anthropic") => "anthropic".to_string(),
                _ => "openai".to_string(),
            },
            base_url: v
                .get("base_url")
                .and_then(|b| b.as_str())
                .unwrap_or("")
                .trim_end_matches('/')
                .to_string(),
            api_key: v
                .get("api_key")
                .and_then(|k| k.as_str())
                .unwrap_or("sk-noop")
                .to_string(),
            model: v
                .get("model")
                .and_then(|m| m.as_str())
                .filter(|m| !m.is_empty())
                .map(String::from),
        })
    }
}

#[derive(Clone, Debug, Default)]
pub struct Registry {
    pub providers: Vec<Provider>,
    pub active: String,
}

impl Registry {
    pub fn active_provider(&self) -> Option<&Provider> {
        self.providers.iter().find(|p| p.name == self.active)
    }

    pub fn upsert(&mut self, p: Provider) {
        match self.providers.iter_mut().find(|x| x.name == p.name) {
            Some(existing) => *existing = p,
            None => self.providers.push(p),
        }
    }

    pub fn delete(&mut self, name: &str) -> bool {
        let before = self.providers.len();
        self.providers.retain(|p| p.name != name);
        if self.active == name {
            self.active = self.providers.first().map(|p| p.name.clone()).unwrap_or_default();
        }
        before != self.providers.len()
    }

    pub fn set_active(&mut self, name: &str) -> bool {
        if self.providers.iter().any(|p| p.name == name) {
            self.active = name.to_string();
            true
        } else {
            false
        }
    }
}

fn providers_path(cfg: &Config) -> PathBuf {
    cfg.minion_home.join("providers.json")
}

/// Load providers.json, then bootstrap anything the env offers that isn't
/// already defined by the file.
pub fn load(cfg: &Config) -> Registry {
    let mut reg = Registry::default();
    let path = providers_path(cfg);
    if let Ok(text) = std::fs::read_to_string(&path) {
        if let Ok(v) = serde_json::from_str::<Value>(&text) {
            if let Some(items) = v.get("providers").and_then(|p| p.as_array()) {
                for item in items {
                    if let Some(p) = Provider::from_json(item) {
                        reg.providers.push(p);
                    }
                }
            }
            reg.active = v
                .get("active")
                .and_then(|a| a.as_str())
                .unwrap_or("")
                .to_string();
        }
    }

    // Bootstrap from env — only adds providers not already in the file.
    let env_local = Provider {
        name: "local".into(),
        kind: "openai".into(),
        base_url: cfg.base_url.clone(),
        api_key: cfg.api_key.clone(),
        model: Some(cfg.model.clone()),
    };
    if !reg.providers.is_empty() {
        // file present: env trio only fills in if "local" is explicitly listed
        if reg.providers.iter().any(|p| p.name == "local") {
            reg.upsert(env_local);
        }
    } else {
        reg.providers.push(env_local);
    }

    let builtins = [
        (
            "together",
            std::env::var("TOGETHER_API_KEY").ok(),
            Provider {
                name: "together".into(),
                kind: "openai".into(),
                base_url: "https://api.together.xyz/v1".into(),
                api_key: String::new(),
                model: Some("zai-org/GLM-5.2".into()),
            },
        ),
        (
            "openrouter",
            std::env::var("OPENROUTER_API_KEY").ok(),
            Provider {
                name: "openrouter".into(),
                kind: "openai".into(),
                base_url: "https://openrouter.ai/api/v1".into(),
                api_key: String::new(),
                model: Some("z-ai/glm-5.2".into()),
            },
        ),
        (
            "openai",
            std::env::var("OPENAI_API_KEY").ok(),
            Provider {
                name: "openai".into(),
                kind: "openai".into(),
                base_url: "https://api.openai.com/v1".into(),
                api_key: String::new(),
                model: Some("gpt-4o-mini".into()),
            },
        ),
        (
            "anthropic",
            std::env::var("ANTHROPIC_API_KEY").ok(),
            Provider {
                name: "anthropic".into(),
                kind: "anthropic".into(),
                base_url: "https://api.anthropic.com".into(),
                api_key: String::new(),
                model: Some("claude-sonnet-4-5".into()),
            },
        ),
    ];
    for (env_name, key, mut p) in builtins {
        if let Some(k) = key.filter(|k| !k.is_empty()) {
            if !reg.providers.iter().any(|x| x.name == env_name) {
                p.api_key = k;
                reg.providers.push(p);
            }
        }
    }

    // Pick active: file's active > MINION_ACTIVE > env local > first.
    if reg.active.is_empty() || !reg.set_active(&reg.active.clone()) {
        if let Ok(a) = std::env::var("MINION_ACTIVE") {
            if reg.set_active(&a) {
                return reg;
            }
        }
        if !reg.set_active("local") {
            reg.active = reg.providers.first().map(|p| p.name.clone()).unwrap_or_default();
        }
    }
    reg
}

pub fn save(cfg: &Config, reg: &Registry) -> Result<()> {
    std::fs::create_dir_all(&cfg.minion_home)?;
    let path = providers_path(cfg);
    let data = json!({
        "active": reg.active,
        "providers": reg.providers.iter().map(|p| p.to_json(false)).collect::<Vec<_>>(),
    });
    let tmp = path.with_extension("json.tmp");
    std::fs::write(&tmp, serde_json::to_string_pretty(&data)?)?;
    std::fs::rename(&tmp, &path)?;
    Ok(())
}

/// Default base URLs used by the GUI's settings dialog when the field is
/// left blank for a kind.
pub fn default_base(kind: &str) -> &'static str {
    match kind {
        "anthropic" => "https://api.anthropic.com",
        _ => "http://localhost:8000/v1",
    }
}

/// List models from a provider (both kinds). Returns ids, possibly empty.
pub fn list_models(agent_http: &ureq::Agent, p: &Provider) -> Result<Vec<String>, String> {
    match p.kind.as_str() {
        "anthropic" => crate::anthropic::list_models(agent_http, &p.base_url, &p.api_key)
            .map_err(|e| e.to_string()),
        _ => {
            let base = if p.base_url.is_empty() {
                return Err("provider has no base URL".into());
            } else {
                p.base_url.trim_end_matches('/')
            };
            let url = format!("{}/models", base);
            let resp = agent_http
                .get(&url)
                .set("Authorization", &format!("Bearer {}", p.api_key))
                .timeout(std::time::Duration::from_secs(15))
                .call()
                .map_err(|e| format!("could not reach {}: {}", base, e))?;
            let v: Value = resp.into_json().map_err(|e| format!("bad JSON: {}", e))?;
            Ok(v.get("data")
                .and_then(|d| d.as_array())
                .map(|arr| {
                    arr.iter()
                        .filter_map(|m| m.get("id").and_then(|i| i.as_str()).map(String::from))
                        .collect()
                })
                .unwrap_or_default())
        }
    }
}

#[allow(dead_code)]
pub fn tilde(p: &str) -> PathBuf {
    expand_tilde(p)
}
