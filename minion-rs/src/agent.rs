//! The agent loop: stream a model turn, harvest tool calls (native or the
//! `[minion_tool_call]` text fallback), gate writes/commands on approval,
//! execute tools, feed observations back — until a plain answer or
//! `final_answer` lands.

use crate::anthropic;
use crate::config::Config;
use crate::memory::{self, MemoryStore};
use crate::mcp;
use crate::openai::{stream_chat, ToolCall, Usage};
use crate::protocol;
use crate::providers::{self, Provider};
use crate::sessions::{self, Session};
use crate::tools;
use serde_json::{json, Value};
use std::collections::HashMap;
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::mpsc::{Receiver, Sender};
use std::sync::{Arc, Mutex};

const MAX_TOOL_ITERATIONS: usize = 25;
const MAX_EMPTY_RETRIES: usize = 3;
const OPEN: &str = "[minion_tool_call]";
const CLOSE: &str = "[/minion_tool_call]";

#[derive(Debug, Clone)]
pub struct ApprovalDecision {
    pub id: String,
    pub decision: String, // "allow" | "deny" | "cancel"
}

pub struct Agent {
    pub cfg: Config,
    pub session: Session,
    pub yolo: bool,
    pub interrupt: Arc<AtomicBool>,
    pub providers: providers::Registry,
    pub mcp: Arc<Mutex<mcp::Manager>>,
    pub memory: Arc<Mutex<MemoryStore>>,
    pub memory_enabled: bool,
    memory_busy: Arc<AtomicBool>,
    turn_query: String,
    approval_tx: Sender<ApprovalDecision>,
    approval_rx: Receiver<ApprovalDecision>,
    approval_slot: Arc<Mutex<Option<Sender<ApprovalDecision>>>>,
    pub usage: Usage,
    empty_retries: usize,
}

impl Agent {
    #[allow(clippy::too_many_arguments)]
    pub fn new(
        cfg: Config,
        session: Session,
        providers: providers::Registry,
        memory: Arc<Mutex<MemoryStore>>,
        mcp: Arc<Mutex<mcp::Manager>>,
    ) -> Self {
        let (tx, rx) = std::sync::mpsc::channel::<ApprovalDecision>();
        let memory_enabled = std::env::var("MINION_MEMORY")
            .map(|v| !v.eq_ignore_ascii_case("off") && v != "0")
            .unwrap_or(true);
        Self {
            yolo: cfg.yolo,
            cfg,
            session,
            interrupt: Arc::new(AtomicBool::new(false)),
            providers,
            mcp,
            memory,
            memory_enabled,
            memory_busy: Arc::new(AtomicBool::new(false)),
            turn_query: String::new(),
            approval_tx: tx,
            approval_rx: rx,
            approval_slot: Arc::new(Mutex::new(None)),
            usage: Usage::default(),
            empty_retries: 0,
        }
    }

    /// The active provider, falling back to the env-trio bootstrap "local".
    pub fn active_provider(&self) -> Provider {
        self.providers.active_provider().cloned().unwrap_or(Provider {
            name: "local".into(),
            kind: "openai".into(),
            base_url: self.cfg.base_url.clone(),
            api_key: self.cfg.api_key.clone(),
            model: Some(self.cfg.model.clone()),
        })
    }

    pub fn approval_slot(&self) -> Arc<Mutex<Option<Sender<ApprovalDecision>>>> {
        self.approval_slot.clone()
    }

    pub fn interrupt_flag(&self) -> Arc<AtomicBool> {
        self.interrupt.clone()
    }

    pub fn set_cwd(&mut self, path: &str) -> std::io::Result<()> {
        std::env::set_current_dir(path)?;
        self.cfg.cwd = std::env::current_dir().unwrap_or_else(|_| self.cfg.cwd.clone());
        Ok(())
    }

