//! minion-rs entry point: flags → config → stdio JSON protocol loop.
//!
//! The tkinter GUI spawns this binary and speaks line-delimited JSON:
//!   GUI → engine: {"type": "user_msg"|"new_session"|"load_session"|...}
//!   engine → GUI: hello / assistant_delta / tool_call / tool_result /
//!            approval_request / turn_done / sessions_list / error / ...

mod agent;
mod anthropic;
mod config;
mod mcp;
mod memory;
mod openai;
mod protocol;
mod providers;
mod sessions;
mod tools;

use agent::Agent;
use protocol::emit_kv;
use serde_json::{json, Value};
use std::io::BufRead;
use std::sync::mpsc::Sender;
use std::sync::{Arc, Mutex};

fn main() {
    parse_flags_into_env();
    let cfg = match config::Config::load() {
        Ok(c) => c,
        Err(e) => {
            emit_kv("error", json!({"message": format!("config: {}", e)}));
            return;
        }
    };

    // Working directory override (GUI passes its chosen project folder).
    if let Ok(dir) = std::env::var("MINION_CWD") {
        if !dir.is_empty() {
            let _ = std::env::set_current_dir(&dir);
        }
    }
    let mut cfg = cfg;
    cfg.cwd = std::env::current_dir().unwrap_or_else(|_| cfg.cwd.clone());
    if cfg.yolo {
        cfg.yolo = true;
    }

    // Current session: --resume <target> resumes, otherwise fresh.
    let resume_target = std::env::var("MINION_RESUME").ok().filter(|s| !s.is_empty());
    let session = match resume_target.as_deref() {
        Some(target) => match sessions::resolve_target(&cfg, target)
            .and_then(|id| sessions::load(&cfg, &id))
        {
            Some(s) => s,
            None => {
                emit_kv("error", json!({"message": format!("could not resolve session: {}", target)}));
                sessions::new_session(&cfg, &cfg.model)
            }
        },
        None => sessions::new_session(&cfg, &cfg.model),
    };

    let mut agent = Agent::new(
        cfg.clone(),
        session,
        providers::load(&cfg),
        Arc::new(Mutex::new(memory::MemoryStore::load(&cfg.minion_home))),
        Arc::new(Mutex::new(mcp::Manager::new())),
    );
    sessions::ensure_system_prompt(&mut agent.session, tools::SYSTEM_PROMPT);

    // Lazy model resolution: if the active provider has no model set, ask its
    // endpoint what it serves (first model wins) — never fatal.
    {
        let needs_model = agent
            .active_provider()
            .model
            .as_deref()
            .map(|m| m.is_empty())
            .unwrap_or(true);
        if needs_model {
            let provider = agent.active_provider();
            let http = agent.cfg.agent();
            match providers::list_models(&http, &provider) {
                Ok(models) if !models.is_empty() => {
                    let pick = crate::config::clean_model_id(&models[0]);
                    if let Some(p) = agent
                        .providers
                        .providers
                        .iter_mut()
                        .find(|p| p.name == provider.name)
                    {
                        p.model = Some(pick.clone());
                    }
                }
                _ => emit_kv("error", json!({
                    "message": format!(
                        "provider '{}' has no model set and none could be fetched — set one in settings",
                        provider.name),
                })),
            }
        }
    }

    emit_kv("hello", protocol::merged(config::hello_config(&agent.cfg), json!({
        "sessions": sessions::list(&agent.cfg, 30, None),
        "session": session_summary(&agent),
        "messages": agent.session.messages.iter().cloned().collect::<Vec<_>>(),
        "providers": {
            "active": agent.providers.active.clone(),
            "items": agent.providers.providers.iter()
                .map(|p| p.to_json(true)).collect::<Vec<_>>(),
        },
        "memory": {
            "enabled": agent.memory_enabled,
            "stats": agent.memory.lock().unwrap().stats(),
            "recent": agent.memory.lock().unwrap().recent(12),
        },
    })));

    // Connect MCP servers in the background so the GUI paints immediately.
    let mcp_defs = mcp::load_config(&cfg.minion_home);
    if !mcp_defs.is_empty() {
        let mgr = agent.mcp.clone();
        std::thread::spawn(move || {
            for def in &mcp_defs {
                let status = {
                    let mut m = mgr.lock().unwrap();
                    m.reconnect(def)
                };
                let rows = {
                    let m = mgr.lock().unwrap();
                    m.status_rows(&mcp_defs)
                };
                protocol::emit_kv("mcp_status", json!({"servers": rows, "last": status}));
            }
        });
    }
    if resume_target.is_some() {
        emit_kv("session_loaded", json!({
            "session": session_summary(&agent),
            "messages": agent.session.messages.iter().cloned().collect::<Vec<_>>(),
        }));
    }

    // stdin → main loop channel; approvals/interrupts are handled inline on
    // the reader thread because the main loop may be blocked waiting on them.
    let (tx, rx) = std::sync::mpsc::channel::<Value>();
    let approval_slot = agent.approval_slot();
    let interrupt = agent.interrupt_flag();

    let reader_tx = tx.clone();
    std::thread::spawn(move || {
        let stdin = std::io::stdin();
        for line in stdin.lock().lines() {
            let Ok(line) = line else { break };
            let Ok(v) = serde_json::from_str::<Value>(&line) else {
                continue; // ignore garbage lines rather than dying
            };
            let req_type = v.get("type").and_then(|t| t.as_str()).unwrap_or("");
            match req_type {
                "approve" => {
                    let decision = agent::ApprovalDecision {
                        id: v.get("id").and_then(|i| i.as_str()).unwrap_or("").to_string(),
                        decision: v
                            .get("decision")
                            .and_then(|d| d.as_str())
                            .unwrap_or("cancel")
                            .to_string(),
                    };
                    let mut slot = approval_slot.lock().unwrap();
                    if let Some(sender) = slot.take() {
                        let _ = sender.send(decision);
                    }
                    continue;
                }
                "interrupt" => {
                    use std::sync::atomic::Ordering;
                    interrupt.store(true, Ordering::Relaxed);
                    let mut slot = approval_slot.lock().unwrap();
                    if let Some(sender) = slot.take() {
                        let _ = sender.send(agent::ApprovalDecision {
                            id: String::new(),
                            decision: "cancel".into(),
                        });
                    }
                    continue;
                }
                _ => {}
            }
            if reader_tx.send(v).is_err() {
                break;
            }
        }
        // stdin closed — GUI is gone; exit.
        std::process::exit(0);
    });

    for req in rx {
        let req_type = req.get("type").and_then(|t| t.as_str()).unwrap_or("").to_string();
        match req_type.as_str() {
            "user_msg" => {
                let text = req
                    .get("text")
                    .and_then(|t| t.as_str())
                    .unwrap_or("")
                    .to_string();
                if !text.is_empty() {
                    agent.run_turn(&text);
                }
            }
            "new_session" => {
                agent.session = sessions::new_session(&agent.cfg, &agent.cfg.model);
                sessions::ensure_system_prompt(&mut agent.session, tools::SYSTEM_PROMPT);
                emit_kv("session_loaded", json!({
                    "session": session_summary(&agent),
                    "messages": Vec::<Value>::new(),
                }));
            }
            "load_session" => {
                let target = req
                    .get("target")
                    .and_then(|t| t.as_str())
                    .unwrap_or("")
                    .to_string();
                match sessions::resolve_target(&agent.cfg, &target)
                    .and_then(|id| sessions::load(&agent.cfg, &id))
                {
                    Some(mut s) => {
                        sessions::ensure_system_prompt(&mut s, tools::SYSTEM_PROMPT);
                        agent.session = s;
                        emit_kv("session_loaded", json!({
                            "session": session_summary(&agent),
                            "messages": agent.session.messages.iter().cloned().collect::<Vec<_>>(),
                        }));
                    }
                    None => {
                        emit_kv("error", json!({"message": format!("could not resolve session: {}", target)}));
                    }
                }
            }
            "list_sessions" => {
                let limit = req.get("limit").and_then(|l| l.as_u64()).unwrap_or(30) as usize;
                let query = req.get("query").and_then(|q| q.as_str());
                emit_kv("sessions_list", json!({
                    "items": sessions::list(&agent.cfg, limit, query),
                }));
            }
            "delete_session" => {
                let id = req.get("id").and_then(|i| i.as_str()).unwrap_or("");
                if sessions::delete(&agent.cfg, id) {
                    emit_kv("session_deleted", json!({"id": id}));
                    emit_kv("sessions_list", json!({
                        "items": sessions::list(&agent.cfg, 30, None),
                    }));
                } else {
                    emit_kv("error", json!({"message": format!("could not delete session: {}", id)}));
                }
            }
            "set_yolo" => {
                agent.yolo = req.get("on").and_then(|o| o.as_bool()).unwrap_or(false);
                emit_kv("state", json!({"yolo": agent.yolo}));
            }
            // ---- providers -------------------------------------------------
            "list_providers" => {
                emit_kv("providers_list", json!({
                    "active": agent.providers.active.clone(),
                    "items": agent.providers.providers.iter()
                        .map(|p| p.to_json(true)).collect::<Vec<_>>(),
                }));
            }
            "set_provider" => {
                let name = req.get("name").and_then(|n| n.as_str()).unwrap_or("");
                let model = req.get("model").and_then(|m| m.as_str()).filter(|m| !m.is_empty());
                if agent.providers.set_active(name) {
                    if let Some(m) = model {
                        if let Some(p) = agent.providers.providers.iter_mut().find(|p| p.name == name) {
                            p.model = Some(m.to_string());
                        }
                    }
                    agent.session.model = agent
                        .providers
                        .active_provider()
                        .and_then(|p| p.model.clone());
                    let _ = providers::save(&agent.cfg, &agent.providers);
                    let model_now = agent
                        .providers
                        .active_provider()
                        .and_then(|p| p.model.clone())
                        .unwrap_or_else(|| agent.cfg.model.clone());
                    emit_kv("providers_list", json!({
                        "active": agent.providers.active.clone(),
                        "items": agent.providers.providers.iter()
                            .map(|p| p.to_json(true)).collect::<Vec<_>>(),
                    }));
                    emit_kv("state", json!({"provider": agent.providers.active, "model": model_now}));
                } else {
                    emit_kv("error", json!({"message": format!("unknown provider: {}", name)}));
                }
            }
            "save_provider" => {
                let pv = req.get("provider").cloned().unwrap_or(Value::Null);
                let set_active = req.get("set_active").and_then(|s| s.as_bool()).unwrap_or(true);
                match providers::Provider::from_json(&pv) {
                    Some(mut p) => {
                        // Preserve an existing key when the GUI echoes back a redacted one.
                        if p.api_key.contains('•') {
                            if let Some(existing) =
                                agent.providers.providers.iter().find(|x| x.name == p.name)
                            {
                                p.api_key = existing.api_key.clone();
                            }
                        }
                        if p.base_url.is_empty() {
                            p.base_url = providers::default_base(&p.kind).to_string();
                        }
                        let name = p.name.clone();
                        agent.providers.upsert(p);
                        if set_active {
                            agent.providers.set_active(&name);
                        }
                        match providers::save(&agent.cfg, &agent.providers) {
                            Ok(()) => emit_kv("providers_list", json!({
                                "active": agent.providers.active.clone(),
                                "items": agent.providers.providers.iter()
                                    .map(|p| p.to_json(true)).collect::<Vec<_>>(),
                            })),
                            Err(e) => emit_kv("error", json!({"message": format!("provider save failed: {}", e)})),
                        }
                    }
                    None => emit_kv("error", json!({"message": "provider needs at least a name"})),
                }
            }
            "delete_provider" => {
                let name = req.get("name").and_then(|n| n.as_str()).unwrap_or("");
                agent.providers.delete(name);
                match providers::save(&agent.cfg, &agent.providers) {
                    Ok(()) => emit_kv("providers_list", json!({
                        "active": agent.providers.active.clone(),
                        "items": agent.providers.providers.iter()
                            .map(|p| p.to_json(true)).collect::<Vec<_>>(),
                    })),
                    Err(e) => emit_kv("error", json!({"message": format!("provider save failed: {}", e)})),
                }
            }
            "test_provider" => {
                // test an inline (unsaved) provider payload or a saved name
                let pv = req.get("provider").cloned().unwrap_or(Value::Null);
                let target = providers::Provider::from_json(&pv)
                    .or_else(|| {
                        req.get("name")
                            .and_then(|n| n.as_str())
                            .and_then(|n| agent.providers.providers.iter().find(|p| p.name == n))
                            .cloned()
                    });
                match target {
                    Some(p) => match crate::providers::list_models(&agent.cfg.agent(), &p) {
                        Ok(models) => emit_kv("provider_test", json!({
                            "name": p.name, "ok": true,
                            "message": format!("reachable — {} models", models.len()),
                            "models": models,
                        })),
                        Err(e) => emit_kv("provider_test", json!({
                            "name": p.name, "ok": false, "message": e,
                        })),
                    },
                    None => emit_kv("error", json!({"message": "test_provider needs a provider or name"})),
                }
            }
            "list_models" => {
                let name = req.get("name").and_then(|n| n.as_str()).unwrap_or("");
                match agent
                    .providers
                    .providers
                    .iter()
                    .find(|p| p.name == name)
                    .cloned()
                {
                    Some(p) => match crate::providers::list_models(&agent.cfg.agent(), &p) {
                        Ok(models) => emit_kv("models_list", json!({"name": name, "models": models})),
                        Err(e) => emit_kv("error", json!({"message": e})),
                    },
                    None => emit_kv("error", json!({"message": format!("unknown provider: {}", name)})),
                }
            }
            // ---- MCP -------------------------------------------------------
            "list_mcp" => {
                let defs = mcp::load_config(&agent.cfg.minion_home);
                let rows = agent.mcp.lock().unwrap().status_rows(&defs);
                emit_kv("mcp_list", json!({"servers": rows}));
            }
            "save_mcp" => {
                let sv = req.get("server").cloned().unwrap_or(Value::Null);
                match mcp::McpServerDef::from_json(&sv) {
                    Some(def) => {
                        let mut defs = mcp::load_config(&agent.cfg.minion_home);
                        if let Some(existing) = defs.iter_mut().find(|d| d.name == def.name) {
                            *existing = def.clone();
                        } else {
                            defs.push(def.clone());
                        }
                        let status = {
                            let mut mgr = agent.mcp.lock().unwrap();
                            mgr.reconnect(&def)
                        };
                        match mcp::save_config(&agent.cfg.minion_home, &defs) {
                            Ok(()) => {
                                let rows = agent.mcp.lock().unwrap().status_rows(&defs);
                                emit_kv("mcp_list", json!({"servers": rows, "last": status}));
                            }
                            Err(e) => emit_kv("error", json!({"message": format!("mcp save failed: {}", e)})),
                        }
                    }
                    None => emit_kv("error", json!({"message": "MCP server needs at least a name"})),
                }
            }
            "delete_mcp" => {
                let name = req.get("name").and_then(|n| n.as_str()).unwrap_or("");
                let mut defs = mcp::load_config(&agent.cfg.minion_home);
                defs.retain(|d| d.name != name);
                agent.mcp.lock().unwrap().disconnect(name);
                match mcp::save_config(&agent.cfg.minion_home, &defs) {
                    Ok(()) => {
                        let rows = agent.mcp.lock().unwrap().status_rows(&defs);
                        emit_kv("mcp_list", json!({"servers": rows}));
                    }
                    Err(e) => emit_kv("error", json!({"message": format!("mcp save failed: {}", e)})),
                }
            }
            "set_mcp_enabled" => {
                let name = req.get("name").and_then(|n| n.as_str()).unwrap_or("");
                let on = req.get("on").and_then(|o| o.as_bool()).unwrap_or(true);
                let mut defs = mcp::load_config(&agent.cfg.minion_home);
                if let Some(def) = defs.iter_mut().find(|d| d.name == name) {
                    def.enabled = on;
                }
                let status = {
                    let def = defs.iter().find(|d| d.name == name).cloned();
                    match def {
                        Some(d) => {
                            let mut mgr = agent.mcp.lock().unwrap();
                            mgr.reconnect(&d)
                        }
                        None => json!({"name": name, "ok": false, "error": "not found"}),
                    }
                };
                match mcp::save_config(&agent.cfg.minion_home, &defs) {
                    Ok(()) => {
                        let rows = agent.mcp.lock().unwrap().status_rows(&defs);
                        emit_kv("mcp_list", json!({"servers": rows, "last": status}));
                    }
                    Err(e) => emit_kv("error", json!({"message": format!("mcp save failed: {}", e)})),
                }
            }
            "mcp_tools" => {
                let name = req.get("name").and_then(|n| n.as_str()).unwrap_or("");
                let mgr = agent.mcp.lock().unwrap();
                let items: Vec<Value> = mgr
                    .clients
                    .iter()
                    .filter(|c| name.is_empty() || c.def.name == name)
                    .flat_map(|c| {
                        c.tools.iter().map(|t| {
                            json!({
                                "server": t.server,
                                "name": format!("mcp__{}__{}", t.server, t.name),
                                "description": t.description,
                            })
                        })
                    })
                    .collect();
                emit_kv("mcp_tools_list", json!({"tools": items}));
            }
            // ---- memory ----------------------------------------------------
            "memory_list" => {
                let limit = req.get("limit").and_then(|l| l.as_u64()).unwrap_or(200) as usize;
                let store = agent.memory.lock().unwrap();
                emit_kv("memory_list", json!({
                    "nodes": store.recent(limit),
                    "stats": store.stats(),
                    "enabled": agent.memory_enabled,
                }));
            }
            "memory_search" => {
                let query = req.get("query").and_then(|q| q.as_str()).unwrap_or("");
                let mut store = agent.memory.lock().unwrap();
                let (scored, edges) = store.search(query, 20);
                let nodes: Vec<Value> = scored
                    .iter()
                    .filter_map(|(id, score)| {
                        store.node(id).map(|n| {
                            json!({
                                "id": n.id, "label": n.label, "type": n.ntype,
                                "content": n.content, "score": score,
                                "updated_at": n.updated_at,
                            })
                        })
                    })
                    .collect();
                emit_kv("memory_search", json!({"nodes": nodes, "edges": edges, "query": query}));
            }
            "memory_add" => {
                let label = req.get("label").and_then(|l| l.as_str()).unwrap_or("");
                let ntype = req.get("type").and_then(|t| t.as_str()).unwrap_or("fact");
                let content = req.get("content").and_then(|c| c.as_str()).unwrap_or("");
                if label.is_empty() {
                    emit_kv("error", json!({"message": "memory node needs a label"}));
                } else {
                    let mut store = agent.memory.lock().unwrap();
                    store.add(label, ntype, content);
                    let _ = store.save();
                    emit_kv("memory_list", json!({
                        "nodes": store.recent(200),
                        "stats": store.stats(),
                        "enabled": agent.memory_enabled,
                    }));
                }
            }
            "memory_delete" => {
                let id = req.get("id").and_then(|i| i.as_str()).unwrap_or("");
                let mut store = agent.memory.lock().unwrap();
                store.delete(id);
                let _ = store.save();
                emit_kv("memory_list", json!({
                    "nodes": store.recent(200),
                    "stats": store.stats(),
                    "enabled": agent.memory_enabled,
                }));
            }
            "memory_clear" => {
                let mut store = agent.memory.lock().unwrap();
                store.clear();
                let _ = store.save();
                emit_kv("memory_list", json!({
                    "nodes": Vec::<Value>::new(),
                    "stats": store.stats(),
                    "enabled": agent.memory_enabled,
                }));
            }
            "set_memory" => {
                agent.memory_enabled = req.get("on").and_then(|o| o.as_bool()).unwrap_or(true);
                let stats = agent.memory.lock().unwrap().stats();
                emit_kv("state", json!({"memory_enabled": agent.memory_enabled}));
                emit_kv("memory_list", json!({
                    "nodes": agent.memory.lock().unwrap().recent(12),
                    "stats": stats,
                    "enabled": agent.memory_enabled,
                }));
            }
            "set_cwd" => {
                let path = req.get("path").and_then(|p| p.as_str()).unwrap_or("");
                match agent.set_cwd(path) {
                    Ok(()) => {
                        agent.session.cwd = Some(agent.cfg.cwd.display().to_string());
                        emit_kv("state", json!({"cwd": agent.cfg.cwd.display().to_string()}));
                    }
                    Err(e) => emit_kv("error", json!({"message": format!("could not change directory: {}", e)})),
                }
            }
            "ping" => emit_kv("pong", json!({})),
            other => emit_kv("error", json!({"message": format!("unknown request type: {}", other)})),
        }
    }
}

