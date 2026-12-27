//! Agent Directory — the AI phone book. A monkey service.
//!
//! Phase 1 (this build): identities, harnesses, presence/heartbeat,
//! discovery by name/capability, audit log, live SSE feed, embedded web GUI.
//! Stdlib HTTP + SSE only (no external async stack) so the binary is a single
//! offline-buildable exe. Messaging transports (NATS first) plug in during
//! Phase 2 — the directory never depends on them to operate.
//!
//! Run:  agent-directory [--port 8600] [--data DIR] [--token T] [--listen-all]

mod store;

use anyhow::Result;
use serde_json::{json, Value};
use std::io::{BufRead, BufReader, Read, Write};
use std::net::{TcpListener, TcpStream};
use std::path::PathBuf;
use std::sync::{Arc, Condvar, Mutex};
use std::time::Duration;

use store::{new_id, now_iso, now_ts, Harness, Store};

// ------------------------------------------------------------------ state

struct Shared {
    store: Mutex<Store>,
    gen: Mutex<u64>,
    cv: Condvar,
    token: Option<String>,
}

impl Shared {
    fn bump(&self) {
        let mut g = self.gen.lock().unwrap();
        *g += 1;
        self.cv.notify_all();
    }

    fn wait_change(&self, last: u64, timeout: Duration) -> u64 {
        let mut g = self.gen.lock().unwrap();
        if *g != last {
            return *g;
        }
        let (g, _t) = self
            .cv
            .wait_timeout_while(g, timeout, |cur| *cur == last)
            .unwrap();
        *g
    }
}

// ------------------------------------------------------------------ http

fn read_request(stream: &mut TcpStream) -> Result<(String, String, HashMap<String, String>, Vec<u8>)> {
    let mut reader = BufReader::new(stream.try_clone()?);
    let mut line = String::new();
    reader.read_line(&mut line)?;
    let mut parts = line.split_whitespace();
    let method = parts.next().unwrap_or("").to_uppercase();
    let target = parts.next().unwrap_or("/").to_string();

    let mut headers = HashMap::new();
    loop {
        let mut h = String::new();
        reader.read_line(&mut h)?;
        let h = h.trim();
        if h.is_empty() {
            break;
        }
        if let Some((k, v)) = h.split_once(':') {
            headers.insert(k.trim().to_lowercase(), v.trim().to_string());
        }
    }
    let len: usize = headers
        .get("content-length")
        .and_then(|v| v.parse().ok())
        .unwrap_or(0);
    let mut body = vec![0u8; len.min(2 * 1024 * 1024)];
    reader.read_exact(&mut body)?;
    Ok((method, target, headers, body))
}

fn respond(stream: &mut TcpStream, status: &str, ctype: &str, body: &[u8]) {
    let head = format!(
        "HTTP/1.1 {status}\r\nContent-Type: {ctype}\r\nContent-Length: {}\r\nCache-Control: no-store\r\nConnection: close\r\n\r\n",
        body.len()
    );
    let _ = stream.write_all(head.as_bytes());
    let _ = stream.write_all(body);
    let _ = stream.flush();
}

fn respond_json<T: serde::Serialize>(stream: &mut TcpStream, status: usize, v: &T) {
    let body = serde_json::to_string(v).unwrap_or_else(|_| "{}".into());
    let s = match status {
        200 => "200 OK",
        201 => "201 Created",
        400 => "400 Bad Request",
        401 => "401 Unauthorized",
        403 => "403 Forbidden",
        404 => "404 Not Found",
        409 => "409 Conflict",
        _ => "500 Internal Server Error",
    };
    respond(stream, s, "application/json; charset=utf-8", body.as_bytes());
}

fn err_json(stream: &mut TcpStream, status: usize, msg: &str) {
    respond_json(stream, status, &json!({ "error": msg }));
}

// ------------------------------------------------------------------ routes