    pub fn run_turn(&mut self, user_text: &str) {
        let started = std::time::Instant::now();
        self.interrupt.store(false, Ordering::Relaxed);
        self.turn_query = user_text.to_string();

        self.session.messages.push(json!({
            "role": "user",
            "content": user_text,
        }));
        if self.session.title.is_none() {
            self.session.title = sessions::safe_title(user_text, 60);
        }

        for iteration in 0..MAX_TOOL_ITERATIONS {
            match self.one_model_call() {
                Ok(res) => {
                    self.usage.add(&res.usage);
                    if res.interrupted {
                        self.finish_interrupted(started);
                        return;
                    }

                    let (visible, calls) = extract_tool_calls(&res.content);
                    let mut all_calls = calls;
                    for tc in &res.tool_calls {
                        let id = if tc.id.is_empty() {
                            format!("call_{}", all_calls.len())
                        } else {
                            tc.id.clone()
                        };
                        all_calls.push(ToolCall {
                            id,
                            name: tc.name.clone(),
                            arguments: tc.arguments.clone(),
                        });
                    }

                    // Record the assistant message exactly as the model produced it.
                    let mut assistant = json!({"role": "assistant"});
                    if !visible.trim().is_empty() {
                        assistant["content"] = json!(visible);
                    }
                    if !all_calls.is_empty() {
                        assistant["tool_calls"] = json!(all_calls.iter().map(|tc| json!({
                            "id": tc.id,
                            "type": "function",
                            "function": {"name": tc.name, "arguments": tc.arguments},
                        })).collect::<Vec<_>>());
                    }
                    self.session.messages.push(assistant);

                    if all_calls.is_empty() {
                        if visible.trim().is_empty() {
                            // Empty turn — nudge the model instead of dying silently.
                            self.empty_retries += 1;
                            if self.empty_retries <= MAX_EMPTY_RETRIES {
                                self.session.messages.push(json!({
                                    "role": "user",
                                    "content": "[system note: the model returned an empty turn — produce an answer or a tool call]"
                                }));
                                continue;
                            }
                            self.finish(started, json!({"empty": true}));
                            return;
                        }
                        self.maybe_extract_memory(user_text, &visible);
                        self.finish(started, json!({}));
                        return;
                    }
                    self.empty_retries = 0;

                    // Execute tool calls one at a time, gated on approval.
                    let mut cancelled = false;
                    for tc in &all_calls {
                        if tc.name == "final_answer" {
                            let args: Value = serde_json::from_str(&tc.arguments).unwrap_or(json!({}));
                            let answer = args.get("answer").and_then(|a| a.as_str()).unwrap_or("").to_string();
                            let status = args.get("status").and_then(|s| s.as_str()).unwrap_or("answered").to_string();
                            self.session.messages.push(json!({
                                "role": "tool",
                                "tool_call_id": tc.id,
                                "content": "The user has seen this answer.",
                            }));
                            let _ = status;
                            self.maybe_extract_memory(user_text, &answer);
                            self.finish(started, json!({"final_answer": answer}));
                            return;
                        }

                        let args_result: Result<Value, String> =
                            serde_json::from_str(&tc.arguments).map_err(|e| e.to_string());
                        let args = match args_result {
                            Ok(a) => a,
                            Err(e) => {
                                let msg = format!("[error] malformed tool arguments: {}", e);
                                protocol::emit_kv("tool_result", json!({
                                    "id": tc.id, "name": tc.name, "ok": false, "output": msg,
                                }));
                                self.session.messages.push(json!({
                                    "role": "tool", "tool_call_id": tc.id, "content": msg,
                                }));
                                continue;
                            }
                        };

                        protocol::emit_kv("tool_call", json!({
                            "id": tc.id,
                            "name": tc.name,
                            "args": args,
                        }));

                        let mcp_tool = tc.name.starts_with("mcp__");
                        if (tools::needs_approval(&tc.name) || mcp::Manager::needs_approval(&tc.name))
                            && !self.yolo
                        {
                            let (risk, rationale) = if mcp_tool {
                                (
                                    "MEDIUM".to_string(),
                                    format!("external MCP tool call: {}", tc.name),
                                )
                            } else {
                                tools::classify_risk(&tc.name, &args, &self.cfg.cwd)
                            };
                            match self.request_approval(tc, &args, &risk, &rationale) {
                                ApprovalOutcome::Allow => {}
                                ApprovalOutcome::Deny => {
                                    let msg = "DENIED by user".to_string();
                                    protocol::emit_kv("tool_result", json!({
                                        "id": tc.id, "name": tc.name, "ok": false, "output": msg,
                                    }));
                                    self.session.messages.push(json!({
                                        "role": "tool", "tool_call_id": tc.id, "content": msg,
                                    }));
                                    continue;
                                }
                                ApprovalOutcome::Cancel => {
                                    cancelled = true;
                                }
                            }
                        }
                        if cancelled {
                            let msg = "[cancelled by user]".to_string();
                            self.session.messages.push(json!({
                                "role": "tool", "tool_call_id": tc.id, "content": msg,
                            }));
                            self.finish_interrupted(started);
                            return;
                        }

                        let result = if mcp_tool {
                            match self.mcp.lock().unwrap().call(&tc.name, &args) {
                                Ok(r) => {
                                    protocol::emit_kv("tool_result", json!({
                                        "id": tc.id, "name": tc.name, "ok": true, "output": r,
                                    }));
                                    sessions::truncate_chars(&r, self.cfg.tool_result_chars)
                                }
                                Err(e) => {
                                    let msg = format!("[error] {}", e);
                                    protocol::emit_kv("tool_result", json!({
                                        "id": tc.id, "name": tc.name, "ok": false, "output": msg,
                                    }));
                                    msg
                                }
                            }
                        } else {
                            match tools::execute(&self.cfg, &tc.name, &args) {
                                Ok(r) => {
                                    protocol::emit_kv("tool_result", json!({
                                        "id": tc.id, "name": tc.name, "ok": true, "output": r,
                                    }));
                                    sessions::truncate_chars(&r, self.cfg.tool_result_chars)
                                }
                                Err(e) => {
                                    let msg = format!("[error] {}", e);
                                    protocol::emit_kv("tool_result", json!({
                                        "id": tc.id, "name": tc.name, "ok": false, "output": msg,
                                    }));
                                    msg
                                }
                            }
                        };
                        let result = tools::escape_tool_tags(&result);
                        self.session.messages.push(json!({
                            "role": "tool",
                            "tool_call_id": tc.id,
                            "content": result,
                        }));
                    }

                    if iteration + 1 >= MAX_TOOL_ITERATIONS {
                        self.session.messages.push(json!({
                            "role": "user",
                            "content": "[system note: stopped after too many tool calls without an answer — reply with a plain answer now]"
                        }));
                        continue;
                    }
                }
                Err(e) => {
                    protocol::emit_kv("error", json!({"message": e.to_string()}));
                    self.session.messages.push(json!({
                        "role": "user",
                        "content": format!("[system note: the model call failed: {}]", e),
                    }));
                    self.finish(started, json!({"failed": true}));
                    return;
                }
            }
        }
        self.finish(std::time::Instant::now(), json!({"note": "iteration cap reached"}))
    }

