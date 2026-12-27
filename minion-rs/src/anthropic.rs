//! Native Anthropic Messages API client (streaming SSE).
//!
//! Converts minion's OpenAI-style internal message array into Anthropic's
//! format (system param, content blocks, tool_use / tool_result) and maps
//! Anthropic's event stream back into the same StreamResult the agent loop
//! already understands.

use crate::openai::{ToolCall, StreamResult, Usage};
use anyhow::{anyhow, Context, Result};
use serde_json::{json, Value};
use std::collections::BTreeMap;
use std::io::{BufRead, BufReader};

pub const ANTHROPIC_VERSION: &str = "2023-06-01";
pub const DEFAULT_BASE: &str = "https://api.anthropic.com";

/// OpenAI-style function tools → Anthropic tool definitions.
fn convert_tools(tools: &[Value]) -> Vec<Value> {
    tools
        .iter()
        .filter_map(|t| {
            let f = t.get("function")?;
            Some(json!({
                "name": f.get("name").and_then(|n| n.as_str()).unwrap_or(""),
                "description": f.get("description").and_then(|d| d.as_str()).unwrap_or(""),
                "input_schema": f.get("parameters").cloned().unwrap_or_else(|| json!({"type": "object", "properties": {}})),
            }))
        })
        .collect()
}

/// OpenAI-style messages → (system string, anthropic messages array).
/// Consecutive `role:"tool"` results are merged into one user message of
/// tool_result blocks, as Anthropic requires.
fn convert_messages(messages: &[Value]) -> (String, Vec<Value>) {
    let mut system = String::new();
    let mut out: Vec<Value> = Vec::new();

    fn push_tool_result(out: &mut Vec<Value>, id: &str, content: &str) {
        let block = json!({"type": "tool_result", "tool_use_id": id, "content": content});
        match out.last_mut() {
            Some(last) if last.get("role").and_then(|r| r.as_str()) == Some("user") => {
                if let Some(arr) = last.get_mut("content").and_then(|c| c.as_array_mut()) {
                    if arr.iter().all(|b| b.get("type").and_then(|t| t.as_str()) == Some("tool_result")) {
                        arr.push(block);
                        return;
                    }
                }
                out.push(json!({"role": "user", "content": [block]}));
            }
            _ => out.push(json!({"role": "user", "content": [block]})),
        }
    }

    for m in messages {
        let role = m.get("role").and_then(|r| r.as_str()).unwrap_or("");
        match role {
            "system" => {
                if let Some(c) = m.get("content").and_then(|c| c.as_str()) {
                    if !system.is_empty() {
                        system.push_str("\n\n");
                    }
                    system.push_str(c);
                }
            }
            "user" => {
                let content = m.get("content").and_then(|c| c.as_str()).unwrap_or("");
                out.push(json!({"role": "user", "content": content}));
            }
            "assistant" => {
                let mut blocks: Vec<Value> = Vec::new();
                if let Some(c) = m.get("content").and_then(|c| c.as_str()) {
                    if !c.is_empty() {
                        blocks.push(json!({"type": "text", "text": c}));
                    }
                }
                if let Some(tcs) = m.get("tool_calls").and_then(|t| t.as_array()) {
                    for tc in tcs {
                        let args_raw = tc
                            .pointer("/function/arguments")
                            .and_then(|a| a.as_str())
                            .unwrap_or("{}");
                        let input: Value =
                            serde_json::from_str(args_raw).unwrap_or_else(|_| json!({}));
                        blocks.push(json!({
                            "type": "tool_use",
                            "id": tc.get("id").and_then(|i| i.as_str()).unwrap_or("toolu_unknown"),
                            "name": tc.pointer("/function/name").and_then(|n| n.as_str()).unwrap_or(""),
                            "input": input,
                        }));
                    }
                }
                if !blocks.is_empty() {
                    out.push(json!({"role": "assistant", "content": blocks}));
                }
            }
            "tool" => {
                let id = m.get("tool_call_id").and_then(|i| i.as_str()).unwrap_or("toolu_unknown");
                let content = m.get("content").and_then(|c| c.as_str()).unwrap_or("");
                push_tool_result(&mut out, id, content);
            }
            _ => {}
        }
    }
    (system, out)
}