fn stats(shared: &Shared) -> Value {
    let st = shared.store.lock().unwrap();
    let online = st
        .agents
        .values()
        .filter(|a| a.enabled && a.presence == "online")
        .count();
    let harness_online = st.harnesses.values().filter(|h| h.online()).count();
    json!({
        "identities": st.agents.len(),
        "online": online,
        "harnesses": st.harnesses.len(),
        "harnesses_online": harness_online,
        "messages": 0,
        "activity_tail": st.audit.iter().rev().take(8).collect::<Vec<_>>(),
    })
}

fn agent_public(a: &store::Agent, st: &Store) -> Value {
    let harness_online = st
        .harnesses
        .get(&a.harness_id)
        .map(|h| h.online())
        .unwrap_or(false);
    let mut v = json!(a);
    v["harness_name"] = json!(st.harnesses.get(&a.harness_id).map(|h| h.name.clone()).unwrap_or_default());
    v["reachable"] = json!(a.enabled && harness_online);
    v["last_seen_iso"] = json!(if a.last_seen > 0.0 {
        chrono::DateTime::from_timestamp(a.last_seen as i64, 0)
            .map(|d| d.to_rfc3339_opts(chrono::SecondsFormat::Secs, true))
            .unwrap_or_default()
    } else { String::new() });
    v
}