    fn one_model_call(&mut self) -> Result<StreamOutcome, anyhow::Error> {
        // Snapshot messages + inject memory context (never mutate history).
        let mut messages = self.session.messages.clone();
        if self.memory_enabled {
            let ctx = {
                let mut store = self.memory.lock().unwrap();
                store.context_for(&self.turn_query)
            };
            if let Some(ctx) = ctx {
                // insert before trailing tool-result run, else before the last message
                let mut insert_at = messages.len().saturating_sub(1);
                while insert_at > 0
                    && messages[insert_at]
                        .get("role")
                        .and_then(|r| r.as_str())
                        == Some("tool")
                {
                    insert_at -= 1;
                }
                messages.insert(insert_at, json!({"role": "system", "content": ctx}));
            }
        }

        // Built-in + MCP tools.
        let mut all_tools = tools::tool_schemas();
        {
            let mgr = self.mcp.lock().unwrap();
            all_tools.extend(mgr.tool_schemas());
        }

        let provider = self.active_provider();
        let model = provider
            .model
            .clone()
            .unwrap_or_else(|| self.cfg.model.clone());

        let mut hold = Holdback::default();
        let flag = self.interrupt_flag();
        let http = self.cfg.agent_long();

        let sink = |kind: &str, txt: &str| {
            if kind == "content" {
                hold.feed(txt, &mut |s| {
                    protocol::emit_kv("assistant_delta", json!({"text": s}));
                });
            } else {
                protocol::emit_kv("thinking_delta", json!({"text": txt}));
            }
        };

        let res = match provider.kind.as_str() {
            "anthropic" => anthropic::stream_chat(
                &http,
                &provider.base_url,
                &provider.api_key,
                &model,
                self.cfg.max_tokens,
                &messages,
                &all_tools,
                sink,
                Some(&flag),
            ),
            _ => {
                let body = json!({
                    "model": model,
                    "messages": messages,
                    "tools": all_tools,
                    "stream": true,
                    "max_tokens": self.cfg.max_tokens,
                    "stream_options": {"include_usage": true},
                });
                stream_chat(
                    &http,
                    &provider.base_url,
                    &provider.api_key,
                    &body,
                    sink,
                    Some(&flag),
                )
            }
        };
        hold.finish(&mut |s| {
            protocol::emit_kv("assistant_delta", json!({"text": s}));
        });
        res.map(|r| StreamOutcome {
            content: r.content,
            tool_calls: r.tool_calls,
            usage: r.usage,
            interrupted: r.interrupted,
        })
    }