struct BlockAcc {
    kind: String, // "text" | "tool_use" | "thinking"
    id: String,
    name: String,
    text: String,
    args: String,
}

/// Stream one Anthropic completion. `sink` gets ("content", txt) /
/// ("thinking", txt) deltas; interrupt is polled per SSE line.
#[allow(clippy::too_many_arguments)]
pub fn stream_chat(
    agent_http: &ureq::Agent,
    base_url: &str,
    api_key: &str,
    model: &str,
    max_tokens: i64,
    messages: &[Value],
    tools: &[Value],
    mut sink: impl FnMut(&str, &str),
    interrupt: Option<&std::sync::atomic::AtomicBool>,
) -> Result<StreamResult> {
    let base = if base_url.is_empty() { DEFAULT_BASE } else { base_url };
    let url = format!("{}/v1/messages", base.trim_end_matches('/'));
    let (system, convo) = convert_messages(messages);
    let mut body = json!({
        "model": model,
        "max_tokens": max_tokens.max(1024),
        "messages": convo,
        "stream": true,
    });
    if !system.is_empty() {
        body["system"] = json!(system);
    }
    if !tools.is_empty() {
        body["tools"] = json!(convert_tools(tools));
    }

    let resp = agent_http
        .post(&url)
        .set("x-api-key", api_key)
        .set("anthropic-version", ANTHROPIC_VERSION)
        .set("Accept", "text/event-stream")
        .send_json(&body)
        .map_err(|e| {
            let msg = match e {
                ureq::Error::Status(code, resp) => {
                    let body = resp.into_string().unwrap_or_default();
                    let hint: String = serde_json::from_str::<Value>(&body)
                        .ok()
                        .and_then(|v| {
                            v.get("error").and_then(|err| err.get("message")).and_then(|m| {
                                m.as_str().map(String::from)
                            })
                        })
                        .unwrap_or(body);
                    format!("HTTP {} from Anthropic: {}", code, hint)
                }
                other => format!("connection error: {}", other),
            };
            anyhow!(msg)
        })?;

    let reader = BufReader::new(resp.into_reader());
    let mut out = StreamResult::default();
    let mut blocks: BTreeMap<u64, BlockAcc> = BTreeMap::new();
    let mut input_tokens: u64 = 0;
    let mut output_tokens: u64 = 0;
    let mut cache_read: u64 = 0;
    let mut saw_usage = false;
    let mut out_chars: usize = 0;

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
            continue;
        }
        let Some(data) = line.strip_prefix("data:") else {
            continue; // event: lines — the JSON's own "type" field is enough
        };
        let data = data.trim_start();
        let Ok(v) = serde_json::from_str::<Value>(data) else {
            continue;
        };
        match v.get("type").and_then(|t| t.as_str()).unwrap_or("") {
            "message_start" => {
                if let Some(u) = v.pointer("/message/usage") {
                    input_tokens = u.get("input_tokens").and_then(|t| t.as_u64()).unwrap_or(0);
                    cache_read = u
                        .get("cache_read_input_tokens")
                        .and_then(|t| t.as_u64())
                        .unwrap_or(0);
                    saw_usage = true;
                }
            }
            "content_block_start" => {
                let idx = v.get("index").and_then(|i| i.as_u64()).unwrap_or(0);
                let cb = v.get("content_block").cloned().unwrap_or(json!({}));
                let kind = cb.get("type").and_then(|t| t.as_str()).unwrap_or("text").to_string();
                blocks.insert(idx, BlockAcc {
                    kind: kind.clone(),
                    id: cb.get("id").and_then(|i| i.as_str()).unwrap_or("").to_string(),
                    name: cb.get("name").and_then(|n| n.as_str()).unwrap_or("").to_string(),
                    text: String::new(),
                    args: String::new(),
                });
            }
            "content_block_delta" => {
                let idx = v.get("index").and_then(|i| i.as_u64()).unwrap_or(0);
                let delta = v.get("delta").cloned().unwrap_or(json!({}));
                let dtype = delta.get("type").and_then(|t| t.as_str()).unwrap_or("");
                let entry = blocks.entry(idx).or_insert(BlockAcc {
                    kind: if dtype == "input_json_delta" { "tool_use".into() } else { "text".into() },
                    id: String::new(),
                    name: String::new(),
                    text: String::new(),
                    args: String::new(),
                });
                match dtype {
                    "text_delta" => {
                        if let Some(txt) = delta.get("text").and_then(|t| t.as_str()) {
                            entry.text.push_str(txt);
                            out.content.push_str(txt);
                            out_chars += txt.chars().count();
                            sink("content", txt);
                        }
                    }
                    "input_json_delta" => {
                        if let Some(txt) = delta.get("partial_json").and_then(|t| t.as_str()) {
                            entry.args.push_str(txt);
                        }
                    }
                    "thinking_delta" => {
                        if let Some(txt) = delta.get("thinking").and_then(|t| t.as_str()) {
                            out.reasoning.push_str(txt);
                            sink("thinking", txt);
                        }
                    }
                    _ => {}
                }
            }
            "content_block_stop" => {
                let idx = v.get("index").and_then(|i| i.as_u64()).unwrap_or(0);
                if let Some(b) = blocks.remove(&idx) {
                    if b.kind == "tool_use" && !b.name.is_empty() {
                        out.tool_calls.push(ToolCall {
                            id: if b.id.is_empty() {
                                format!("toolu_{}", idx)
                            } else {
                                b.id
                            },
                            name: b.name,
                            arguments: if b.args.trim().is_empty() { "{}".into() } else { b.args },
                        });
                    }
                }
            }
            "message_delta" => {
                if let Some(u) = v.get("usage") {
                    if let Some(o) = u.get("output_tokens").and_then(|t| t.as_u64()) {
                        output_tokens = o;
                        saw_usage = true;
                    }
                }
            }
            "message_stop" => break,
            "error" => {
                let msg = v
                    .pointer("/error/message")
                    .and_then(|m| m.as_str())
                    .unwrap_or("unknown Anthropic stream error");
                return Err(anyhow!("Anthropic stream error: {}", msg));
            }
            _ => {} // ping and friends
        }
    }

    if saw_usage {
        out.usage = Usage {
            input_tokens: input_tokens.saturating_sub(cache_read),
            output_tokens,
            cache_read_tokens: cache_read,
            reasoning_tokens: 0,
            api_calls: 1,
        };
    } else {
        out.usage.output_tokens = (out_chars / 4).max(1) as u64;
        out.usage.api_calls = 1;
    }
    Ok(out)
}

/// List models from Anthropic's /v1/models endpoint.
pub fn list_models(agent_http: &ureq::Agent, base_url: &str, api_key: &str) -> Result<Vec<String>> {
    let base = if base_url.is_empty() { DEFAULT_BASE } else { base_url };
    let url = format!("{}/v1/models?limit=100", base.trim_end_matches('/'));
    let resp = agent_http
        .get(&url)
        .set("x-api-key", api_key)
        .set("anthropic-version", ANTHROPIC_VERSION)
        .timeout(std::time::Duration::from_secs(15))
        .call()
        .map_err(|e| anyhow!("could not reach {}: {}", base, e))?;
    let v: Value = resp.into_json()?;
    Ok(v.get("data")
        .and_then(|d| d.as_array())
        .map(|arr| {
            arr.iter()
                .filter_map(|m| m.get("id").and_then(|i| i.as_str()).map(String::from))
                .collect()
        })
        .unwrap_or_default())
}