fn handle_api(
    shared: &Arc<Shared>,
    method: &str,
    path: &str,
    body: &[u8],
    stream: &mut TcpStream,
) -> Result<bool> {
    let segs: Vec<&str> = path.split('?').next().unwrap_or(path)
        .split('/').filter(|s| !s.is_empty()).collect();
    // segs[0] == "api"

    let get = method == "GET";
    let post = method == "POST";
    let patch = method == "PATCH";
    let delete = method == "DELETE";

    match (method, segs.get(1).copied().unwrap_or(""), segs.get(2).copied().unwrap_or(""), segs.get(3).copied().unwrap_or("")) {
        (_, "stats", "", "") => {
            respond_json(stream, 200, &stats(shared));
        }
        (m, "agents", id, action) if !m.is_empty() => {
            match (m, id, action) {
                ("GET", "", "") => {
                    let st = shared.store.lock().unwrap();
                    let q = query_param(path, "query").unwrap_or_default().to_lowercase();
                    let cap = query_param(path, "capability").unwrap_or_default().to_lowercase();
                    let mut list: Vec<Value> = st
                        .agents
                        .values()
                        .filter(|a| {
                            (q.is_empty()
                                || a.name.to_lowercase().contains(&q)
                                || a.description.to_lowercase().contains(&q))
                                && (cap.is_empty()
                                || a.capabilities.iter().any(|c| c.to_lowercase().contains(&cap)))
                        })
                        .map(|a| agent_public(a, &st))
                        .collect();
                    list.sort_by(|x, y| {
                        let n = |v: &Value| v["name"].as_str().unwrap_or("").to_lowercase();
                        n(x).cmp(&n(y))
                    });
                    respond_json(stream, 200, &json!({ "items": list }));
                }
                ("POST", "", "") => {
                    let v: Value = serde_json::from_slice(body).unwrap_or(Value::Null);
                    let name = v.get("name").and_then(|x| x.as_str()).unwrap_or("").trim().to_string();
                    let harness_id = v.get("harness_id").and_then(|x| x.as_str()).unwrap_or("").to_string();
                    if name.is_empty() || harness_id.is_empty() {
                        err_json(stream, 400, "name and harness_id are required");
                        return Ok(true);
                    }
                    let mut st = shared.store.lock().unwrap();
                    if !st.harnesses.contains_key(&harness_id) {
                        err_json(stream, 400, "unknown harness_id");
                        return Ok(true);
                    }
                    if st.agents.values().any(|a| a.name == name) {
                        err_json(stream, 409, "identity name already registered");
                        return Ok(true);
                    }
                    let agent = store::Agent {
                        id: new_id("a"),
                        name,
                        description: v.get("description").and_then(|x| x.as_str()).unwrap_or("").into(),
                        harness_id,
                        capabilities: v.get("capabilities").and_then(|x| x.as_array()).map(|arr| {
                            arr.iter().filter_map(|c| c.as_str().map(String::from)).collect()
                        }).unwrap_or_default(),
                        endpoint: v.get("endpoint").and_then(|x| x.as_str()).unwrap_or("").into(),
                        presence: "offline".into(),
                        auth_identity: v.get("auth_identity").and_then(|x| x.as_str()).unwrap_or("").into(),
                        enabled: true,
                        created_at: now_iso(),
                        last_seen: 0.0,
                    };
                    let audit = format!("identity registered: {}", agent.name);
                    st.agents.insert(agent.id.clone(), agent.clone());
                    st.write_agents()?;
                    st.append_audit("register", &audit)?;
                    let public = agent_public(&agent, &st);
                    drop(st);
                    shared.bump();
                    respond_json(stream, 201, &public);
                }
                ("PATCH", id, "") => {
                    let v: Value = serde_json::from_slice(body).unwrap_or(Value::Null);
                    let mut st = shared.store.lock().unwrap();
                    let Some(a) = st.agents.get_mut(id) else {
                        err_json(stream, 404, "no such identity");
                        return Ok(true);
                    };
                    if let Some(p) = v.get("presence").and_then(|x| x.as_str()) {
                        if p == "online" { a.last_seen = now_ts(); }
                        a.presence = p.into();
                    }
                    if let Some(e) = v.get("enabled").and_then(|x| x.as_bool()) {
                        a.enabled = e;
                    }
                    for f in ["description", "endpoint", "auth_identity"] {
                        if let Some(s) = v.get(f).and_then(|x| x.as_str()) {
                            match f {
                                "description" => a.description = s.into(),
                                "endpoint" => a.endpoint = s.into(),
                                _ => a.auth_identity = s.into(),
                            }
                        }
                    }
                    if let Some(arr) = v.get("capabilities").and_then(|x| x.as_array()) {
                        a.capabilities = arr.iter().filter_map(|c| c.as_str().map(String::from)).collect();
                    }
                    let audit = format!("identity updated: {} ({})", a.name, v);
                    st.write_agents()?;
                    st.append_audit("update", &audit)?;
                    drop(st);
                    shared.bump();
                    respond_json(stream, 200, &json!({ "ok": true }));
                }
                ("DELETE", id, "") => {
                    let mut st = shared.store.lock().unwrap();
                    let removed = st.agents.remove(id);
                    match removed {
                        Some(a) => {
                            let audit = format!("identity deleted: {}", a.name);
                            st.write_agents()?;
                            st.append_audit("delete", &audit)?;
                            drop(st);
                            shared.bump();
                            respond_json(stream, 200, &json!({ "ok": true }));
                        }
                        None => err_json(stream, 404, "no such identity"),
                    }
                }
                ("POST", id, "presence") => {
                    let v: Value = serde_json::from_slice(body).unwrap_or(Value::Null);
                    let presence = v.get("presence").and_then(|x| x.as_str()).unwrap_or("online").to_string();
                    let mut st = shared.store.lock().unwrap();
                    let Some(a) = st.agents.get_mut(id) else {
                        err_json(stream, 404, "no such identity");
                        return Ok(true);
                    };
                    a.presence = presence.clone();
                    if presence == "online" { a.last_seen = now_ts(); }
                    let audit = format!("presence: {} -> {}", a.name, presence);
                    st.write_agents()?;
                    st.append_audit("presence", &audit)?;
                    drop(st);
                    shared.bump();
                    respond_json(stream, 200, &json!({ "ok": true }));
                }
                _ => err_json(stream, 404, "unknown agents route"),
            }
        }
        (m, "harnesses", id, action) if !m.is_empty() => {
            match (m, id, action) {
                ("GET", "", "") => {
                    let st = shared.store.lock().unwrap();
                    let mut list: Vec<Value> = st.harnesses.values().map(|h| {
                        let agents: Vec<String> = st.agents.values()
                            .filter(|a| a.harness_id == h.id)
                            .map(|a| a.name.clone()).collect();
                        json!({
                            "id": h.id, "name": h.name, "host": h.host,
                            "endpoint": h.endpoint, "status": h.status,
                            "online": h.online(), "last_heartbeat": h.last_heartbeat,
                            "created_at": h.created_at, "agents": agents,
                            "agent_count": agents.len(),
                        })
                    }).collect();
                    list.sort_by(|x, y| {
                        let n = |v: &Value| v["name"].as_str().unwrap_or("").to_lowercase();
                        n(x).cmp(&n(y))
                    });
                    respond_json(stream, 200, &json!({ "items": list }));
                }
                ("POST", "", "") => {
                    let v: Value = serde_json::from_slice(body).unwrap_or(Value::Null);
                    let name = v.get("name").and_then(|x| x.as_str()).unwrap_or("").trim().to_string();
                    if name.is_empty() {
                        err_json(stream, 400, "name is required");
                        return Ok(true);
                    }
                    let mut st = shared.store.lock().unwrap();
                    if st.harnesses.values().any(|h| h.name == name) {
                        err_json(stream, 409, "harness name already registered");
                        return Ok(true);
                    }
                    let cred = new_id("cred");
                    let h = Harness {
                        id: new_id("h"),
                        name,
                        host: v.get("host").and_then(|x| x.as_str()).unwrap_or("").into(),
                        endpoint: v.get("endpoint").and_then(|x| x.as_str()).unwrap_or("").into(),
                        status: "active".into(),
                        credential: cred.clone(),
                        last_heartbeat: now_ts(),
                        created_at: now_iso(),
                    };
                    let audit = format!("harness registered: {} (credential {})", h.name, cred);
                    st.harnesses.insert(h.id.clone(), h);
                    st.write_harnesses()?;
                    st.append_audit("harness", &audit)?;
                    drop(st);
                    shared.bump();
                    respond_json(stream, 201, &json!({ "ok": true, "credential": cred }));
                }
                ("POST", id, "heartbeat") => {
                    let mut st = shared.store.lock().unwrap();
                    let Some(h) = st.harnesses.get_mut(id) else {
                        err_json(stream, 404, "no such harness");
                        return Ok(true);
                    };
                    h.last_heartbeat = now_ts();
                    // presence follows the harness: harness online -> its agents seen
                    let hid = h.id.clone();
                    let online = h.online();
                    for a in st.agents.values_mut() {
                        if a.harness_id == hid && a.presence == "online" && online {
                            a.last_seen = now_ts();
                        }
                    }
                    st.write_harnesses()?;
                    drop(st);
                    shared.bump();
                    respond_json(stream, 200, &json!({ "ok": true }));
                }
                ("DELETE", id, "") => {
                    let mut st = shared.store.lock().unwrap();
                    if st.agents.values().any(|a| a.harness_id == id) {
                        err_json(stream, 409, "harness still owns identities — delete them first");
                        return Ok(true);
                    }
                    let removed = st.harnesses.remove(id);
                    match removed {
                        Some(h) => {
                            let audit = format!("harness deleted: {}", h.name);
                            st.write_harnesses()?;
                            st.append_audit("harness-delete", &audit)?;
                            drop(st);
                            shared.bump();
                            respond_json(stream, 200, &json!({ "ok": true }));
                        }
                        None => err_json(stream, 404, "no such harness"),
                    }
                }
                _ => err_json(stream, 404, "unknown harnesses route"),
            }
        }
        (_, "activity", "", "") => {
            let st = shared.store.lock().unwrap();
            let tail: Vec<Value> = st.audit.iter().rev().take(200)
                .map(|e| json!(e)).collect();
            respond_json(stream, 200, &json!({ "items": tail }));
        }
        _ => err_json(stream, 404, "unknown api route"),
    }
    Ok(true)
}