fn session_summary(agent: &Agent) -> Value {
    json!({
        "id": agent.session.id,
        "short": sessions::short_id(&agent.session.id),
        "title": agent.session.title,
        "updated_at": agent.session.updated_at,
        "model": agent.session.model,
        "cwd": agent.session.cwd,
        "n_messages": agent.session.messages.len(),
    })
}

/// CLI flags set env vars before Config::load so env + flags compose the same
/// way the original treats `--yolo` overriding `MINION_APPROVAL`.
fn parse_flags_into_env() {
    let args: Vec<String> = std::env::args().skip(1).collect();
    let mut i = 0;
    while i < args.len() {
        let arg = args[i].as_str();
        match arg {
            "--yolo" => std::env::set_var("MINION_APPROVAL", "yolo"),
            "--approval" => {
                if let Some(level) = args.get(i + 1) {
                    std::env::set_var("MINION_APPROVAL", level);
                    i += 1;
                }
            }
            "--base-url" => {
                if let Some(v) = args.get(i + 1) {
                    std::env::set_var("MINION_BASE_URL", v);
                    i += 1;
                }
            }
            "--model" => {
                if let Some(v) = args.get(i + 1) {
                    std::env::set_var("MINION_MODEL", v);
                    i += 1;
                }
            }
            "--api-key" => {
                if let Some(v) = args.get(i + 1) {
                    std::env::set_var("MINION_API_KEY", v);
                    i += 1;
                }
            }
            "--resume" => {
                match args.get(i + 1) {
                    Some(v) if !v.starts_with("--") => {
                        std::env::set_var("MINION_RESUME", v);
                        i += 1;
                    }
                    _ => std::env::set_var("MINION_RESUME", "1"), // bare = most recent
                }
            }
            "--cwd" => {
                if let Some(v) = args.get(i + 1) {
                    std::env::set_var("MINION_CWD", v);
                    i += 1;
                }
            }
            "--help" | "-h" => {
                eprintln!("minion-rs — tiny coding agent engine (stdio JSON protocol)");
                eprintln!("flags: --yolo --approval <all|low|medium|high|yolo> --base-url <url> --model <m> --api-key <k> --resume [target] --cwd <dir>");
                eprintln!("env: MINION_BASE_URL MINION_MODEL MINION_API_KEY MINION_HOME MINION_SESSIONS_DIR MINION_MAX_TOKENS ...");
                std::process::exit(0);
            }
            _ => {}
        }
        i += 1;
    }
    let _ = Sender::<String>::send; // silence unused-import warnings if any
}
