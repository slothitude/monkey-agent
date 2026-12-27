//! Streaming OpenAI-compatible chat completions client (ureq, blocking).
//! Handles: `data: [DONE]`, CRLF, `: keep-alive` comment lines, per-index
//! `delta.tool_calls` accumulation, `reasoning_content` deltas, and the
//! final-chunk `usage` object.

use crate::protocol;
use anyhow::{anyhow, Context, Result};
use serde_json::{json, Value};
use std::collections::BTreeMap;
use std::io::{BufRead, BufReader};

#[derive(Clone, Debug, Default)]
pub struct Usage {
    pub input_tokens: u64,
    pub output_tokens: u64,
    pub cache_read_tokens: u64,
    pub reasoning_tokens: u64,
    pub api_calls: u64,
}

impl Usage {
    pub fn add(&mut self, other: &Usage) {
        self.input_tokens += other.input_tokens;
        self.output_tokens += other.output_tokens;
        self.cache_read_tokens += other.cache_read_tokens;
        self.reasoning_tokens += other.reasoning_tokens;
        self.api_calls += other.api_calls;
    }
    pub fn to_json(&self) -> Value {
        json!({
            "input_tokens": self.input_tokens,
            "output_tokens": self.output_tokens,
            "cache_read_tokens": self.cache_read_tokens,
            "reasoning_tokens": self.reasoning_tokens,
            "api_calls": self.api_calls,
        })
    }
}

#[derive(Clone, Debug)]
pub struct ToolCall {
    pub id: String,
    pub name: String,
    pub arguments: String, // raw JSON text
}

#[derive(Debug, Default)]
pub struct StreamResult {
    pub content: String,
    pub reasoning: String,
    pub tool_calls: Vec<ToolCall>,
    pub finish_reason: Option<String>,
    pub usage: Usage,
    pub interrupted: bool,
}

struct ToolCallAcc {
    id: String,
    name: String,
    args: String,
}