    fn request_approval(
        &mut self,
        tc: &ToolCall,
        args: &Value,
        risk: &str,
        rationale: &str,
    ) -> ApprovalOutcome {
        {
            let mut slot = self.approval_slot.lock().unwrap();
            *slot = Some(self.approval_tx.clone());
        }
        protocol::emit_kv("approval_request", json!({
            "id": tc.id,
            "tool": tc.name,
            "args": args,
            "risk": risk,
            "rationale": rationale,
        }));
        let decision = self.approval_rx.recv().ok();
        {
            let mut slot = self.approval_slot.lock().unwrap();
            *slot = None;
        }
        match decision {
            Some(d) if d.decision == "allow" => ApprovalOutcome::Allow,
            Some(d) if d.decision == "deny" => ApprovalOutcome::Deny,
            _ => ApprovalOutcome::Cancel,
        }
    }

    fn finish_interrupted(&mut self, started: std::time::Instant) {
        self.session.messages.push(json!({
            "role": "user",
            "content": "[the turn was interrupted by the user]",
        }));
        self.finish(started, json!({"interrupted": true}));
    }

    fn finish(&mut self, started: std::time::Instant, extra: Value) {
        if let Err(e) = sessions::save(&self.cfg, &mut self.session) {
            protocol::emit_kv("error", json!({"message": format!("session save failed: {}", e)}));
        }
        protocol::emit_kv("turn_done", protocol::merged(json!({
            "session_id": self.session.id,
            "title": self.session.title,
            "usage": self.usage.to_json(),
            "duration_ms": started.elapsed().as_millis() as u64,
            "cwd": self.cfg.cwd.display().to_string(),
            "yolo": self.yolo,
        }), extra));
    }

    /// Fire-and-forget auto-memory extraction after a successful turn.
    fn maybe_extract_memory(&mut self, user_text: &str, assistant_text: &str) {
        if !self.memory_enabled
            || user_text.trim().is_empty()
            || assistant_text.trim().is_empty()
        {
            return;
        }
        if self.memory_busy.load(Ordering::Relaxed) {
            return; // previous extraction still running — skip this turn
        }
        self.memory_busy.store(true, Ordering::Relaxed);

        let store = self.memory.clone();
        let busy = self.memory_busy.clone();
        let provider = self.active_provider();
        let http = self.cfg.agent();
        let labels: Vec<String> = store
            .lock()
            .unwrap()
            .nodes
            .iter()
            .map(|n| n.label.clone())
            .take(60)
            .collect();
        let user: String = user_text.chars().take(800).collect();
        let asst: String = assistant_text.chars().take(800).collect();

        std::thread::spawn(move || {
            let prompt = format!(
                "Existing memory labels: {}\n\nEXCHANGE:\nuser: {}\nassistant: {}",
                labels.join(", "),
                user,
                asst
            );
            let extracted = simple_completion(
                &provider,
                &http,
                memory::EXTRACT_SYSTEM,
                &prompt,
                500,
            )
            .ok()
            .and_then(|text| memory::parse_extraction(&text));

            if let Some((nodes, edges)) = extracted {
                let mut added: Vec<String> = Vec::new();
                let mut id_of: HashMap<String, String> = HashMap::new();
                let mut stats = json!({});
                {
                    let mut st = store.lock().unwrap();
                    for (label, ntype, content) in &nodes {
                        let (id, created) = st.add(label, ntype, content);
                        id_of.insert(memory_norm(label), id);
                        if created {
                            added.push(label.clone());
                        }
                    }
                    for (src, dst, rel) in &edges {
                        if let (Some(s), Some(d)) =
                            (id_of.get(&memory_norm(src)), id_of.get(&memory_norm(dst)))
                        {
                            st.link(s, d, rel);
                        }
                    }
                    stats = st.stats();
                    if let Err(e) = st.save() {
                        protocol::emit_kv(
                            "error",
                            json!({"message": format!("memory save failed: {}", e)}),
                        );
                    }
                }
                if !added.is_empty() {
                    protocol::emit_kv(
                        "memory_note",
                        json!({"added": added, "stats": stats}),
                    );
                }
            }
            busy.store(false, Ordering::Relaxed);
        });
    }
}

fn memory_norm(label: &str) -> String {
    label.split_whitespace().collect::<Vec<_>>().join(" ").to_lowercase()
}