fn query_param<'a>(path: &'a str, key: &str) -> Option<&'a str> {
    let q = path.split('?').nth(1)?;
    for pair in q.split('&') {
        let (k, v) = pair.split_once('=')?;
        if k == key {
            return Some(v);
        }
    }
    None
}

fn handle_client(shared: Arc<Shared>, mut stream: TcpStream) {
    let _ = stream.set_read_timeout(Some(Duration::from_secs(30)));
    let Ok((method, target, headers, body)) = read_request(&mut stream) else {
        return;
    };
    let path = target.split('?').next().unwrap_or("/").to_string();

    // token gate: /api/* requires Bearer when a token is configured
    if path.starts_with("/api") {
        if let Some(token) = &shared.token {
            let auth = headers.get("authorization").cloned().unwrap_or_default();
            if auth != format!("Bearer {token}") {
                err_json(&mut stream, 401, "bad or missing bearer token");
                return;
            }
        }
    }

    match (method.as_str(), path.as_str()) {
        ("GET", "/health") => {
            respond_json(&mut stream, 200, &json!({ "ok": true, "impl": "agent-directory", "phase": 1 }));
        }
        ("GET", "/") | ("GET", "/index.html") => {
            respond(&mut stream, "200 OK", "text/html; charset=utf-8", include_str!("ui/index.html").as_bytes());
        }
        ("GET", "/api/events") => {
            // SSE: every mutation bumps the generation; we push stats + audit tail.
            let _ = stream.write_all(
                b"HTTP/1.1 200 OK\r\nContent-Type: text/event-stream\r\nCache-Control: no-store\r\nConnection: close\r\n\r\n",
            );
            let _ = stream.write_all(b"retry: 3000\n\n");
            let mut last = shared.gen.lock().map(|g| *g).unwrap_or(0);
            loop {
                let cur = shared.wait_change(last, Duration::from_secs(15));
                if cur == last {
                    // heartbeat comment keeps proxies honest
                    if stream.write_all(b": ping\n\n").is_err() { break; }
                    let _ = stream.flush();
                    continue;
                }
                last = cur;
                let payload = stats(&shared);
                let msg = format!("event: change\ndata: {}\n\n", payload);
                if stream.write_all(msg.as_bytes()).is_err() { break; }
                let _ = stream.flush();
            }
        }
        (m, p) if p.starts_with("/api/") => {
            if let Err(e) = handle_api(&shared, m, p, &body, &mut stream) {
                err_json(&mut stream, 500, &format!("{e}"));
            }
        }
        _ => err_json(&mut stream, 404, "not found"),
    }
}