/// Stream one chat completion. `sink` receives `("content", txt)` /
/// `("thinking", txt)` deltas as they arrive. `interrupt` (if given) is
/// polled per SSE line; when set, the partial result is returned with
/// `interrupted: true`.
pub fn stream_chat(
    agent: &ureq::Agent,
    base_url: &str,
    api_key: &str,
    body: &Value,
    mut sink: impl FnMut(&str, &str),
    interrupt: Option<&std::sync::atomic::AtomicBool>,
) -> Result<StreamResult> {
    let url = format!("{}/chat/completions", base_url);
    let resp = agent
        .post(&url)
        .set("Authorization", &format!("Bearer {}", api_key))
        .set("Accept", "text/event-stream")
        .send_json(body)
        .map_err(|e| {
            let msg = match e {
                ureq::Error::Status(code, resp) => {
                    let body = resp.into_string().unwrap_or_default();
                    let hint: String = serde_json::from_str::<Value>(&body)
                        .ok()
                        .and_then(|v| {
                            v.get("error")
                                .map(|err| {
                                    err.get("message")
                                        .and_then(|m| m.as_str())
                                        .unwrap_or(&body)
                                        .to_string()
                                })
                                .or_else(|| Some(body.clone()))
                        })
                        .unwrap_or(body);
                    format!("HTTP {} from server: {}", code, truncate_chars(&hint, 500))
                }
                other => format!("connection error: {}", other),
            };
            anyhow!(msg)
        })?;

    let reader = BufReader::new(resp.into_reader());
    let mut out = StreamResult::default();
    let mut accs: BTreeMap<u64, ToolCallAcc> = BTreeMap::new();
    let mut chars_out: usize = 0;

    for line in reader.lines() {
        if let Some(flag) = interrupt {
            use std::sync::atomic::Ordering;
            if flag.load(Ordering::Relaxed) {
                out.interrupted = true;
                break;
            }
        }
        let line = line.context("stream read error")?;
        let line = line.trim_end_matches(['\r', '\n']);
        if line.is_empty() || line.starts_with(':') {
            continue; // SSE keep-alive comment / blank line
        }
        let Some(data) = line.strip_prefix("data:") else {
            continue; // event:/id:/retry: lines — ignore
        };
        let data = data.trim_start();
        if data == "[DONE]" {
            break;
        }
        let Ok(v) = serde_json::from_str::<Value>(data) else {
            continue; // tolerate malformed chunks rather than dying mid-turn
        };

        if let Some(choice) = v.get("choices").and_then(|c| c.as_array()).and_then(|c| c.first()) {
            if let Some(delta) = choice.get("delta") {
                if let Some(txt) = delta.get("content").and_then(|c| c.as_str()) {
                    if !txt.is_empty() {
                        out.content.push_str(txt);
                        chars_out += txt.chars().count();
                        sink("content", txt);
                    }
                }
                if let Some(txt) = delta.get("reasoning_content").and_then(|c| c.as_str()) {
                    if !txt.is_empty() {
                        out.reasoning.push_str(txt);
                        sink("thinking", txt);
                    }
                }
                // Some servers stream reasoning under delta.reasoning
                if let Some(txt) = delta.get("reasoning").and_then(|c| c.as_str()) {
                    if !txt.is_empty() {
                        out.reasoning.push_str(txt);
                        sink("thinking", txt);
                    }
                }
                if let Some(tcs) = delta.get("tool_calls").and_then(|t| t.as_array()) {
                    for tc in tcs {
                        let idx = tc.get("index").and_then(|i| i.as_u64()).unwrap_or(0);
                        let entry = accs.entry(idx).or_insert_with(|| ToolCallAcc {
                            id: String::new(),
                            name: String::new(),
                            args: String::new(),
                        });
                        if let Some(id) = tc.get("id").and_then(|i| i.as_str()) {
                            if !id.is_empty() {
                                entry.id.push_str(id);
                            }
                        }
                        if let Some(f) = tc.get("function") {
                            if let Some(n) = f.get("name").and_then(|n| n.as_str()) {
                                if !n.is_empty() {
                                    entry.name.push_str(n);
                                }
                            }
                            if let Some(a) = f.get("arguments").and_then(|a| a.as_str()) {
                                entry.args.push_str(a);
                            }
                        }
                    }
                }
            }
            if let Some(fr) = choice.get("finish_reason").and_then(|f| f.as_str()) {
                if !fr.is_empty() {
                    out.finish_reason = Some(fr.to_string());
                }
            }
        }
        if let Some(u) = v.get("usage").filter(|u| !u.is_null()) {
            let prompt_total = u.get("prompt_tokens").and_then(|p| p.as_u64()).unwrap_or(0);
            let completion_total = u
                .get("completion_tokens")
                .and_then(|p| p.as_u64())
                .unwrap_or(0);
            let cached = u
                .get("prompt_tokens_details")
                .and_then(|p| p.get("cached_tokens"))
                .and_then(|p| p.as_u64())
                .unwrap_or(0);
            let reasoning = u
                .get("completion_tokens_details")
                .and_then(|p| p.get("reasoning_tokens"))
                .and_then(|p| p.as_u64())
                .unwrap_or(0);
            out.usage = Usage {
                input_tokens: prompt_total.saturating_sub(cached),
                output_tokens: completion_total.saturating_sub(reasoning),
                cache_read_tokens: cached,
                reasoning_tokens: reasoning,
                api_calls: 1,
            };
        }
    }

    for (idx, acc) in accs {
        if acc.name.is_empty() {
            continue; // never got a function name — drop the fragment
        }
        let _ = idx;
        out.tool_calls.push(ToolCall {
            id: acc.id,
            name: acc.name,
            arguments: acc.args,
        });
    }
    // Estimate output tokens when the server sent no usage at all.
    if out.usage.api_calls == 0 {
        out.usage.output_tokens = (out.content.chars().count() / 4).max(1) as u64;
        out.usage.api_calls = 1;
    }
    let _ = chars_out;
    Ok(out)
}

fn truncate_chars(s: &str, max: usize) -> String {
    if s.chars().count() <= max {
        s.to_string()
    } else {
        let cut: String = s.chars().take(max).collect();
        format!("{}…", cut)
    }
}

#[allow(dead_code)]
pub fn notify_stream_error(msg: &str) {
    protocol::emit_kv("error", json!({ "message": msg }));
}