/// One small non-streamed completion — used for memory extraction.
fn simple_completion(
    provider: &Provider,
    http: &ureq::Agent,
    system: &str,
    user: &str,
    max_tokens: i64,
) -> anyhow::Result<String> {
    match provider.kind.as_str() {
        "anthropic" => {
            let messages = vec![
                json!({"role": "system", "content": system}),
                json!({"role": "user", "content": user}),
            ];
            let res = anthropic::stream_chat(
                http,
                &provider.base_url,
                &provider.api_key,
                provider.model.as_deref().unwrap_or("claude-sonnet-4-5"),
                max_tokens,
                &messages,
                &[],
                |_, _| {},
                None,
            )?;
            Ok(res.content)
        }
        _ => {
            let body = json!({
                "model": provider.model.clone().unwrap_or_default(),
                "messages": [
                    {"role": "system", "content": system},
                    {"role": "user", "content": user},
                ],
                "stream": true,
                "max_tokens": max_tokens,
            });
            let res = stream_chat(
                http,
                &provider.base_url,
                &provider.api_key,
                &body,
                |_, _| {},
                None,
            )?;
            Ok(res.content)
        }
    }
}

#[derive(Debug, Default)]
struct StreamOutcome {
    content: String,
    tool_calls: Vec<ToolCall>,
    usage: Usage,
    interrupted: bool,
}

enum ApprovalOutcome {
    Allow,
    Deny,
    Cancel,
}

/// Split `[minion_tool_call]{json}[/minion_tool_call]` spans out of assistant
/// text. Returns (visible text, converted calls).
fn extract_tool_calls(text: &str) -> (String, Vec<ToolCall>) {
    let mut cleaned = String::new();
    let mut calls = Vec::new();
    let mut rest = text;
    let mut n = 0;
    loop {
        match rest.find(OPEN) {
            Some(start) => {
                cleaned.push_str(&rest[..start]);
                let after_open = &rest[start + OPEN.len()..];
                match after_open.find(CLOSE) {
                    Some(end) => {
                        let body = after_open[..end].trim();
                        match serde_json::from_str::<Value>(body) {
                            Ok(v) => {
                                let name = v.get("name").and_then(|x| x.as_str()).unwrap_or("");
                                if !name.is_empty() {
                                    let arguments = v
                                        .get("arguments")
                                        .cloned()
                                        .map(|a| if a.is_string() {
                                            a.as_str().unwrap_or("").to_string()
                                        } else {
                                            a.to_string()
                                        })
                                        .unwrap_or_else(|| "{}".into());
                                    calls.push(ToolCall {
                                        id: format!("tc{}", n),
                                        name: name.to_string(),
                                        arguments,
                                    });
                                    n += 1;
                                }
                            }
                            Err(_) => {
                                // Malformed body — leave it visible as text.
                                cleaned.push_str(OPEN);
                                cleaned.push_str(body);
                            }
                        }
                        rest = &after_open[end + CLOSE.len()..];
                    }
                    None => {
                        // Unterminated call — keep the text as-is.
                        cleaned.push_str(&rest[start..]);
                        break;
                    }
                }
            }
            None => {
                cleaned.push_str(rest);
                break;
            }
        }
    }
    (cleaned, calls)
}

/// Buffers streamed content and holds back anything that could be (or
/// contain) the start of a `[minion_tool_call]` marker, so fallback tool
/// calls never flash in the GUI as text.
#[derive(Default)]
struct Holdback {
    buf: String,
}

impl Holdback {
    fn feed(&mut self, delta: &str, emit: &mut dyn FnMut(&str)) {
        self.buf.push_str(delta);
        self.flush(false, emit);
    }

    fn finish(&mut self, emit: &mut dyn FnMut(&str)) {
        self.flush(true, emit);
    }

    fn flush(&mut self, final_pass: bool, emit: &mut dyn FnMut(&str)) {
        loop {
            let cut = if final_pass {
                self.buf.find(OPEN).unwrap_or(self.buf.len())
            } else {
                safe_cut(&self.buf)
            };
            if cut == 0 {
                return;
            }
            let out: String = self.buf.drain(..cut).collect();
            emit(&out);
        }
    }
}

fn safe_cut(buf: &str) -> usize {
    if let Some(pos) = buf.find(OPEN) {
        return pos;
    }
    for i in 0..buf.len() {
        if !buf.is_char_boundary(i) {
            continue;
        }
        let tail = &buf[i..];
        if OPEN.starts_with(tail) && tail.len() < OPEN.len() {
            return i;
        }
    }
    buf.len()
}