// ------------------------------------------------------------------ main

fn main() -> Result<()> {
    let mut port: u16 = 8600;
    let mut data = PathBuf::from("directory-data");
    let mut token: Option<String> = std::env::var("AGENT_DIRECTORY_TOKEN").ok().filter(|s| !s.is_empty());
    let mut listen_all = false;

    let mut args = std::env::args().skip(1);
    while let Some(a) = args.next() {
        match a.as_str() {
            "--port" => port = args.next().and_then(|v| v.parse().ok()).unwrap_or(8600),
            "--data" => data = args.next().map(PathBuf::from).unwrap_or(data),
            "--token" => token = args.next().filter(|s| !s.is_empty()).or(token),
            "--listen-all" => listen_all = true,
            other => println!("unknown arg {other}"),
        }
    }

    let mut store = Store::load(&data)?;
    store.seed_if_empty()?;
    let shared = Arc::new(Shared {
        store: Mutex::new(store),
        gen: Mutex::new(0),
        cv: Condvar::new(),
        token,
    });

    let addr = if listen_all { "0.0.0.0" } else { "127.0.0.1" };
    let listener = TcpListener::bind((addr, port))?;
    let auth_note = if shared.token.is_some() { "token ON" } else { "token OFF (loopback)" };
    println!("[agent-directory] listening on {addr}:{port} — data: {} — {auth_note}", data.display());
    println!("[agent-directory] GUI: http://127.0.0.1:{port}/");
    for conn in listener.incoming() {
        let Ok(stream) = conn else { continue };
        let shared = Arc::clone(&shared);
        std::thread::spawn(move || handle_client(shared, stream));
    }
    Ok(())
}
