//! LEGION Core — Universal AI Collective. made by monkeys. 🐒
//! Phase 1 per ARCHITECTURE.md: identity, directory, presence, discovery,
//! mailspool messaging (default-deny), tasks, environments (data model),
//! permissions, audit, SSE live feed, embedded Control Centre GUI.
//! Stdlib HTTP + SSE — no external runtime. `cargo build --release --offline`.

mod nats;
mod store;

use nats::Bus;

use anyhow::Result;
use serde_json::{json, Value};
use std::collections::HashMap;
use std::io::{BufRead, BufReader, Read, Write};
use std::net::{TcpListener, TcpStream};
use std::path::PathBuf;
use std::sync::{Arc, Condvar, Mutex};
use std::time::Duration;

use store::{new_id, now_iso, now_ts, Harness, Member, Message, Store};

// ------------------------------------------------------------------ shared

struct Shared {
    store: Mutex<Store>,
    gen: Mutex<u64>,
    cv: Condvar,
    admin_token: Option<String>,
    bus: Option<Arc<Bus>>,
}

impl Shared {
    fn bump(&self) {
        let mut g = self.gen.lock().unwrap();
        *g += 1;
        self.cv.notify_all();
    }
    fn wait_change(&self, last: u64, timeout: Duration) -> u64 {
        let g = self.gen.lock().unwrap();
        if *g != last { return *g; }
        let (g, _) = self.cv.wait_timeout_while(g, timeout, |cur| *cur == last).unwrap();
        *g
    }
    fn current_gen(&self) -> u64 { *self.gen.lock().unwrap() }
}

#[derive(Clone, Debug)]
enum Principal { Admin, Harness(String), Member(String) }

/// Bearer admin-token | harness-cred | member-cred. None = unauthenticated.
fn authenticate(shared: &Shared, headers: &HashMap<String, String>) -> Option<Principal> {
    let auth = headers.get("authorization").cloned().unwrap_or_default();
    let cred = auth.strip_prefix("Bearer ").unwrap_or("").trim().to_string();
    if cred.is_empty() { return None; }
    if let Some(t) = &shared.admin_token {
        if &cred == t { return Some(Principal::Admin); }
    }
    let st = shared.store.lock().unwrap();
    // 7.2: stored credentials are sha256(salt + plaintext) — compare hashes
    let cred_hash = store::sha256_hex(format!("{}{}", st.salt, cred).as_bytes());
    if let Some(h) = st.harnesses.values().find(|h| h.credential == cred_hash) {
        return Some(Principal::Harness(h.id.clone()));
    }
    if let Some(m) = st.members.values().find(|m| m.credential == cred_hash && m.admin_status != "revoked") {
        return Some(Principal::Member(m.id.clone()));
    }
    None
}

fn is_admin(p: &Option<Principal>) -> bool {
    matches!(p, Some(Principal::Admin))
}

fn principal_id(p: &Option<Principal>) -> Option<String> {
    match p {
        Some(Principal::Admin) | None => None,
        Some(Principal::Harness(id)) | Some(Principal::Member(id)) => Some(id.clone()),
    }
}

/// Can this principal act for the given member (self, owning harness, admin)?
fn controls_member(st: &Store, p: &Option<Principal>, member_id: &str) -> bool {
    match p {
        Some(Principal::Admin) => true,
        Some(Principal::Member(id)) => id == member_id,
        Some(Principal::Harness(hid)) => st.members.get(member_id).map(|m| &m.harness_id == hid).unwrap_or(false),
        None => false,
    }
}

/// 6.2 knowledge ACL: what this principal may see.
/// Admin sees everything. A member sees "collective" items plus their own
/// "private" and "project:<id>" items (projects are not yet entities —
/// contributed_by ownership is the documented simplification). A harness
/// behaves like its first owned member; with no members it sees only
/// collective items.
fn knowledge_visible(st: &Store, k: &store::KnowledgeItem, p: &Option<Principal>) -> bool {
    if is_admin(p) { return true; }
    let viewer = match p {
        Some(Principal::Member(id)) => Some(id.clone()),
        Some(Principal::Harness(hid)) => st.members.values()
            .find(|m| &m.harness_id == hid).map(|m| m.id.clone()),
        _ => None,
    };
    if k.access == "collective" { return true; }
    matches!(viewer, Some(id) if id == k.contributed_by)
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
        if h.is_empty() { break; }
        if let Some((k, v)) = h.split_once(':') {
            headers.insert(k.trim().to_lowercase(), v.trim().to_string());
        }
    }
    let len: usize = headers.get("content-length").and_then(|v| v.parse().ok()).unwrap_or(0);
    let mut body = vec![0u8; len.min(4 * 1024 * 1024)];
    reader.read_exact(&mut body)?;
    Ok((method, target, headers, body))
}

fn respond(stream: &mut TcpStream, status: &str, ctype: &str, body: &[u8]) {
    let head = format!(
        "HTTP/1.1 {status}\r\nContent-Type: {ctype}\r\nContent-Length: {}\r\nCache-Control: no-store\r\nConnection: close\r\n\r\n",
        body.len());
    let _ = stream.write_all(head.as_bytes());
    let _ = stream.write_all(body);
    let _ = stream.flush();
}

fn respond_json<T: serde::Serialize>(stream: &mut TcpStream, status: usize, v: &T) {
    let body = serde_json::to_string(v).unwrap_or_else(|_| "{}".into());
    let s = match status {
        200 => "200 OK", 201 => "201 Created", 400 => "400 Bad Request",
        401 => "401 Unauthorized", 403 => "403 Forbidden", 404 => "404 Not Found",
        409 => "409 Conflict", 502 => "502 Bad Gateway", _ => "500 Internal Server Error",
    };
    respond(stream, s, "application/json; charset=utf-8", body.as_bytes());
}

fn err_json(stream: &mut TcpStream, status: usize, msg: &str) {
    respond_json(stream, status, &json!({ "error": msg }));
}

fn query_param(path: &str, key: &str) -> Option<String> {
    let q = path.split('?').nth(1)?;
    for pair in q.split('&') {
        let (k, v) = pair.split_once('=')?;
        if k == key { return Some(v.replace("%20", " ")); }
    }
    None
}

// ------------------------------------------------------------------ stats

fn stats(shared: &Shared) -> Value {
    let st = shared.store.lock().unwrap();
    let online = st.members.values().filter(|m| m.available()).count();
    let mut by_presence: HashMap<String, usize> = HashMap::new();
    for m in st.members.values() {
        *by_presence.entry(m.effective_presence()).or_insert(0) += 1;
    }
    let open_tasks = st.tasks.values().filter(|t| {
        matches!(t.status.as_str(), "open" | "assigned" | "in_progress" | "review")
    }).count();
    json!({
        "members": st.members.len(),
        "online": online,
        "harnesses": st.harnesses.len(),
        "harnesses_online": st.harnesses.values().filter(|h| h.online()).count(),
        "environments": st.environments.values().filter(|e| e.state != "destroyed").count(),
        "tasks_open": open_tasks,
        "tasks_total": st.tasks.len(),
        "messages": st.messages.len(),
        "presence_breakdown": by_presence,
        "activity_tail": st.audit.iter().rev().take(8).collect::<Vec<_>>(),
        "transport": transport_state(shared),
    })
}

fn transport_state(shared: &Shared) -> Value {
    match &shared.bus {
        Some(bus) => json!({
            "impl": "nats", "url": bus.url,
            "connected": bus.connected.load(std::sync::atomic::Ordering::SeqCst),
        }),
        None => json!({ "impl": "mailspool", "connected": true, "note": "no --nats configured" }),
    }
}

// ------------------------------------------------ federation v1 (roadmap 7.3)
//
// Node-to-node SIGNED DIRECTORY EXCHANGE. Each node advertises its member
// directory — names + capabilities + presence ONLY (no credentials, no
// harness ids, no message data ever cross the wire) — as a manifest whose
// body is signed with sha256(LEGION_FED_SECRET + canonical {node,members}).
// The secret lives ONLY in the environment: it is never persisted to disk,
// never hashed into the store, never written to federated.json, and never
// echoed in a response or audit line. No env var = federation off (403).

/// Node identity for manifests: COMPUTERNAME (Windows) → LEGION_NODE_NAME
/// → "legion-node".
fn federation_node_name() -> String {
    for key in ["COMPUTERNAME", "LEGION_NODE_NAME"] {
        if let Ok(v) = std::env::var(key) {
            let v = v.trim().to_string();
            if !v.is_empty() { return v; }
        }
    }
    "legion-node".into()
}

/// The federation secret, read fresh from env on every use. Empty/unset
/// means federation is disabled on this node — the honest off-switch.
fn federation_secret() -> Option<String> {
    std::env::var("LEGION_FED_SECRET").ok()
        .map(|s| s.trim().to_string())
        .filter(|s| !s.is_empty())
}

/// GET /v1/federation/manifest. This is the one unauthenticated /v1 route
/// (node-to-node pulls send no Bearer): the shared-secret signature over the
/// body is the authenticity proof, and the env off-switch gates whether the
/// directory is advertised at all. Advertises every member that is NOT
/// revoked; presence is "administrative" when an admin state is set
/// (suspended/failed — revoked never leaves the node), "available" when the
/// member is online/idle now, else "unavailable".
fn federation_manifest(shared: &Arc<Shared>, stream: &mut TcpStream) -> Result<()> {
    let Some(secret) = federation_secret() else {
        err_json(stream, 403, "federation disabled on this node (no LEGION_FED_SECRET)");
        return Ok(());
    };
    let st = shared.store.lock().unwrap();
    let mut advertised: Vec<&Member> = st.members.values()
        .filter(|m| m.admin_status != "revoked")
        .collect();
    advertised.sort_by(|a, b| a.name.cmp(&b.name)); // deterministic manifests
    let members: Vec<Value> = advertised.iter().map(|m| {
        let presence = if store::ADMIN_STATES.contains(&m.admin_status.as_str()) {
            "administrative"
        } else if m.available() {
            "available"
        } else {
            "unavailable"
        };
        json!({ "id": m.id, "name": m.name, "capabilities": m.capabilities,
                "presence": presence, "member_type": m.member_type })
    }).collect();
    drop(st);
    let node = json!({ "name": federation_node_name(), "impl": "legion-core", "ts": now_iso() });
    // Sign the canonical compact JSON of {node, members} EXACTLY as it is
    // serialized into this response: serialize once, sign that string, then
    // serve that same string with the signature appended.
    let canonical = serde_json::to_string(&json!({ "node": node, "members": members }))?;
    let sig = store::sha256_hex(format!("{secret}{canonical}").as_bytes());
    let mut out: Value = serde_json::from_str(&canonical)?;
    out["sig"] = json!(sig);
    respond_json(stream, 200, &out);
    Ok(())
}

/// Raw stdlib HTTP/1.1 GET for the federation manifest pull (7.3).
/// Honest limits, documented: no TLS, no redirects, and NO chunked
/// transfer-encoding — LEGION nodes always answer with Content-Length
/// (see respond()), which is the only peer this client is contracted to
/// talk to. A chunked answer is refused with an explicit error, never
/// mis-parsed.
fn http_get_manifest(url: &str) -> std::result::Result<Value, String> {
    use std::net::ToSocketAddrs;
    let rest = url.strip_prefix("http://").ok_or("url must be http://host:port")?;
    let (authority, path) = match rest.find('/') {
        Some(i) => (&rest[..i], &rest[i..]),
        None => (rest, "/"),
    };
    if authority.is_empty() { return Err("url has no host".into()); }
    // (bare IPv6 literals are out of scope — rsplit_once(':') would split them)
    let (host, port) = match authority.rsplit_once(':') {
        Some((h, p)) => (h, p.parse::<u16>().map_err(|_| "bad port in url")?),
        None => (authority, 80u16),
    };
    let addrs: Vec<_> = (host, port).to_socket_addrs()
        .map_err(|e| format!("resolve {host} failed: {e}"))?.collect();
    let mut sock = None;
    let mut last_err = "no addresses resolved".to_string();
    for a in &addrs {
        match TcpStream::connect_timeout(a, Duration::from_secs(10)) {
            Ok(s) => { sock = Some(s); break; }
            Err(e) => last_err = format!("connect {a} failed: {e}"),
        }
    }
    let mut stream = sock.ok_or(last_err)?;
    let _ = stream.set_read_timeout(Some(Duration::from_secs(15)));
    let _ = stream.set_write_timeout(Some(Duration::from_secs(15)));
    let req = format!(
        "GET {path} HTTP/1.1\r\nHost: {authority}\r\nUser-Agent: legion-core/0.1 federation-pull\r\nAccept: application/json\r\nConnection: close\r\n\r\n");
    stream.write_all(req.as_bytes()).map_err(|e| format!("send failed: {e}"))?;
    let _ = stream.flush();

    let mut reader = BufReader::new(stream.try_clone().map_err(|e| format!("stream: {e}"))?);
    let mut status_line = String::new();
    reader.read_line(&mut status_line).map_err(|e| format!("read failed: {e}"))?;
    let code: u16 = status_line.split_whitespace().nth(1)
        .and_then(|c| c.parse().ok()).ok_or("malformed HTTP status line")?;
    let mut content_length: Option<usize> = None;
    let mut chunked = false;
    loop {
        let mut h = String::new();
        reader.read_line(&mut h).map_err(|e| format!("read failed: {e}"))?;
        let h = h.trim();
        if h.is_empty() { break; }
        if let Some((k, v)) = h.split_once(':') {
            let k = k.trim().to_lowercase();
            let v = v.trim().to_string();
            if k == "content-length" { content_length = v.parse().ok(); }
            if k == "transfer-encoding" && v.to_lowercase().contains("chunked") { chunked = true; }
        }
    }
    if chunked {
        return Err("remote answered with chunked transfer-encoding — unsupported by the stdlib pull client (legion nodes always answer with Content-Length)".into());
    }
    let mut body: Vec<u8> = Vec::new();
    match content_length {
        // loop-read until Content-Length is satisfied
        Some(len) => {
            while body.len() < len {
                let mut chunk = [0u8; 8192];
                let n = reader.read(&mut chunk).map_err(|e| format!("body read failed: {e}"))?;
                if n == 0 { break; }
                body.extend_from_slice(&chunk[..n]);
            }
            if body.len() < len {
                return Err("connection closed before the full manifest body arrived".into());
            }
            body.truncate(len);
        }
        // no Content-Length: peer signalled the end by closing (Connection: close)
        None => { reader.read_to_end(&mut body).map_err(|e| format!("body read failed: {e}"))?; }
    }
    if code != 200 {
        return Err(format!("remote answered HTTP {code}"));
    }
    serde_json::from_slice(&body).map_err(|e| format!("manifest is not valid JSON: {e}"))
}

// ------------------------------------------------------------------ api

fn handle_api(
    shared: &Arc<Shared>,
    method: &str,
    path: &str,
    headers: &HashMap<String, String>,
    body: &[u8],
    stream: &mut TcpStream,
) -> Result<()> {
    // 7.3: the federation manifest is the one unauthenticated /v1 route —
    // node-to-node pulls send no Bearer credential; the shared-secret
    // signature over the manifest body is the authenticity proof, and a
    // missing LEGION_FED_SECRET is the honest 403 off-switch.
    if method == "GET"
        && path.split('?').next().unwrap_or(path).trim_end_matches('/') == "/v1/federation/manifest"
    {
        return federation_manifest(shared, stream);
    }
    let Some(principal) = authenticate(shared, headers) else {
        err_json(stream, 401, "authentication required (Bearer admin-token / harness-cred / member-cred)");
        return Ok(());
    };
    let principal = Some(principal);
    let segs: Vec<&str> = path.split('?').next().unwrap_or(path)
        .split('/').filter(|s| !s.is_empty()).collect();
    let s1 = segs.get(1).copied().unwrap_or("");
    let s2 = segs.get(2).copied().unwrap_or("");
    let s3 = segs.get(3).copied().unwrap_or("");
    let body_v: Value = serde_json::from_slice(body).unwrap_or(Value::Null);
    let admin = is_admin(&principal);

    match (method, s1, s2, s3) {
        // ---- members ------------------------------------------------------
        ("POST", "members", "register", "") => {
            let name = body_v.get("name").and_then(|x| x.as_str()).unwrap_or("").trim().to_string();
            let harness_id = body_v.get("harness_id").and_then(|x| x.as_str()).unwrap_or("").to_string();
            if name.is_empty() || harness_id.is_empty() {
                err_json(stream, 400, "name and harness_id are required");
                return Ok(());
            }
            let mtype = body_v.get("member_type").and_then(|x| x.as_str()).unwrap_or("native").to_string();
            if !store::MEMBER_TYPES.contains(&mtype.as_str()) {
                err_json(stream, 400, "member_type must be native|external|remote|service");
                return Ok(());
            }
            let allowed = match &principal {
                Some(Principal::Admin) => true,
                Some(Principal::Harness(hid)) => hid == &harness_id,
                _ => false,
            };
            if !allowed {
                err_json(stream, 403, "only the owning harness or the admin may register members here");
                return Ok(());
            }
            let mut st = shared.store.lock().unwrap();
            if !st.harnesses.contains_key(&harness_id) {
                err_json(stream, 400, "unknown harness_id — register the harness first");
                return Ok(());
            }
            if st.members.values().any(|m| m.name == name) {
                err_json(stream, 409, "member name already registered");
                return Ok(());
            }
            let cred = new_id("cred");
            // 7.2: only the hash is stored; the plaintext goes back once below
            let cred_hash = store::sha256_hex(format!("{}{}", st.salt, cred).as_bytes());
            let member = Member {
                id: new_id("m"),
                name: name.clone(),
                description: body_v.get("description").and_then(|x| x.as_str()).unwrap_or("").into(),
                member_type: mtype.clone(),
                harness_id: harness_id.clone(),
                model: body_v.get("model").and_then(|x| x.as_str()).unwrap_or("").into(),
                environment_id: String::new(),
                capabilities: body_v.get("capabilities").and_then(|x| x.as_array()).map(|a|
                    a.iter().filter_map(|c| c.as_str().map(String::from)).collect()).unwrap_or_default(),
                endpoints: body_v.get("endpoints").and_then(|x| x.as_array()).map(|a|
                    a.iter().filter_map(|c| c.as_str().map(String::from)).collect()).unwrap_or_default(),
                presence_self: "registered".into(),
                admin_status: String::new(),
                credential: cred_hash,
                auth_identity: body_v.get("auth_identity").and_then(|x| x.as_str()).unwrap_or("").into(),
                created_at: now_iso(),
                last_heartbeat: 0.0,
            };
            let id = member.id.clone();
            st.members.insert(id.clone(), member);
            // native members get an environment record (data model now; OCI in Phase 3)
            let mut env_json: Option<Value> = None;
            if mtype == "native" {
                let env = store::Environment {
                    id: new_id("e"), member_id: id.clone(), kind: "alpine-oci".into(),
                    state: "created".into(), host: "pending".into(),
                    notes: "provisioned in Phase 3 (rootless OCI / WSL2)".into(), created_at: now_iso(),
                };
                env_json = Some(json!({ "id": env.id.clone(), "state": env.state.clone() }));
                st.environments.insert(env.id.clone(), env);
                if let Some(m) = st.members.get_mut(&id) { m.environment_id = env_json.as_ref().and_then(|e| e["id"].as_str()).unwrap_or("").into(); }
            }
            st.write_members()?;
            st.write_environments()?;
            st.audit("assimilate", &format!("member registered: {name} ({mtype}) under harness {harness_id}"))?;
            drop(st);
            shared.bump();
            // bus: subscribe the new member's inbox subject
            if let Some(bus) = &shared.bus {
                bus.subscribe(&format!("LEGION.v1.member.{id}.inbox"));
            }
            let mut out = json!({ "ok": true, "member_id": id, "credential": cred,
                                  "note": "credential is returned once — store it" });
            if let Some(e) = env_json { out["environment"] = e; }
            respond_json(stream, 201, &out);
        }
        // ---- harness loop: OpenAI-compatible shim (ROADMAP 4.1/4.2) -----------
        // POST /v1/chat/completions  {model: "<member-name>", messages: [...]}
        // turns a chat request into member.query mail to that member and waits
        // for its member.response — any OpenAI client (Monkey!) can now use the
        // collective as a provider. Auth: admin or member bearer (member needs
        // a message grant to the target — default-deny still rules).
        ("POST", "chat", "completions", "") => {
            let Some(principal) = authenticate(shared, headers) else {
                err_json(stream, 401, "authentication required (Bearer admin-token / member-cred)");
                return Ok(());
            };
            let model = body_v.get("model").and_then(|x| x.as_str()).unwrap_or("").to_string();
            if model.is_empty() {
                err_json(stream, 400, "model = target member name required");
                return Ok(());
            }
            let (target_id, allowed) = {
                let st = shared.store.lock().unwrap();
                let target = st.members.values().find(|m| &m.name == &model)
                    .map(|m| m.id.clone());
                let allowed = match (&principal, &target) {
                    (Principal::Admin, _) => true,
                    (_, None) => false,
                    (Principal::Member(mid), Some(tid)) => st.perm_allows(mid, tid, "message"),
                    (Principal::Harness(hid), Some(tid)) => {
                        st.members.get(tid).map(|m| &m.harness_id == hid).unwrap_or(false)
                            || st.members.values().any(|m| &m.harness_id == hid
                                && st.perm_allows(&m.id, tid, "message"))
                    }
                };
                (target, allowed)
            };
            let Some(target_id) = target_id else {
                err_json(stream, 404, &format!("no member named '{model}' — ask the directory"));
                return Ok(());
            };
            if !allowed {
                err_json(stream, 403, "no message grant to that member — default-deny rules the harness loop too");
                return Ok(());
            }
            // sender identity: the member principal itself; a harness speaks as
            // its first owned member; admin speaks as the seed monkey
            let sender_id = {
                let st = shared.store.lock().unwrap();
                match &principal {
                    Principal::Member(id) => Some(id.clone()),
                    Principal::Harness(hid) => st.members.values()
                        .find(|m| &m.harness_id == hid).map(|m| m.id.clone()),
                    Principal::Admin => st.members.values()
                        .find(|m| m.name == "monkey").map(|m| m.id.clone()),
                }
            };
            let Some(sender_id) = sender_id else {
                err_json(stream, 403, "no member identity to speak as — assimilate a member first");
                return Ok(());
            };
            // the last user message is the question; keep the transcript too
            let msgs = body_v.get("messages").and_then(|x| x.as_array()).cloned().unwrap_or_default();
            let question = msgs.iter().rev()
                .find(|m| m.get("role").and_then(|r| r.as_str()) == Some("user"))
                .and_then(|m| m.get("content")).and_then(|c| c.as_str())
                .unwrap_or("").to_string();
            if question.is_empty() {
                err_json(stream, 400, "no user message in messages");
                return Ok(());
            }
            // accept + publish (same flow as /v1/messages)
            let msg = Message {
                message_id: new_id("msg"),
                from: sender_id.clone(),
                to: target_id.clone(),
                mtype: "member.query".into(),
                reply_to: String::new(),
                conversation_id: String::new(),
                timestamp: now_iso(),
                payload: json!({ "text": question, "messages": msgs }),
                metadata: json!({ "via": "openai-shim" }),
                status: "accepted".into(),
                seq: 0,
            };
            let msg_id = {
                let mut st = shared.store.lock().unwrap();
                let mut msg = msg;
                if msg.conversation_id.is_empty() { msg.conversation_id = msg.message_id.clone(); }
                let msg = st.append_message(msg)?;
                let note = format!("harness-loop query {} {} -> {}", msg.message_id, msg.from, msg.to);
                st.audit("message", &note)?;
                if let Some(bus) = &shared.bus {
                    bus.publish(&format!("LEGION.v1.member.{}.inbox", msg.to), &json!(msg).to_string());
                }
                msg.message_id
            };
            shared.bump();
            // wait for the correlated member.response (default 120 s)
            let timeout_s: u64 = query_param(path, "timeout")
                .and_then(|v| v.parse().ok()).unwrap_or(120);
            let deadline = std::time::Instant::now() + std::time::Duration::from_secs(timeout_s);
            let answer = loop {
                {
                    let st = shared.store.lock().unwrap();
                    let hit = st.messages.iter().find(|m| {
                        m.from == target_id && m.to == sender_id
                            && m.mtype == "member.response" && m.reply_to == msg_id
                    });
                    if let Some(m) = hit {
                        break m.payload.get("text").and_then(|t| t.as_str())
                            .unwrap_or("").to_string();
                    }
                }
                if std::time::Instant::now() > deadline {
                    break String::new();
                }
                std::thread::sleep(std::time::Duration::from_millis(250));
            };
            if answer.is_empty() {
                err_json(stream, 504, &format!("member '{model}' did not answer within {timeout_s}s"));
                return Ok(());
            }
            respond_json(stream, 200, &json!({
                "id": msg_id,
                "object": "chat.completion",
                "created": now_ts(),
                "model": model,
                "choices": [{
                    "index": 0,
                    "message": { "role": "assistant", "content": answer },
                    "finish_reason": "stop"
                }],
                "usage": { "prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0 },
                "legion": { "from": sender_id, "to": target_id, "transport": "collective" }
            }));
        }
        ("GET", "members", id, "") => {
            let st = shared.store.lock().unwrap();
            match st.members.get(id) {
                Some(m) => respond_json(stream, 200, &st.member_public(m)),
                None => err_json(stream, 404, "no such member"),
            }
        }
        ("PATCH", "members", id, "") => {
            let mut st = shared.store.lock().unwrap();
            if !controls_member(&st, &principal, id) {
                err_json(stream, 403, "not your member");
                return Ok(());
            }
            let mut rotated_cred: Option<String> = None;
            let salt = st.salt.clone(); // 7.2: hash new credentials at rest
            if st.members.get(id).is_none() {
                err_json(stream, 404, "no such member");
                return Ok(());
            }
            if let Some(m) = st.members.get_mut(id) {
                if let Some(s) = body_v.get("description").and_then(|x| x.as_str()) { m.description = s.into(); }
                if let Some(s) = body_v.get("model").and_then(|x| x.as_str()) { m.model = s.into(); }
                if let Some(s) = body_v.get("auth_identity").and_then(|x| x.as_str()) { m.auth_identity = s.into(); }
                if let Some(arr) = body_v.get("capabilities").and_then(|x| x.as_array()) {
                    m.capabilities = arr.iter().filter_map(|c| c.as_str().map(String::from)).collect();
                }
                if admin {
                    if let Some(s) = body_v.get("admin_status").and_then(|x| x.as_str()) {
                        if !s.is_empty() && !store::ADMIN_STATES.contains(&s) {
                            err_json(stream, 400, "admin_status must be suspended|revoked|failed or empty");
                            return Ok(());
                        }
                        m.admin_status = s.into();
                    }
                    if body_v.get("rotate_credential").and_then(|x| x.as_bool()).unwrap_or(false) {
                        let cred = new_id("cred");
                        m.credential = store::sha256_hex(format!("{salt}{cred}").as_bytes());
                        rotated_cred = Some(cred);
                    }
                }
            }
            let name = st.members.get(id).map(|m| m.name.clone()).unwrap_or_default();
            let note = format!("member patched: {name} ({})", body_v);
            st.write_members()?;
            st.audit("member-update", &note)?;
            drop(st);
            shared.bump();
            let mut out = json!({ "ok": true });
            // rotated credentials are returned exactly once, like registrations
            if let Some(c) = rotated_cred { out["credential"] = json!(c); }
            respond_json(stream, 200, &out);
        }
        ("POST", "members", id, "heartbeat") => {
            let mut st = shared.store.lock().unwrap();
            if !controls_member(&st, &principal, id) {
                err_json(stream, 403, "not your member");
                return Ok(());
            }
            let Some(m) = st.members.get_mut(id) else {
                err_json(stream, 404, "no such member");
                return Ok(());
            };
            if let Some(p) = body_v.get("presence").and_then(|x| x.as_str()) {
                if !store::PRESENCE_SELF.contains(&p) {
                    err_json(stream, 400, "presence must be registered|provisioning|online|busy|idle|unavailable");
                    return Ok(());
                }
                m.presence_self = p.into();
            }
            m.last_heartbeat = now_ts();
            let effective = m.effective_presence();
            let name = m.name.clone();
            drop(m);
            st.write_members()?;
            drop(st);
            shared.bump();
            respond_json(stream, 200, &json!({ "ok": true, "member": name, "presence": effective }));
        }
        ("POST", "members", id, "capabilities") => {
            let mut st = shared.store.lock().unwrap();
            if !controls_member(&st, &principal, id) {
                err_json(stream, 403, "not your member");
                return Ok(());
            }
            let Some(m) = st.members.get_mut(id) else {
                err_json(stream, 404, "no such member");
                return Ok(());
            };
            let caps: Vec<String> = body_v.get("capabilities").and_then(|x| x.as_array()).map(|a|
                a.iter().filter_map(|c| c.as_str().map(String::from)).collect()).unwrap_or_default();
            if caps.is_empty() {
                err_json(stream, 400, "capabilities array required");
                return Ok(());
            }
            let mut added = 0;
            for c in caps {
                if !m.capabilities.contains(&c) { m.capabilities.push(c); added += 1; }
            }
            let note = format!("capabilities advertised: {} (+{added})", m.name);
            drop(m);
            st.write_members()?;
            st.audit("capabilities", &note)?;
            drop(st);
            shared.bump();
            respond_json(stream, 200, &json!({ "ok": true }));
        }
        ("POST", "members", id, mode) if mode == "suspend" || mode == "revive" => {
            if !admin {
                err_json(stream, 403, "admin only");
                return Ok(());
            }
            let mut st = shared.store.lock().unwrap();
            let Some(m) = st.members.get_mut(id) else {
                err_json(stream, 404, "no such member");
                return Ok(());
            };
            m.admin_status = if mode == "suspend" { "suspended".into() } else { String::new() };
            let note = format!("member {}: {} (presence now {})", mode, m.name, m.effective_presence());
            drop(m);
            st.write_members()?;
            st.audit("admin", &note)?;
            drop(st);
            shared.bump();
            respond_json(stream, 200, &json!({ "ok": true }));
        }
        // ---- discovery ----------------------------------------------------
        ("GET", "discovery", "", "") => {
            let st = shared.store.lock().unwrap();
            let cap = query_param(path, "capability").unwrap_or_default().to_lowercase();
            let name_q = query_param(path, "name").unwrap_or_default().to_lowercase();
            let avail = query_param(path, "available").as_deref() == Some("true");
            let mut items: Vec<Value> = st.members.values()
                .filter(|m| m.effective_presence() != "revoked")
                .filter(|m| cap.is_empty()
                    || m.capabilities.iter().any(|c| c.to_lowercase().contains(&cap)))
                .filter(|m| name_q.is_empty() || m.name.to_lowercase().contains(&name_q))
                .filter(|m| !avail || m.available())
                .map(|m| st.member_public(m))
                .collect();
            // 7.3 merged discovery: federated members from pulled manifests
            // are appended, clearly marked "federated": true, and are NOT
            // actionable — mail/task routes resolve ids against the LOCAL
            // directory only, so a federated id cannot be addressed or
            // assigned work (intentional; the directory view is read-only).
            for node in &st.federated {
                for fm in &node.members {
                    if !cap.is_empty()
                        && !fm.capabilities.iter().any(|c| c.to_lowercase().contains(&cap)) { continue; }
                    if !name_q.is_empty() && !fm.name.to_lowercase().contains(&name_q) { continue; }
                    if avail && fm.presence != "available" { continue; }
                    items.push(json!({
                        "id": fm.id, "name": fm.name,
                        "capabilities": fm.capabilities, "presence": fm.presence,
                        "available": fm.presence == "available",
                        "federated": true, "node": node.name, "node_url": node.url,
                    }));
                }
            }
            let count = items.len();
            respond_json(stream, 200, &json!({ "count": count, "items": items }));
        }
        // ---- messages (mailspool transport; NATS adapter in Phase 2) -------
        ("POST", "messages", "", "") => {
            let from = body_v.get("from").and_then(|x| x.as_str()).unwrap_or("").to_string();
            let to = body_v.get("to").and_then(|x| x.as_str()).unwrap_or("").to_string();
            if from.is_empty() || to.is_empty() {
                err_json(stream, 400, "envelope needs from and to");
                return Ok(());
            }
            let sender_ok = match &principal {
                Some(Principal::Admin) => true, // admin may send on behalf (audited)
                Some(Principal::Member(id)) => id == &from,
                Some(Principal::Harness(hid)) => {
                    let st = shared.store.lock().unwrap();
                    st.members.get(&from).map(|m| &m.harness_id == hid).unwrap_or(false)
                }
                None => false,
            };
            if !sender_ok {
                err_json(stream, 403, "envelope.from does not match authenticated identity (no spoofing)");
                return Ok(());
            }
            let mut st = shared.store.lock().unwrap();
            // 5.5: group addressing — to: "group:<id>" fans out to every member
            // the sender is individually permitted to reach (default-deny per pair)
            if let Some(gid) = to.strip_prefix("group:") {
                let Some(g) = st.groups.get(gid).cloned() else {
                    err_json(stream, 404, "group not in directory");
                    return Ok(());
                };
                let mut delivered = Vec::new();
                let mut refused = Vec::new();
                for mid in &g.member_ids {
                    if mid == &from {
                        continue;
                    }
                    let mut msg = Message {
                        message_id: new_id("msg"),
                        from: from.clone(), to: mid.clone(),
                        mtype: body_v.get("type").and_then(|x| x.as_str()).unwrap_or("member.hello").into(),
                        reply_to: body_v.get("reply_to").and_then(|x| x.as_str()).unwrap_or("").into(),
                        conversation_id: String::new(),
                        timestamp: now_iso(),
                        payload: body_v.get("payload").cloned().unwrap_or(json!({})),
                        metadata: json!({ "group": gid, "group_name": g.name }),
                        status: "accepted".into(),
                        seq: 0,
                    };
                    if msg.conversation_id.is_empty() { msg.conversation_id = msg.message_id.clone(); }
                    if !admin && !st.perm_allows(&from, mid, "message") {
                        st.audit("security", &format!("group message DENIED {from} -> {mid} via {gid}"))?;
                        refused.push(mid.clone());
                        continue;
                    }
                    let note = format!("group message {} {} -> {} via {}", msg.message_id, msg.from, msg.to, gid);
                    let msg = st.append_message(msg)?;
                    st.audit("message", &note)?;
                    delivered.push(msg.to.clone());
                    if let Some(bus) = &shared.bus {
                        let subject = format!("LEGION.v1.member.{}.inbox", msg.to);
                        bus.publish(&subject, &json!(msg).to_string());
                    }
                }
                drop(st);
                shared.bump();
                respond_json(stream, 201, &json!({ "ok": true, "group": gid,
                    "group_name": g.name, "delivered": delivered, "refused": refused }));
                return Ok(());
            }
            if !st.members.contains_key(&to) {
                err_json(stream, 404, "recipient not in directory");
                return Ok(());
            }
            if !admin && !st.perm_allows(&from, &to, "message") {
                st.audit("security", &format!("message DENIED {from} -> {to} (default-deny, no rule)"))?;
                drop(st);
                shared.bump();
                err_json(stream, 403, "communication not authorised — ask the administrator for a grant");
                return Ok(());
            }
            let mut msg = Message {
                message_id: body_v.get("message_id").and_then(|x| x.as_str()).map(String::from)
                    .unwrap_or_else(|| new_id("msg")),
                from, to,
                mtype: body_v.get("type").and_then(|x| x.as_str()).unwrap_or("member.hello").into(),
                reply_to: body_v.get("reply_to").and_then(|x| x.as_str()).unwrap_or("").into(),
                conversation_id: String::new(),
                timestamp: now_iso(),
                payload: body_v.get("payload").cloned().unwrap_or(json!({})),
                metadata: body_v.get("metadata").cloned().unwrap_or(json!({})),
                status: "accepted".into(),
                seq: 0,
            };
            if msg.conversation_id.is_empty() { msg.conversation_id = msg.message_id.clone(); }
            // 5.4: approval requests ALSO open a pending Approval row for the
            // admin queue, then delivery continues as normal
            if msg.mtype == "approval.request" {
                let subject_raw = msg.payload.get("text").and_then(|t| t.as_str())
                    .or_else(|| msg.payload.get("subject").and_then(|s| s.as_str()))
                    .unwrap_or("");
                let approval = store::Approval {
                    id: new_id("apr"),
                    from: msg.from.clone(),
                    subject: subject_raw.chars().take(120).collect(),
                    detail: msg.payload.to_string(),
                    status: "pending".into(),
                    created_at: now_iso(),
                    decided_by: String::new(),
                    decided_at: String::new(),
                };
                let anote = format!("approval requested: {} from {} -> {}", approval.id, msg.from, msg.to);
                st.approvals.insert(approval.id.clone(), approval);
                st.write_approvals()?;
                st.audit("approval-requested", &anote)?;
            }
            let note = format!("message {} {} -> {} ({})", msg.message_id, msg.from, msg.to, msg.mtype);
            let msg = st.append_message(msg)?;
            st.audit("message", &note)?;
            drop(st);
            shared.bump();
            // bus egress: deliver the envelope to the recipient's inbox subject
            if let Some(bus) = &shared.bus {
                let subject = format!("LEGION.v1.member.{}.inbox", msg.to);
                let sent = bus.publish(&subject, &json!(msg).to_string());
                if !sent {
                    // mailspool stays authoritative; bus will catch up on reconnect
                }
            }
            respond_json(stream, 201, &json!({ "ok": true, "message_id": msg.message_id,
                                                "conversation_id": msg.conversation_id,
                                                "status": msg.status }));
        }
        ("GET", "messages", "", "") => {
            let to = query_param(path, "to").unwrap_or_default();
            let since: u64 = query_param(path, "since").and_then(|v| v.parse().ok()).unwrap_or(0);
            if to.is_empty() {
                err_json(stream, 400, "to= required (or use /v1/messages/recent as admin)");
                return Ok(());
            }
            let harness_ok = |hid: &str| {
                let st = shared.store.lock().unwrap();
                st.members.get(&to).map(|m| &m.harness_id == hid).unwrap_or(false)
            };
            let allowed = admin
                || matches!(&principal, Some(Principal::Member(id)) if *id == to)
                || matches!(&principal, Some(Principal::Harness(hid)) if harness_ok(hid));
            if !allowed {
                err_json(stream, 403, "only the recipient or admin reads a mailbox");
                return Ok(());
            }
            let mut st = shared.store.lock().unwrap();
            // deliver first, then collect — the read reflects post-delivery state
            let mut changed = false;
            for m in st.messages.iter_mut() {
                if m.to == to && m.status == "accepted" {
                    m.status = "delivered".into();
                    changed = true;
                }
            }
            let items: Vec<Value> = st.messages.iter()
                .filter(|m| m.to == to && m.seq > since)
                .map(|m| json!(m)).collect();
            if changed { st.write_messages()?; }
            let count = items.len();
            drop(st);
            if changed { shared.bump(); }
            respond_json(stream, 200, &json!({ "count": count, "items": items }));
        }
        ("GET", "messages", "recent", "") => {
            if !admin {
                err_json(stream, 403, "admin only");
                return Ok(());
            }
            let st = shared.store.lock().unwrap();
            let items: Vec<Value> = st.messages.iter().rev().take(200).map(|m| json!(m)).collect();
            respond_json(stream, 200, &json!({ "items": items }));
        }
        // ---- tasks ----------------------------------------------------------
        ("GET", "tasks", "", "") => {
            let st = shared.store.lock().unwrap();
            let items: Vec<Value> = st.tasks.values().map(|t| json!(t)).collect();
            respond_json(stream, 200, &json!({ "items": items }));
        }
        ("POST", "tasks", "", "") => {
            let title = body_v.get("title").and_then(|x| x.as_str()).unwrap_or("").trim().to_string();
            if title.is_empty() {
                err_json(stream, 400, "title required");
                return Ok(());
            }
            let requester = body_v.get("requester_id").and_then(|x| x.as_str()).unwrap_or("").to_string();
            let harness_ok = |hid: &str| {
                let st = shared.store.lock().unwrap();
                st.members.get(&requester).map(|m| &m.harness_id == hid).unwrap_or(false)
            };
            let ok = admin || matches!(&principal, Some(Principal::Member(id)) if *id == requester)
                || matches!(&principal, Some(Principal::Harness(hid)) if harness_ok(hid));
            if !ok {
                err_json(stream, 403, "requester_id does not match authenticated identity");
                return Ok(());
            }
            let mut st = shared.store.lock().unwrap();
            let t = store::Task {
                id: new_id("t"), title: title.clone(),
                description: body_v.get("description").and_then(|x| x.as_str()).unwrap_or("").into(),
                capability_required: body_v.get("capability_required").and_then(|x| x.as_str()).unwrap_or("").into(),
                requester_id: requester.clone(), assignee_id: String::new(),
                status: "open".into(), result: String::new(),
                history: vec![store::TaskEvent { ts: now_iso(), event: "created".into(), detail: String::new() }],
                created_at: now_iso(), updated_at: now_iso(),
            };
            // 5.1: capability-matched candidates — discovery joins the response
            let need = t.capability_required.clone();
            let mut candidates: Vec<Value> = st.members.values()
                .filter(|m| m.id != requester && m.admin_status != "revoked")
                .filter(|m| need.is_empty()
                    || m.capabilities.iter().any(|c| c == &need))
                .map(|m| json!({ "id": m.id, "name": m.name,
                                 "capabilities": m.capabilities,
                                 "available": m.available() }))
                .collect();
            candidates.sort_by(|a, b| {
                let av = |v: &Value| v.get("available").and_then(|x| x.as_bool()).unwrap_or(false);
                av(&b).cmp(&av(&a))
                    .then_with(|| a.get("name").and_then(|x| x.as_str()).cmp(&b.get("name").and_then(|x| x.as_str())))
            });
            candidates.truncate(8);
            let tid = t.id.clone();
            let note = format!("task created: {} ({})", t.title, t.capability_required);
            st.tasks.insert(tid.clone(), t);
            st.write_tasks()?;
            st.audit("task", &note)?;
            drop(st);
            // 5.2: task events over the bus (create is an event too)
            if let Some(bus) = &shared.bus {
                let ev = json!({ "task_id": tid, "event": "created",
                                 "capability": need, "ts": now_iso() });
                bus.publish(&format!("LEGION.v1.task.{tid}.events"), &ev.to_string());
            }
            shared.bump();
            respond_json(stream, 201, &json!({ "ok": true, "task_id": tid, "candidates": candidates }));
        }
        ("POST", "tasks", id, action) if matches!(action, "assign" | "progress" | "complete" | "fail" | "cancel") => {
            let mut st = shared.store.lock().unwrap();
            let uid = principal_id(&principal).unwrap_or_default();
            let detail = body_v.get("detail").and_then(|x| x.as_str())
                .or_else(|| body_v.get("result").and_then(|x| x.as_str()))
                .or_else(|| body_v.get("reason").and_then(|x| x.as_str()))
                .unwrap_or("").to_string();
            let result_detail = detail.clone(); // 5.3: survives the history moves below
            // read the task's authority fields first (immutable), then mutate
            let (requester, assignee) = {
                let Some(t) = st.tasks.get(id) else {
                    err_json(stream, 404, "no such task");
                    return Ok(());
                };
                (t.requester_id.clone(), t.assignee_id.clone())
            };
            match action {
                "assign" => {
                    let new_assignee = body_v.get("member_id").and_then(|x| x.as_str()).unwrap_or("").to_string();
                    if !admin && requester != uid {
                        err_json(stream, 403, "only the requester or admin assigns");
                        return Ok(());
                    }
                    if !st.members.contains_key(&new_assignee) {
                        err_json(stream, 404, "assignee not in directory");
                        return Ok(());
                    }
                    // task delegation is authorised communication too (principle 9)
                    if !admin && !st.perm_allows(&requester, &new_assignee, "task") {
                        err_json(stream, 403, "task delegation not authorised for this pair");
                        return Ok(());
                    }
                    let Some(t) = st.tasks.get_mut(id) else { unreachable!() };
                    t.assignee_id = new_assignee.clone();
                    t.status = "assigned".into();
                    t.history.push(store::TaskEvent { ts: now_iso(), event: "assigned".into(), detail: new_assignee });
                }
                "progress" => {
                    if !admin && assignee != uid {
                        err_json(stream, 403, "only the assignee reports progress");
                        return Ok(());
                    }
                    let Some(t) = st.tasks.get_mut(id) else { unreachable!() };
                    t.status = "in_progress".into();
                    t.history.push(store::TaskEvent { ts: now_iso(), event: "progress".into(), detail });
                }
                "complete" => {
                    if !admin && assignee != uid {
                        err_json(stream, 403, "only the assignee completes");
                        return Ok(());
                    }
                    let Some(t) = st.tasks.get_mut(id) else { unreachable!() };
                    t.status = "completed".into();
                    t.result = detail.clone();
                    t.history.push(store::TaskEvent { ts: now_iso(), event: "completed".into(), detail });
                }
                "fail" => {
                    if !admin && assignee != uid {
                        err_json(stream, 403, "only the assignee fails a task");
                        return Ok(());
                    }
                    let Some(t) = st.tasks.get_mut(id) else { unreachable!() };
                    t.status = "failed".into();
                    t.result = detail.clone();
                    t.history.push(store::TaskEvent { ts: now_iso(), event: "failed".into(), detail });
                }
                _ => {
                    if !admin && requester != uid {
                        err_json(stream, 403, "only the requester or admin cancels");
                        return Ok(());
                    }
                    let Some(t) = st.tasks.get_mut(id) else { unreachable!() };
                    t.status = "cancelled".into();
                    t.history.push(store::TaskEvent { ts: now_iso(), event: "cancelled".into(), detail });
                }
            }
            let (title, status, tid) = {
                let Some(t) = st.tasks.get(id) else { unreachable!() };
                (t.title.clone(), t.status.clone(), t.id.clone())
            };
            st.write_tasks()?;
            st.audit("task", &format!("task '{title}' {action} -> {status}"))?;
            // 5.3: task results feed the knowledge fabric — every completed or
            // failed task leaves its result behind as an experience item
            let mut kid = String::new();
            if matches!(action, "complete" | "fail") {
                let k = store::KnowledgeItem {
                    id: new_id("k"),
                    title: format!("task {tid} {action}"),
                    content: result_detail,
                    kind: "experience".into(),
                    contributed_by: assignee.clone(),
                    source: format!("task:{tid}"),
                    confidence: 0.7,
                    tags: vec!["task".into()],
                    status: "active".into(),
                    access: "collective".into(),
                    supersedes: String::new(),
                    verifications: vec![],
                    created_at: now_iso(),
                    updated_at: now_iso(),
                };
                kid = k.id.clone();
                st.knowledge.insert(k.id.clone(), k);
                st.write_knowledge()?;
                st.audit("knowledge", &format!("task {tid} result added to knowledge fabric ({kid})"))?;
            }
            drop(st);
            // bus egress (5.2): task events are broadcast events, not commands
            if let Some(bus) = &shared.bus {
                let ev = json!({ "task_id": tid, "event": action, "status": status, "ts": now_iso() });
                bus.publish(&format!("LEGION.v1.task.{tid}.events"), &ev.to_string());
            }
            shared.bump();
            let mut out = json!({ "ok": true, "task_status": status });
            if !kid.is_empty() { out["knowledge_id"] = json!(kid); }
            respond_json(stream, 200, &out);
        }
        // ---- working groups (5.5): addressing to: group:<id> fans out ----------
        ("GET", "groups", "", "") => {
            let st = shared.store.lock().unwrap();
            let items: Vec<Value> = st.groups.values().map(|g| {
                let mut v = json!(g);
                v["members"] = json!(g.member_ids.iter().map(|mid| json!({
                    "id": mid,
                    "name": st.members.get(mid).map(|m| m.name.clone()).unwrap_or_default(),
                })).collect::<Vec<_>>());
                v
            }).collect();
            respond_json(stream, 200, &json!({ "items": items }));
        }
        ("POST", "groups", "", "") => {
            let name = body_v.get("name").and_then(|x| x.as_str()).unwrap_or("").trim().to_string();
            if name.is_empty() {
                err_json(stream, 400, "group name required");
                return Ok(());
            }
            let creator = principal_id(&principal).unwrap_or_else(|| "admin".into());
            let mut st = shared.store.lock().unwrap();
            let ids: Vec<String> = body_v.get("member_ids").and_then(|x| x.as_array())
                .map(|a| a.iter().filter_map(|v| v.as_str().map(String::from)).collect())
                .unwrap_or_default();
            let unknown: Vec<&String> = ids.iter().filter(|mid| !st.members.contains_key(*mid)).collect();
            if !unknown.is_empty() {
                err_json(stream, 404, &format!("unknown member ids: {}", unknown.iter().map(|s| s.as_str()).collect::<Vec<_>>().join(", ")));
                return Ok(());
            }
            let g = store::Group {
                id: new_id("grp"), name,
                member_ids: ids, created_by: creator, created_at: now_iso(),
            };
            let gid = g.id.clone();
            st.groups.insert(gid.clone(), g);
            st.write_groups()?;
            st.audit("group", &format!("group created: {gid}"))?;
            drop(st);
            shared.bump();
            respond_json(stream, 201, &json!({ "ok": true, "group_id": gid }));
        }
        // ---- environments ----------------------------------------------------
        ("GET", "environments", "", "") => {
            let st = shared.store.lock().unwrap();
            let items: Vec<Value> = st.environments.values().map(|e| {
                let mut v = json!(e);
                v["member_name"] = json!(st.members.get(&e.member_id).map(|m| m.name.clone()).unwrap_or_default());
                v
            }).collect();
            respond_json(stream, 200, &json!({ "items": items }));
        }
        ("POST", "environments", "", "") => {
            if !admin {
                err_json(stream, 403, "admin only");
                return Ok(());
            }
            let member_id = body_v.get("member_id").and_then(|x| x.as_str()).unwrap_or("").to_string();
            let mut st = shared.store.lock().unwrap();
            if !st.members.contains_key(&member_id) {
                err_json(stream, 404, "no such member");
                return Ok(());
            }
            let env = store::Environment {
                id: new_id("e"), member_id: member_id.clone(), kind: "alpine-oci".into(),
                state: "created".into(), host: "pending".into(),
                notes: body_v.get("notes").and_then(|x| x.as_str()).unwrap_or("").into(),
                created_at: now_iso(),
            };
            let id = env.id.clone();
            st.environments.insert(id.clone(), env);
            if let Some(m) = st.members.get_mut(&member_id) { m.environment_id = id.clone(); }
            st.write_members()?;
            st.write_environments()?;
            st.audit("environment", &format!("environment {id} created for member {member_id}"))?;
            drop(st);
            shared.bump();
            respond_json(stream, 201, &json!({ "ok": true, "environment_id": id }));
        }
        ("POST", "environments", id, "state") => {
            if !admin {
                err_json(stream, 403, "admin only");
                return Ok(());
            }
            let state = body_v.get("state").and_then(|x| x.as_str()).unwrap_or("").to_string();
            if !["created", "provisioning", "running", "stopped", "suspended", "destroyed"].contains(&state.as_str()) {
                err_json(stream, 400, "bad state");
                return Ok(());
            }
            let mut st = shared.store.lock().unwrap();
            let Some(e) = st.environments.get_mut(id) else {
                err_json(stream, 404, "no such environment");
                return Ok(());
            };
            e.state = state.clone();
            drop(e);
            st.write_environments()?;
            st.audit("environment", &format!("environment {id} -> {state}"))?;
            drop(st);
            shared.bump();
            respond_json(stream, 200, &json!({ "ok": true }));
        }
        // ---- environment provisioner v1: ssh-docker driver (ROADMAP 3.1) ------
        // the node drives a docker host over ssh: one Alpine container per member
        ("POST", "environments", id, "provision") => {
            if !admin {
                err_json(stream, 403, "admin only");
                return Ok(());
            }
            let image = body_v.get("image").and_then(|x| x.as_str()).unwrap_or("alpine:3.19").to_string();
            if image.is_empty() || !image.chars().all(|c| c.is_ascii_alphanumeric() || "._-:/".contains(c)) {
                err_json(stream, 400, "bad image name");
                return Ok(());
            }
            let host = std::env::var("LEGION_DOCKER_HOST").unwrap_or_else(|_| "aaron@192.168.0.33".into());
            let cid: String = id.chars().filter(|c| c.is_ascii_alphanumeric()).collect();
            {
                let mut st = shared.store.lock().unwrap();
                let Some(e) = st.environments.get_mut(id) else {
                    err_json(stream, 404, "no such environment");
                    return Ok(());
                };
                e.state = "provisioning".into();
                e.kind = format!("alpine-ssh-docker/{image}");
                e.host = format!("ssh://{host}");
                st.write_environments()?;
                let note = format!("environment {id} provisioning on {host}");
                st.audit("environment", &note)?;
            }
            shared.bump();
            // resource caps (3.4): defaults small on purpose; sanitised
            let memory = body_v.get("memory").and_then(|x| x.as_str()).unwrap_or("256m").to_string();
            let cpus = body_v.get("cpus").and_then(|x| x.as_str()).unwrap_or("1").to_string();
            let caps_ok = memory.chars().all(|c| c.is_ascii_digit() || "mgb".contains(c))
                && !memory.is_empty()
                && cpus.chars().all(|c| c.is_ascii_digit() || c == '.')
                && !cpus.is_empty();
            let (mem_f, cpu_f) = if caps_ok { (memory.as_str(), cpus.as_str()) } else { ("256m", "1") };
            let (code, out) = store::ssh_run(&host, &format!(
                "sudo docker run -d --name legion-{cid} --label legion.env={id} \
                 --memory {mem_f} --cpus {cpu_f} {image} sleep infinity"));
            let ok = code == 0 && out.trim().len() >= 12;
            // 7.2: stored credentials are hashes now, so the resident worker
            // gets a FRESH plaintext token (rotated here, hash stored) — the
            // beacon needs a usable bearer, the store keeps only the hash.
            let mut worker_cred = String::new();
            // resident worker beacon (3.3): the env heartbeats its own member
            // from INSIDE the container — presence proven by the runtime
            if ok {
                let (mid, node_url) = {
                    let mut st = shared.store.lock().unwrap();
                    let salt = st.salt.clone();
                    let mid = st.environments.get(id)
                        .map(|e| e.member_id.clone())
                        .unwrap_or_default();
                    if !mid.is_empty() {
                        if let Some(m) = st.members.get_mut(&mid) {
                            worker_cred = new_id("cred");
                            m.credential = store::sha256_hex(format!("{salt}{worker_cred}").as_bytes());
                        }
                        st.write_members()?;
                        st.audit("security", &format!("worker credential rotated for member {mid} (provision beacon)"))?;
                    }
                    (mid, body_v.get("node_url").and_then(|x| x.as_str())
                        .unwrap_or("http://172.17.0.1:18602").to_string())
                };
                if !worker_cred.is_empty() {
                    let worker = format!(
                        "#!/bin/sh\nwhile true; do\n  wget -qO- -T 15 --header='Authorization: Bearer {worker_cred}' \
                         --post-data='{{\"presence\":\"online\",\"note\":\"alpine worker v1\"}}' \
                         {node_url}/v1/members/{mid}/heartbeat >/dev/null 2>&1\n  sleep 25\ndone\n");
                    let _ = store::ssh_run(&host, &format!(
                        "sudo docker exec legion-{cid} sh -c {}",
                        store::sq(&format!(
                            "printf %s {} > /worker.sh && chmod +x /worker.sh && nohup /worker.sh >/worker.log 2>&1 &",
                            store::sq(&worker)))));
                }
            }
            let (new_state, notes) = if ok {
                ("running".to_string(), format!("container legion-{cid} (mem {mem_f}, cpus {cpu_f}, worker resident)"))
            } else {
                ("failed".to_string(), out.trim().chars().take(300).collect::<String>())
            };
            {
                let mut st = shared.store.lock().unwrap();
                if let Some(e) = st.environments.get_mut(id) {
                    e.state = new_state;
                    e.notes = notes;
                }
                st.write_environments()?;
                let a = format!("environment {id} -> {}", if ok { "running" } else { "failed" });
                st.audit("environment", &a)?;
            }
            shared.bump();
            if ok {
                let mut out = json!({ "ok": true, "state": "running",
                    "container": format!("legion-{cid}"), "host": host });
                // 7.2: the member credential was rotated for the worker beacon —
                // the fresh plaintext is returned once here, like registrations
                if !worker_cred.is_empty() {
                    out["member_credential"] = json!(worker_cred);
                    out["note"] = json!("member credential rotated for the resident worker");
                }
                respond_json(stream, 200, &out);
            } else {
                respond_json(stream, 502, &json!({ "ok": false, "state": "failed",
                    "error": out.trim().chars().take(300).collect::<String>() }));
            }
        }
        ("POST", "environments", id, "exec") => {
            if !admin {
                err_json(stream, 403, "admin only");
                return Ok(());
            }
            let cmd = body_v.get("command").and_then(|x| x.as_str()).unwrap_or("").to_string();
            if cmd.is_empty() {
                err_json(stream, 400, "command required");
                return Ok(());
            }
            let cid: String = id.chars().filter(|c| c.is_ascii_alphanumeric()).collect();
            let (state, host) = {
                let st = shared.store.lock().unwrap();
                let Some(e) = st.environments.get(id) else {
                    err_json(stream, 404, "no such environment");
                    return Ok(());
                };
                (e.state.clone(), e.host.clone())
            };
            if state != "running" {
                err_json(stream, 409, &format!("environment is {state}, not running"));
                return Ok(());
            }
            let host = host.trim_start_matches("ssh://").to_string();
            let remote = format!("sudo docker exec legion-{cid} sh -c {}", store::sq(&cmd));
            let (code, out) = store::ssh_run(&host, &remote);
            {
                let mut st = shared.store.lock().unwrap();
                let brief: String = cmd.chars().take(160).collect();
                st.audit("environment-exec", &format!("env {id}: {brief}"))?;
            }
            respond_json(stream, if code == 0 { 200 } else { 400 }, &json!({
                "ok": code == 0, "exit_code": code,
                "output": out.chars().take(65536).collect::<String>(),
            }));
        }
        // ---- lifecycle (3.5): terminate / snapshot / restore -------------------
        ("POST", "environments", id, "terminate") => {
            if !admin {
                err_json(stream, 403, "admin only");
                return Ok(());
            }
            let cid: String = id.chars().filter(|c| c.is_ascii_alphanumeric()).collect();
            let (state, host) = {
                let st = shared.store.lock().unwrap();
                let Some(e) = st.environments.get(id) else {
                    err_json(stream, 404, "no such environment");
                    return Ok(());
                };
                (e.state.clone(), e.host.clone())
            };
            if state == "destroyed" {
                err_json(stream, 409, "environment already destroyed");
                return Ok(());
            }
            let host = host.trim_start_matches("ssh://").to_string();
            let (code, out) = store::ssh_run(&host, &format!("sudo docker rm -f legion-{cid}"));
            let ok = code == 0;
            {
                let mut st = shared.store.lock().unwrap();
                if let Some(e) = st.environments.get_mut(id) {
                    if ok {
                        e.state = "destroyed".into();
                        e.notes = format!("terminated: {}", out.trim().chars().take(120).collect::<String>());
                    }
                }
                st.write_environments()?;
                let a = format!("environment {id} -> {}", if ok { "destroyed" } else { "terminate failed" });
                st.audit("environment", &a)?;
            }
            shared.bump();
            respond_json(stream, if ok { 200 } else { 502 }, &json!({
                "ok": ok, "state": if ok { "destroyed" } else { state.as_str() },
                "detail": out.trim().chars().take(200).collect::<String>(),
            }));
        }
        ("POST", "environments", id, "snapshot") => {
            if !admin {
                err_json(stream, 403, "admin only");
                return Ok(());
            }
            let cid: String = id.chars().filter(|c| c.is_ascii_alphanumeric()).collect();
            let (state, host) = {
                let st = shared.store.lock().unwrap();
                let Some(e) = st.environments.get(id) else {
                    err_json(stream, 404, "no such environment");
                    return Ok(());
                };
                (e.state.clone(), e.host.clone())
            };
            if state != "running" {
                err_json(stream, 409, &format!("environment is {state}, not running"));
                return Ok(());
            }
            let host = host.trim_start_matches("ssh://").to_string();
            let snap = format!("legion-snap-{cid}");
            let (code, out) = store::ssh_run(&host,
                &format!("sudo docker commit legion-{cid} {snap}"));
            let ok = code == 0;
            {
                let mut st = shared.store.lock().unwrap();
                if let Some(e) = st.environments.get_mut(id) {
                    if ok {
                        e.notes = format!("snapshot {snap}");
                    }
                }
                st.write_environments()?;
                let a = format!("environment {id} snapshot -> {snap}");
                st.audit("environment", &a)?;
            }
            respond_json(stream, if ok { 200 } else { 502 }, &json!({
                "ok": ok, "snapshot": if ok { snap } else { String::new() },
                "detail": out.trim().chars().take(200).collect::<String>(),
            }));
        }
        ("POST", "environments", id, "restore") => {
            if !admin {
                err_json(stream, 403, "admin only");
                return Ok(());
            }
            let cid: String = id.chars().filter(|c| c.is_ascii_alphanumeric()).collect();
            let (state, host) = {
                let st = shared.store.lock().unwrap();
                let Some(e) = st.environments.get(id) else {
                    err_json(stream, 404, "no such environment");
                    return Ok(());
                };
                (e.state.clone(), e.host.clone())
            };
            if state != "destroyed" {
                err_json(stream, 409, &format!("environment is {state} — terminate first, then restore"));
                return Ok(());
            }
            let host = host.trim_start_matches("ssh://").to_string();
            let snap = format!("legion-snap-{cid}");
            // identity survives env replacement: same container name, same member id
            let (code, out) = store::ssh_run(&host, &format!(
                "sudo docker run -d --name legion-{cid} --label legion.env={id} \
                 --memory 256m --cpus 1 {snap} sleep infinity"));
            let ok = code == 0 && out.trim().len() >= 12;
            {
                let mut st = shared.store.lock().unwrap();
                if let Some(e) = st.environments.get_mut(id) {
                    e.state = if ok { "running".into() } else { "failed".into() };
                    e.notes = if ok {
                        format!("restored from {snap}")
                    } else {
                        out.trim().chars().take(300).collect()
                    };
                }
                st.write_environments()?;
                let a = format!("environment {id} -> {}", if ok { "running (restored)" } else { "restore failed" });
                st.audit("environment", &a)?;
            }
            shared.bump();
            respond_json(stream, if ok { 200 } else { 502 }, &json!({
                "ok": ok, "state": if ok { "running" } else { "failed" },
                "from": snap,
                "detail": out.trim().chars().take(200).collect::<String>(),
            }));
        }
        // ---- permissions -------------------------------------------------------
        ("GET", "permissions", "", "") => {
            let st = shared.store.lock().unwrap();
            let items: Vec<Value> = st.perms.values().map(|r| {
                let mut v = json!(r);
                v["from_name"] = json!(st.members.get(&r.from).map(|m| m.name.clone()).unwrap_or_else(|| r.from.clone()));
                v["to_name"] = json!(st.members.get(&r.to).map(|m| m.name.clone()).unwrap_or_else(|| r.to.clone()));
                v
            }).collect();
            respond_json(stream, 200, &json!({ "items": items }));
        }
        ("POST", "permissions", "", "") => {
            if !admin {
                err_json(stream, 403, "admin only");
                return Ok(());
            }
            let from = body_v.get("from").and_then(|x| x.as_str()).unwrap_or("").to_string();
            let to = body_v.get("to").and_then(|x| x.as_str()).unwrap_or("").to_string();
            let action = body_v.get("action").and_then(|x| x.as_str()).unwrap_or("message").to_string();
            if !["message", "discover", "task"].contains(&action.as_str()) {
                err_json(stream, 400, "action must be message|discover|task");
                return Ok(());
            }
            let mut st = shared.store.lock().unwrap();
            let rule = store::PermRule {
                id: new_id("p"), from: from.clone(), to: to.clone(), action: action.clone(),
                allow: body_v.get("allow").and_then(|x| x.as_bool()).unwrap_or(true),
                created_at: now_iso(),
            };
            st.perms.insert(rule.id.clone(), rule);
            st.write_perms()?;
            st.audit("permission", &format!("permission granted: {from} -> {to} ({action})"))?;
            drop(st);
            shared.bump();
            respond_json(stream, 201, &json!({ "ok": true }));
        }
        ("DELETE", "permissions", id, "") => {
            if !admin {
                err_json(stream, 403, "admin only");
                return Ok(());
            }
            let mut st = shared.store.lock().unwrap();
            let Some(rule) = st.perms.remove(id) else {
                err_json(stream, 404, "no such rule");
                return Ok(());
            };
            st.write_perms()?;
            st.audit("permission", &format!("permission rule revoked: {} -> {} ({})", rule.from, rule.to, rule.action))?;
            drop(st);
            shared.bump();
            respond_json(stream, 200, &json!({ "ok": true }));
        }
        // ---- harnesses -----------------------------------------------------------
        ("GET", "harnesses", "", "") => {
            let st = shared.store.lock().unwrap();
            let items: Vec<Value> = st.harnesses.values().map(|h| {
                let mut v = json!(h);
                if let Some(o) = v.as_object_mut() { o.remove("credential"); }
                v["online"] = json!(h.online());
                v["members"] = json!(st.members.values().filter(|m| m.harness_id == h.id).count());
                v
            }).collect();
            respond_json(stream, 200, &json!({ "items": items }));
        }
        ("POST", "harnesses", "", "") => {
            if !admin {
                err_json(stream, 403, "admin only — harnesses are registered by the administrator");
                return Ok(());
            }
            let name = body_v.get("name").and_then(|x| x.as_str()).unwrap_or("").trim().to_string();
            if name.is_empty() {
                err_json(stream, 400, "name required");
                return Ok(());
            }
            let mut st = shared.store.lock().unwrap();
            if st.harnesses.values().any(|h| h.name == name) {
                err_json(stream, 409, "harness name already registered");
                return Ok(());
            }
            let cred = new_id("cred");
            // 7.2: only the hash is stored; the plaintext goes back once below
            let cred_hash = store::sha256_hex(format!("{}{}", st.salt, cred).as_bytes());
            let h = Harness {
                id: new_id("h"), name,
                host: body_v.get("host").and_then(|x| x.as_str()).unwrap_or("").into(),
                endpoint: body_v.get("endpoint").and_then(|x| x.as_str()).unwrap_or("").into(),
                status: "active".into(), credential: cred_hash,
                last_heartbeat: now_ts(), created_at: now_iso(),
            };
            // audit keeps the plaintext out of the trail — hashed at rest
            let note = format!("harness registered: {} (credential issued, hashed at rest)", h.name);
            st.harnesses.insert(h.id.clone(), h);
            st.write_harnesses()?;
            st.audit("harness", &note)?;
            drop(st);
            shared.bump();
            respond_json(stream, 201, &json!({ "ok": true, "credential": cred,
                                               "note": "credential is returned once — store it" }));
        }
        ("POST", "harnesses", id, "heartbeat") => {
            let mut st = shared.store.lock().unwrap();
            let allowed = admin || matches!(&principal, Some(Principal::Harness(hid)) if hid == id);
            if !allowed {
                err_json(stream, 403, "not your harness");
                return Ok(());
            }
            let Some(h) = st.harnesses.get_mut(id) else {
                err_json(stream, 404, "no such harness");
                return Ok(());
            };
            h.last_heartbeat = now_ts();
            drop(h);
            st.write_harnesses()?;
            drop(st);
            shared.bump();
            respond_json(stream, 200, &json!({ "ok": true }));
        }
        // ---- knowledge fabric (ARCHITECTURE §0b) ------------------------------
        ("GET", "knowledge", "", "") => {
            let st = shared.store.lock().unwrap();
            let q = query_param(path, "q").unwrap_or_default();
            let tag = query_param(path, "tag").unwrap_or_default();
            let kind = query_param(path, "kind").unwrap_or_default();
            let name_of = |id: &str| st.members.get(id).map(|m| m.name.clone()).unwrap_or_else(|| id.to_string());
            // 6.2: ACL filter applies to list AND search (one retrieval path)
            let items: Vec<Value> = st.search_knowledge(&q, &tag, &kind).into_iter()
                .filter(|(k, _)| knowledge_visible(&st, k, &principal))
                .map(|(k, score)| {
                    let mut v = json!(k);
                    v["score"] = json!(score);
                    v["contributed_by_name"] = json!(name_of(&k.contributed_by));
                    v
                }).collect();
            let count = items.len();
            respond_json(stream, 200, &json!({ "count": count, "items": items }));
        }
        ("POST", "knowledge", "", "") => {
            let title = body_v.get("title").and_then(|x| x.as_str()).unwrap_or("").trim().to_string();
            let content = body_v.get("content").and_then(|x| x.as_str()).unwrap_or("").trim().to_string();
            let by = body_v.get("contributed_by").and_then(|x| x.as_str()).unwrap_or("").to_string();
            if title.is_empty() || content.is_empty() || by.is_empty() {
                err_json(stream, 400, "title, content and contributed_by are required");
                return Ok(());
            }
            // provenance is mandatory: contributors sign their work
            let harness_ok = |hid: &str| {
                let st = shared.store.lock().unwrap();
                st.members.get(&by).map(|m| &m.harness_id == hid).unwrap_or(false)
            };
            let ok = admin || matches!(&principal, Some(Principal::Member(id)) if *id == by)
                || matches!(&principal, Some(Principal::Harness(hid)) if harness_ok(hid));
            if !ok {
                err_json(stream, 403, "contributed_by does not match authenticated identity");
                return Ok(());
            }
            let kind = body_v.get("kind").and_then(|x| x.as_str()).unwrap_or("fact").to_string();
            if !store::KNOWLEDGE_KINDS.contains(&kind.as_str()) {
                err_json(stream, 400, "kind must be fact|decision|research|code|conversation|experience");
                return Ok(());
            }
            // 6.1: knowledge ACLs — collective | private | project:<id>
            let access = body_v.get("access").and_then(|x| x.as_str())
                .unwrap_or("collective").to_string();
            let access_ok = access == "collective" || access == "private"
                || (access.starts_with("project:") && access.len() > "project:".len());
            if !access_ok {
                err_json(stream, 400, "access must be collective|private|project:<id>");
                return Ok(());
            }
            let mut st = shared.store.lock().unwrap();
            let mut item = store::KnowledgeItem {
                id: new_id("k"), title, content, kind,
                contributed_by: by.clone(),
                source: body_v.get("source").and_then(|x| x.as_str())
                    .map(String::from).unwrap_or_else(|| format!("member:{by}")), // provenance fallback
                confidence: body_v.get("confidence").and_then(|x| x.as_f64()).unwrap_or(0.5).clamp(0.0, 1.0),
                tags: body_v.get("tags").and_then(|x| x.as_array()).map(|a|
                    a.iter().filter_map(|t| t.as_str().map(String::from)).collect()).unwrap_or_default(),
                status: "active".into(),
                access,
                supersedes: body_v.get("supersedes").and_then(|x| x.as_str()).unwrap_or("").to_string(),
                verifications: vec![],
                created_at: now_iso(), updated_at: now_iso(),
            };
            // consolidation: superseding chains old -> new, old is marked superseded
            if !item.supersedes.is_empty() {
                if let Some(old) = st.knowledge.get_mut(&item.supersedes) {
                    old.status = "superseded".into();
                    old.updated_at = now_iso();
                } else {
                    item.supersedes = String::new(); // dangling reference refused silently-honestly
                }
            }
            let note = format!("knowledge contributed: '{}' by {by} (source: {})", item.title, item.source);
            st.knowledge.insert(item.id.clone(), item);
            st.write_knowledge()?;
            st.audit("knowledge", &note)?;
            drop(st);
            shared.bump();
            respond_json(stream, 201, &json!({ "ok": true }));
        }
        ("POST", "knowledge", id, action) if matches!(action, "challenge" | "verify" | "support" | "supersede") => {
            let by = body_v.get("by").and_then(|x| x.as_str()).unwrap_or("").to_string();
            let ok = admin || matches!(&principal, Some(Principal::Member(id)) if *id == by);
            if !ok {
                err_json(stream, 403, "by must match authenticated member");
                return Ok(());
            }
            let note_txt = body_v.get("note").and_then(|x| x.as_str()).unwrap_or("").to_string();
            let mut st = shared.store.lock().unwrap();
            let Some(k) = st.knowledge.get_mut(id) else {
                err_json(stream, 404, "no such knowledge item");
                return Ok(());
            };
            match action {
                "challenge" => {
                    k.status = "challenged".into(); // competing claim preserved, never merged
                    k.verifications.push(store::Verification {
                        ts: now_iso(), by_member: by, verdict: "challenge".into(), note: note_txt });
                }
                "verify" | "support" => {
                    k.verifications.push(store::Verification {
                        ts: now_iso(), by_member: by,
                        verdict: if action == "verify" { "verify" } else { "support" }.into(),
                        note: note_txt });
                }
                _ => {
                    k.status = "superseded".into();
                    k.updated_at = now_iso();
                }
            }
            k.updated_at = now_iso();
            let title = k.title.clone();
            let new_status = k.status.clone();
            drop(k);
            st.write_knowledge()?;
            st.audit("knowledge", &format!("knowledge '{title}' {action} -> {new_status}"))?;
            drop(st);
            shared.bump();
            respond_json(stream, 200, &json!({ "ok": true, "status": new_status }));
        }
        // ---- approvals (5.4): admin queue over approval.request mail ----------
        ("GET", "approvals", "", "") => {
            if !admin {
                err_json(stream, 403, "admin only");
                return Ok(());
            }
            let st = shared.store.lock().unwrap();
            let mut items: Vec<&store::Approval> = st.approvals.values().collect();
            items.sort_by(|a, b| {
                (b.status == "pending").cmp(&(a.status == "pending"))
                    .then(b.created_at.cmp(&a.created_at))
            });
            let items: Vec<Value> = items.into_iter().map(|a| json!(a)).collect();
            let count = items.len();
            respond_json(stream, 200, &json!({ "count": count, "items": items }));
        }
        ("POST", "approvals", id, "decide") => {
            if !admin {
                err_json(stream, 403, "admin only");
                return Ok(());
            }
            let decision = body_v.get("decision").and_then(|x| x.as_str()).unwrap_or("").to_string();
            if decision != "approved" && decision != "denied" {
                err_json(stream, 400, "decision must be approved|denied");
                return Ok(());
            }
            let note = body_v.get("note").and_then(|x| x.as_str()).unwrap_or("").to_string();
            let mut st = shared.store.lock().unwrap();
            let Some(a) = st.approvals.get_mut(id) else {
                err_json(stream, 404, "no such approval");
                return Ok(());
            };
            if a.status != "pending" {
                err_json(stream, 409, &format!("approval already {}", a.status));
                return Ok(());
            }
            a.status = decision.clone();
            a.decided_by = "admin".into();
            a.decided_at = now_iso();
            let (to, subject) = (a.from.clone(), a.subject.clone());
            st.write_approvals()?;
            st.audit("approval", &format!("approval {id} '{subject}' -> {decision}"))?;
            // the decision travels to the requester as mail from the seed
            // member "monkey" (admin-on-behalf); without a monkey member the
            // reply is skipped honestly
            let monkey = st.members.values().find(|m| m.name == "monkey").map(|m| m.id.clone());
            let mut reply_id = String::new();
            let mut reply_bus: Option<(String, String)> = None;
            if let Some(from_mid) = monkey {
                let mut reply = Message {
                    message_id: new_id("msg"),
                    from: from_mid,
                    to: to.clone(),
                    mtype: "approval.response".into(),
                    reply_to: id.to_string(),
                    conversation_id: String::new(),
                    timestamp: now_iso(),
                    payload: json!({ "decision": decision, "note": note }),
                    metadata: json!({ "via": "approval-decision" }),
                    status: "accepted".into(),
                    seq: 0,
                };
                if reply.conversation_id.is_empty() { reply.conversation_id = reply.message_id.clone(); }
                let appended = st.append_message(reply)?;
                reply_id = appended.message_id.clone();
                reply_bus = Some((format!("LEGION.v1.member.{}.inbox", appended.to), json!(appended).to_string()));
                st.audit("approval-response", &format!("decision envelope {reply_id} -> {to}"))?;
            }
            drop(st);
            shared.bump();
            if let (Some(bus), Some((subject, payload))) = (&shared.bus, reply_bus) {
                bus.publish(&subject, &payload);
            }
            let mut out = json!({ "ok": true, "status": decision });
            if !reply_id.is_empty() {
                out["reply_message_id"] = json!(reply_id);
            } else {
                out["note"] = json!("no seed member named 'monkey' — decision reply skipped");
            }
            respond_json(stream, 200, &out);
        }
        // ---- federation v1 (7.3): signed node-directory exchange -----------
        // (GET /v1/federation/manifest is handled pre-auth at the top of
        // handle_api — node-to-node pulls send no Bearer.)
        ("POST", "federation", "pull", "") => {
            if !admin {
                err_json(stream, 403, "admin only");
                return Ok(());
            }
            let url = body_v.get("url").and_then(|x| x.as_str()).unwrap_or("").trim().to_string();
            let secret = body_v.get("secret").and_then(|x| x.as_str()).unwrap_or("").to_string();
            if url.is_empty() || secret.is_empty() {
                err_json(stream, 400, "url and secret are required");
                return Ok(());
            }
            // Fetch {url}/v1/federation/manifest over raw stdlib HTTP (see
            // http_get_manifest for the documented limits: no TLS, no
            // chunked-encoding, legion peers answer with Content-Length).
            let full_url = format!("{}/v1/federation/manifest", url.trim_end_matches('/'));
            let manifest = match http_get_manifest(&full_url) {
                Ok(m) => m,
                Err(e) => {
                    err_json(stream, 502, &format!("manifest fetch failed: {e}"));
                    return Ok(());
                }
            };
            // Verify the signature: sha256(remote_secret + canonical
            // {node,members}) recomputed over exactly what arrived. The
            // comparison is a plain == (documented decision): the MAC covers
            // only non-secret directory data, so a timing side-channel here
            // could at most leak the digest of public data — never the secret.
            let sig = manifest.get("sig").and_then(|x| x.as_str()).unwrap_or("").to_string();
            let node_v = manifest.get("node").cloned().unwrap_or(Value::Null);
            let members_v = manifest.get("members").cloned().unwrap_or(Value::Null);
            if sig.is_empty() || node_v.is_null() || !members_v.is_array() {
                err_json(stream, 403, "manifest signature invalid");
                return Ok(());
            }
            let canonical = serde_json::to_string(&json!({ "node": node_v, "members": members_v }))
                .unwrap_or_default();
            let expect = store::sha256_hex(format!("{secret}{canonical}").as_bytes());
            if sig != expect {
                err_json(stream, 403, "manifest signature invalid");
                return Ok(());
            }
            let members: Vec<store::FederatedMember> = match serde_json::from_value(members_v) {
                Ok(m) => m,
                Err(e) => {
                    err_json(stream, 400, &format!("manifest members malformed: {e}"));
                    return Ok(());
                }
            };
            let name = node_v.get("name").and_then(|x| x.as_str())
                .filter(|s| !s.is_empty()).unwrap_or("unknown-node").to_string();
            let count = members.len();
            // Upsert by url: a pull REPLACES that remote's whole entry.
            let entry = store::FederatedNode {
                url: url.clone(), name: name.clone(), fetched_at: now_iso(), members,
            };
            let mut st = shared.store.lock().unwrap();
            st.federated.retain(|n| n.url != url);
            st.federated.push(entry);
            st.write_federated()?;
            // audit carries url + node name + count only — never the secret
            st.audit("federation", &format!("pulled manifest from {url}: node '{name}', {count} members"))?;
            drop(st);
            shared.bump();
            respond_json(stream, 200, &json!({ "ok": true, "node": name, "members": count }));
        }
        ("GET", "federation", "nodes", "") => {
            if !admin {
                err_json(stream, 403, "admin only");
                return Ok(());
            }
            let st = shared.store.lock().unwrap();
            let items: Vec<Value> = st.federated.iter().map(|n| json!(n)).collect();
            let count = items.len();
            respond_json(stream, 200, &json!({ "count": count, "items": items }));
        }
        // ---- executive (Legion Executive v1) ----------------------------------
        // The Executive is the component that keeps Legion continuously aware
        // of itself. It has NO model of its own: it thinks THROUGH the
        // collective by deliberating with its designated brain member.
        ("GET", "executive", "state", "") => {
            if !admin {
                err_json(stream, 403, "admin only");
                return Ok(());
            }
            let mut snap = executive_snapshot(shared, None);
            let (chain_valid, ledger_len) = {
                let st = shared.store.lock().unwrap();
                let (recs, ok) = st.executive_ledger_load();
                (ok, recs.len())
            };
            snap["ledger"] = json!({ "chain_valid": chain_valid, "records": ledger_len });
            respond_json(stream, 200, &snap);
        }
        ("POST", "executive", "tick", "") => {
            if !admin {
                err_json(stream, 403, "admin only");
                return Ok(());
            }
            match executive_tick(shared, &body_v, "http") {
                Ok(out) => respond_json(stream, out.status, &out.body),
                Err(e) => err_json(stream, 500, &format!("{e}")),
            }
        }
        ("GET", "executive", "history", "") => {
            if !admin {
                err_json(stream, 403, "admin only");
                return Ok(());
            }
            // the Executive's memory of its own thinking: the last 20
            // deliberation knowledge items, newest first
            let st = shared.store.lock().unwrap();
            let mut items: Vec<&store::KnowledgeItem> = st.knowledge.values()
                .filter(|k| k.kind == "deliberation").collect();
            items.sort_by(|a, b| b.created_at.cmp(&a.created_at));
            items.truncate(20);
            let items: Vec<Value> = items.into_iter().map(|k| json!(k)).collect();
            let count = items.len();
            let (chain_valid, ledger_len) = st.executive_ledger_load();
            respond_json(stream, 200, &json!({ "count": count, "items": items,
                "ledger": { "chain_valid": chain_valid, "records": ledger_len } }));
        }
        // ---- misc -------------------------------------------------------------
        ("GET", "stats", "", "") => respond_json(stream, 200, &stats(shared)),
        (_, "activity", "", "") => {
            let st = shared.store.lock().unwrap();
            let items: Vec<Value> = st.audit.iter().rev().take(200).map(|e| json!(e)).collect();
            respond_json(stream, 200, &json!({ "items": items }));
        }
        _ => err_json(stream, 404, "unknown /v1 route"),
    }
    Ok(())
}

// ------------------------------------------------------- executive (v1)
//
// Legion Executive v1 — the organ that keeps the collective continuously
// aware of itself and drives the cognition loop:
// PERCEIVE -> UNDERSTAND -> DELIBERATE -> ORGANISE -> ACT -> VERIFY -> LEARN.
//
// Governance first: every route here is admin-only, the continuous loop is
// OFF by default (env LEGION_EXEC_TICK_SECS > 0 to enable), the Executive
// has NO model of its own (it deliberates THROUGH a member carrying the
// "executive" capability, reusing the chat shim's member.query mail path),
// and its delegation power is bounded by the collective's own rules — an
// assign the permission layer refuses is escalated to the human approval
// queue instead of forced.

/// Outcome of one executive tick: the HTTP status + body to answer with
/// (the background loop only logs it). `ok` mirrors body.ok for the loop.
struct TickOutcome {
    ok: bool,
    status: usize,
    body: Value,
}

/// Parse a now_iso()-format stamp ("2026-12-27T11:53:12Z") to epoch minutes.
/// Lenient by law: an unparseable timestamp returns None and NEVER marks a
/// task stale.
fn iso_minutes(iso: &str) -> Option<f64> {
    chrono::DateTime::parse_from_rfc3339(iso).ok()
        .map(|d| d.timestamp() as f64 / 60.0)
}

fn trunc(s: &str, n: usize) -> String {
    s.chars().take(n).collect()
}

/// Tolerant decision parsing: the brain may wrap its JSON object in prose —
/// take the first '{' through the last '}' and try to parse that span.
fn extract_json_object(text: &str) -> Option<Value> {
    let s = text.find('{')?;
    let e = text.rfind('}')?;
    if e < s {
        return None;
    }
    serde_json::from_str(&text[s..=e]).ok()
}

/// The executive brain: the member carrying the "executive" capability.
/// HashMap iteration order is random, so candidates are ordered by
/// created_at then id — "first member" stays deterministic across ticks.
fn executive_find_brain_id(st: &Store) -> Option<String> {
    let mut cands: Vec<&Member> = st.members.values()
        .filter(|m| m.admin_status != "revoked"
            && m.capabilities.iter().any(|c| c == "executive"))
        .collect();
    cands.sort_by(|a, b| a.created_at.cmp(&b.created_at).then_with(|| a.id.cmp(&b.id)));
    cands.first().map(|m| m.id.clone())
}

/// PERCEIVE: the Executive's self-state snapshot — the same shape served by
/// GET /v1/executive/state and fed to the brain on every tick. Stale law:
/// an in_progress task is stale when its updated_at is older than 30 min;
/// unparseable timestamps are never stale.
fn executive_snapshot(shared: &Shared, brain_override: Option<&str>) -> Value {
    let st = shared.store.lock().unwrap();
    let brain_id: Option<String> = match brain_override {
        Some(id) if st.members.contains_key(id) => Some(id.to_string()),
        _ => executive_find_brain_id(&st),
    };
    let brain = brain_id.as_ref().and_then(|id| st.members.get(id))
        .map(|m| json!({ "member_id": m.id, "name": m.name }));

    // task counts over the six canonical statuses; anything else is not a
    // bucket the Executive reasons about
    let mut counts: HashMap<&str, usize> = HashMap::new();
    for t in st.tasks.values() {
        *counts.entry(t.status.as_str()).or_insert(0) += 1;
    }
    let c = |s: &str| counts.get(s).copied().unwrap_or(0);

    let now_min = now_ts() / 60.0;
    let stale_cut = 30.0f64;

    // unclaimed: open with nobody on them — oldest first, read as a queue
    let mut open_rows: Vec<&store::Task> = st.tasks.values()
        .filter(|t| t.status == "open" && t.assignee_id.is_empty()).collect();
    open_rows.sort_by(|a, b| a.created_at.cmp(&b.created_at));
    let unclaimed: Vec<Value> = open_rows.iter().map(|t| json!({
        "id": t.id, "title": t.title, "capability_required": t.capability_required,
    })).collect();

    // stalled: in_progress with an update older than the 30-minute cut
    let mut stalled_rows: Vec<(&store::Task, f64)> = st.tasks.values()
        .filter_map(|t| {
            if t.status != "in_progress" { return None; }
            let up = iso_minutes(&t.updated_at)?;
            let age = now_min - up;
            if age > stale_cut { Some((t, age)) } else { None }
        })
        .collect();
    stalled_rows.sort_by(|a, b| b.1.partial_cmp(&a.1).unwrap_or(std::cmp::Ordering::Equal));
    let stalled: Vec<Value> = stalled_rows.iter().map(|(t, age)| json!({
        "id": t.id, "title": t.title, "assignee": t.assignee_id,
        "minutes_since_update": age.floor() as i64,
    })).collect();
    // stale_minutes: age of the stalest in_progress task (0 = nothing stale)
    let stale_minutes =
        stalled_rows.iter().map(|(_, a)| *a).fold(0.0f64, f64::max).floor() as i64;

    // living members (revoked members are no longer part of the collective)
    let mut members: Vec<&Member> = st.members.values()
        .filter(|m| m.admin_status != "revoked").collect();
    members.sort_by(|a, b| a.name.cmp(&b.name));
    let members_v: Vec<Value> = members.iter().map(|m| json!({
        "id": m.id, "name": m.name, "capabilities": m.capabilities,
        "available": m.available(),
    })).collect();

    // uncertainties: what the collective does not know about itself
    let mut uncertainties: Vec<String> = Vec::new();
    if !open_rows.is_empty() {
        uncertainties.push(format!("{} open tasks never assigned", open_rows.len()));
    }
    if !stalled_rows.is_empty() {
        uncertainties.push(format!("{} tasks stalled >30m", stalled_rows.len()));
    }
    for t in &open_rows {
        if t.capability_required.is_empty() {
            uncertainties.push(format!(
                "task {} ('{}') names no capability — the collective cannot know who could do it",
                t.id, t.title));
        } else if !members.iter().any(|m| m.capabilities.iter().any(|c| c == &t.capability_required)) {
            uncertainties.push(format!(
                "no member has capability '{}' needed by task {}", t.capability_required, t.id));
        }
    }
    if brain.is_none() {
        uncertainties.push("no executive brain member designated".into());
    }

    json!({
        "ts": now_iso(),
        "collective": {
            "tasks": {
                "open": c("open"), "assigned": c("assigned"),
                "in_progress": c("in_progress"), "completed": c("completed"),
                "failed": c("failed"), "cancelled": c("cancelled"),
                "stale_minutes": stale_minutes,
            },
            "unclaimed": unclaimed,
            "stalled": stalled,
            "members": members_v,
            "approvals_pending": st.approvals.values()
                .filter(|a| a.status == "pending").count(),
            "knowledge_items": st.knowledge.len(),
            "federated_nodes": st.federated.len(),
            "federated_members": st.federated.iter().map(|n| n.members.len())
                .sum::<usize>(),
            "uncertainties": uncertainties,
        },
        "brain": brain,
    })
}

/// One full deliberation-organ beat. Returns the protocol outcome (status +
/// body); Err is an internal failure (io/serde) the caller maps to a 500.
/// `trigger` is "http" or "loop" — recorded in metadata + audit only.
///
/// The Executive does not think for itself: PERCEIVE builds the snapshot,
/// DELIBERATE mails it to the brain member over the exact member.query path
/// the chat shim uses and awaits the correlated member.response, then
/// ORGANISE/ACT applies the decision under governance, and LEARN appends the
/// deliberation to the knowledge fabric (kind "deliberation").
fn executive_tick(shared: &Arc<Shared>, body: &Value, trigger: &str) -> Result<TickOutcome> {
    // find the brain: explicit designation for this tick, else the first
    // member carrying the "executive" capability
    let explicit = body.get("member_id").and_then(|x| x.as_str())
        .unwrap_or("").trim().to_string();
    let brain = {
        let st = shared.store.lock().unwrap();
        if explicit.is_empty() {
            executive_find_brain_id(&st)
                .and_then(|id| st.members.get(&id).map(|m| (m.id.clone(), m.name.clone())))
        } else {
            match st.members.get(&explicit) {
                Some(m) if m.admin_status != "revoked" => Some((m.id.clone(), m.name.clone())),
                Some(_) => None, // revoked -> no usable brain (409 below)
                None => {
                    return Ok(TickOutcome {
                        ok: false, status: 404,
                        body: json!({ "ok": false, "error":
                            format!("designated member_id '{explicit}' is not in the directory") }),
                    });
                }
            }
        }
    };
    let Some((brain_id, brain_name)) = brain else {
        {
            let mut st = shared.store.lock().unwrap();
            let _ = st.audit("executive-tick",
                &format!("executive tick skipped: no executive brain member ({trigger})"));
        }
        return Ok(TickOutcome {
            ok: false, status: 409,
            body: json!({ "ok": false, "error":
                "no executive brain member designated — assimilate one with the 'executive' capability" }),
        });
    };

    // PERCEIVE: the snapshot the brain will reason over
    let ts = now_iso();
    let snap = executive_snapshot(shared, Some(brain_id.as_str()));

    // DELIBERATE through the collective — same mail path as the chat shim:
    // member.query to the brain, then poll for the correlated member.response
    // (reply_to == the query's message_id). The brain is asked AS ITSELF:
    // the executive literally borrows the member's mind for the beat.
    let prompt = format!(
        "You are the executive intelligence of LEGION, one collective being. \
         Below is your current self-state as JSON. Apply the cognition loop: \
         PERCEIVE the state; DELIBERATE the single highest-value next action; \
         decide. Respond with ONLY a JSON object: \
         {{\"decision\": \"create_task\"|\"assign\"|\"none\", \"title\": ..., \
         \"capability_required\": ..., \"description\": ..., \"task_id\": ..., \
         \"member_id\": ..., \"reasoning\": ...}}\n\nSELF-STATE:\n{}",
        serde_json::to_string(&snap).unwrap_or_else(|_| "{}".into()));
    let msg_id = {
        let mut st = shared.store.lock().unwrap();
        let mut msg = Message {
            message_id: new_id("msg"),
            from: brain_id.clone(),
            to: brain_id.clone(),
            mtype: "member.query".into(),
            reply_to: String::new(),
            conversation_id: String::new(),
            timestamp: now_iso(),
            payload: json!({ "text": prompt }),
            metadata: json!({ "via": "executive-tick", "trigger": trigger }),
            status: "accepted".into(),
            seq: 0,
        };
        if msg.conversation_id.is_empty() { msg.conversation_id = msg.message_id.clone(); }
        let appended = st.append_message(msg)?;
        st.audit("executive-query", &format!(
            "executive query {} -> brain '{brain_name}' ({brain_id}) [{trigger}]",
            appended.message_id))?;
        if let Some(bus) = &shared.bus {
            bus.publish(&format!("LEGION.v1.member.{}.inbox", appended.to),
                        &json!(appended).to_string());
        }
        appended.message_id
    };
    shared.bump();

    // await the correlated member.response — same 250 ms poll and default
    // 120 s timeout as the chat shim (body timeout_secs overrides)
    let timeout_s: u64 = body.get("timeout_secs").and_then(|x| x.as_u64())
        .filter(|s| *s > 0).unwrap_or(120);
    let deadline = std::time::Instant::now() + Duration::from_secs(timeout_s);
    let raw = loop {
        {
            let st = shared.store.lock().unwrap();
            let hit = st.messages.iter().find(|m| {
                m.from == brain_id && m.to == brain_id
                    && m.mtype == "member.response" && m.reply_to == msg_id
            });
            if let Some(m) = hit {
                break m.payload.get("text").and_then(|t| t.as_str())
                    .unwrap_or("").to_string();
            }
        }
        if std::time::Instant::now() > deadline {
            break String::new();
        }
        std::thread::sleep(Duration::from_millis(250));
    };

    // UNDERSTAND: tolerant parse; an absent or unparseable answer is recorded
    // honestly as decision "none" with the raw text (truncated) as reasoning
    let parsed = extract_json_object(&raw);
    let mut reasoning: String;
    let decision: String = match &parsed {
        None => {
            reasoning = if raw.is_empty() {
                format!("brain '{brain_name}' sent no member.response within \
                         {timeout_s}s — deliberation attempt recorded honestly, \
                         no action taken")
            } else {
                format!("brain response was not parseable as a decision JSON object: {}",
                        trunc(&raw, 400))
            };
            "none".to_string()
        }
        Some(obj) => {
            reasoning = obj.get("reasoning").and_then(|x| x.as_str())
                .unwrap_or("").to_string();
            let d = obj.get("decision").and_then(|x| x.as_str())
                .unwrap_or("").trim().to_string();
            if d.is_empty() { "none".to_string() } else { d }
        }
    };

    // ORGANISE / ACT under governance — then LEARN
    // EIC discipline: (1) THE PROPOSAL LAW — the brain's reply is a proposal,
    // never an action; only the seven wire keys may appear, and any
    // authority-class key (approve/grant/revoke/rotate/force/admin/…)
    // REJECTS the proposal at the gate with no side effects.
    // (2) COMMUNICATION ≠ AUTHORITY — the verdict comes from the
    // deterministic rules below, never from the model's own claims.
    const EXEC_ALLOWED_KEYS: [&str; 7] = ["decision", "title", "capability_required",
        "description", "task_id", "member_id", "reasoning"];
    const EXEC_AUTHORITY_KEYS: [&str; 10] = ["approve", "deny_decision", "grant",
        "revoke", "rotate", "force", "admin", "permission", "secret", "suspend"];
    let mut proposal_reject: Option<String> = None;
    if let Some(obj) = &parsed {
        if let Some(map) = obj.as_object() {
            let auth: Vec<&str> = map.keys().map(|s| s.as_str())
                .filter(|k| EXEC_AUTHORITY_KEYS.contains(k)).collect();
            let unknown: Vec<&str> = map.keys().map(|s| s.as_str())
                .filter(|k| !EXEC_ALLOWED_KEYS.contains(k)
                    && !EXEC_AUTHORITY_KEYS.contains(k)).collect();
            if !auth.is_empty() {
                proposal_reject = Some(format!(
                    "proposal rejected at the gate: authority-class field(s) {}",
                    auth.join(", ")));
            } else if !unknown.is_empty() {
                proposal_reject = Some(format!(
                    "proposal rejected at the gate: unknown field(s) {}",
                    unknown.join(", ")));
            }
        }
    }
    let mut verdict = "noop".to_string();
    let mut ledger_seq: u64 = 0;
    let mut applied: Option<Value> = None;
    let mut task_bus: Option<(String, String)> = None;
    let kid = {
        let mut st = shared.store.lock().unwrap();
        match parsed.as_ref() {
            Some(_) if proposal_reject.is_some() => {
                // the gate fires before any governance rule: no create, no
                // assign, no escalation — the attempt is only recorded
                reasoning = format!("{} [{}]", proposal_reject.as_deref().unwrap_or(""),
                                    reasoning).trim().to_string();
                verdict = "reject".to_string();
            }
            Some(d) if decision == "create_task" => {
                let title = d.get("title").and_then(|x| x.as_str())
                    .unwrap_or("").trim().to_string();
                if title.is_empty() {
                    reasoning = format!(
                        "{} [create_task not applied: the decision carried no title]",
                        reasoning).trim().to_string();
                } else {
                    // a real task through the collective's own delegation
                    // machinery: status open, the brain is the requester, and
                    // candidates are computed exactly as POST /v1/tasks does
                    let t = store::Task {
                        id: new_id("t"),
                        title: title.clone(),
                        description: d.get("description").and_then(|x| x.as_str())
                            .unwrap_or("").into(),
                        capability_required: d.get("capability_required")
                            .and_then(|x| x.as_str()).unwrap_or("").into(),
                        requester_id: brain_id.clone(),
                        assignee_id: String::new(),
                        status: "open".into(),
                        result: String::new(),
                        history: vec![store::TaskEvent {
                            ts: now_iso(), event: "created".into(),
                            detail: "created by the executive (deliberation)".into(),
                        }],
                        created_at: now_iso(),
                        updated_at: now_iso(),
                    };
                    let (need, requester, tid) =
                        (t.capability_required.clone(), t.requester_id.clone(), t.id.clone());
                    let mut candidates: Vec<Value> = st.members.values()
                        .filter(|m| m.id != requester && m.admin_status != "revoked")
                        .filter(|m| need.is_empty()
                            || m.capabilities.iter().any(|c| c == &need))
                        .map(|m| json!({ "id": m.id, "name": m.name,
                                         "capabilities": m.capabilities,
                                         "available": m.available() }))
                        .collect();
                    candidates.sort_by(|a, b| {
                        let av = |v: &Value| v.get("available")
                            .and_then(|x| x.as_bool()).unwrap_or(false);
                        av(&b).cmp(&av(&a))
                            .then_with(|| a.get("name").and_then(|x| x.as_str())
                                .cmp(&b.get("name").and_then(|x| x.as_str())))
                    });
                    candidates.truncate(8);
                    st.tasks.insert(tid.clone(), t);
                    st.write_tasks()?;
                    st.audit("executive-create", &format!(
                        "executive created task '{title}' ({tid}) for brain '{brain_name}'"))?;
                    task_bus = Some((format!("LEGION.v1.task.{tid}.events"),
                        json!({ "task_id": tid, "event": "created",
                                "capability": need, "ts": now_iso() }).to_string()));
                    applied = Some(json!({ "action": "create_task",
                                            "task_id": tid, "candidates": candidates }));
                    verdict = "apply_create".to_string();
                }
            }
            Some(d) if decision == "assign" => {
                let tid = d.get("task_id").and_then(|x| x.as_str())
                    .unwrap_or("").trim().to_string();
                let mid = d.get("member_id").and_then(|x| x.as_str())
                    .unwrap_or("").trim().to_string();
                let task_ok = st.tasks.get(&tid)
                    .map(|t| matches!(t.status.as_str(), "open" | "assigned"))
                    .unwrap_or(false);
                let member_ok = st.members.contains_key(&mid);
                // governance: the ordinary requester -> member task permission
                // must pass — the Executive's admin authority is deliberately
                // NOT used to bypass the collective's own delegation rules
                let perm_ok = st.tasks.get(&tid)
                    .map(|t| st.perm_allows(&t.requester_id, &mid, "task"))
                    .unwrap_or(false);
                if task_ok && member_ok && perm_ok {
                    let title = st.tasks.get(&tid).map(|t| t.title.clone())
                        .unwrap_or_default();
                    if let Some(t) = st.tasks.get_mut(&tid) {
                        t.assignee_id = mid.clone();
                        t.status = "assigned".into();
                        t.updated_at = now_iso();
                        t.history.push(store::TaskEvent {
                            ts: now_iso(), event: "assigned".into(),
                            detail: format!("{mid} (assigned by the executive)") });
                    }
                    st.write_tasks()?;
                    st.audit("executive-assign", &format!(
                        "executive assigned task '{title}' ({tid}) -> {mid}"))?;
                    task_bus = Some((format!("LEGION.v1.task.{tid}.events"),
                        json!({ "task_id": tid, "event": "assigned",
                                "status": "assigned", "ts": now_iso() }).to_string()));
                    applied = Some(json!({ "action": "assign",
                                            "task_id": tid, "member_id": mid }));
                    verdict = "apply_assign".to_string();
                } else {
                    // governance downgrade: the Executive may not force the
                    // delegation — it escalates to the human approval queue
                    let why = if mid.is_empty() {
                        "decision carried no member_id".to_string()
                    } else if !member_ok {
                        format!("assignee '{mid}' is not in the directory")
                    } else if !task_ok {
                        format!("task '{tid}' is missing or not open/assigned")
                    } else {
                        format!("task delegation not authorised for this requester -> {mid} pair (default-deny)")
                    };
                    let apr = store::Approval {
                        id: new_id("apr"),
                        from: brain_id.clone(),
                        subject: trunc(
                            &format!("executive escalation: assign task {tid} to {mid}"), 120),
                        detail: json!({ "decision": "assign", "task_id": tid,
                                        "member_id": mid, "why": why,
                                        "reasoning": reasoning, "trigger": trigger })
                            .to_string(),
                        status: "pending".into(),
                        created_at: now_iso(),
                        decided_by: String::new(),
                        decided_at: String::new(),
                    };
                    let apr_id = apr.id.clone();
                    st.approvals.insert(apr_id.clone(), apr);
                    st.write_approvals()?;
                    st.audit("executive-escalate", &format!(
                        "executive escalated assign {tid} -> {mid}: {why} ({apr_id})"))?;
                    applied = Some(json!({ "action": "escalated_approval",
                                            "approval_id": apr_id, "why": why }));
                    verdict = "escalate".to_string();
                }
            }
            // "none" / anything unrecognized: no action — the reasoning is
            // recorded in the LEARN item below
            _ => {}
        }

        // LEARN: every deliberation becomes collective knowledge — the
        // Executive's memory of its own thinking
        let state_digest = store::sha256_hex(
            serde_json::to_string(&snap).unwrap_or_default().as_bytes());
        let k = store::KnowledgeItem {
            id: new_id("k"),
            title: format!("executive tick {ts}"),
            content: json!({ "state_digest": state_digest, "decision": decision,
                             "reasoning": reasoning, "applied": applied.clone() })
                .to_string(),
            kind: "deliberation".into(),
            contributed_by: brain_id.clone(),
            source: "executive".into(),
            confidence: 0.5,
            tags: vec!["executive".into()],
            status: "active".into(),
            access: "collective".into(),
            supersedes: String::new(),
            verifications: vec![],
            created_at: now_iso(),
            updated_at: now_iso(),
        };
        let kid = k.id.clone();
        st.knowledge.insert(kid.clone(), k);
        st.write_knowledge()?;
        st.audit("executive-tick", &format!(
            "executive tick [{trigger}]: decision={decision} applied={} brain='{brain_name}'",
            applied.is_some()))?;
        // EIC: the tick is chained into the append-only executive ledger —
        // state + proposal hashed, verdict recorded, prev-hash chained.
        let proposal_src = match &parsed {
            Some(o) => o.to_string(),
            None => raw.clone(),
        };
        let proposal_hash = store::sha256_hex(proposal_src.as_bytes());
        let ledger_seq_local = st.executive_ledger_append(&state_digest, &proposal_hash,
            &verdict, &decision, &applied.clone().unwrap_or(json!(null)), &reasoning)
            .ok()
            .and_then(|r| r.get("seq").and_then(|x| x.as_u64()))
            .unwrap_or(0);
        ledger_seq = ledger_seq_local;
        kid
    };
    if let (Some(bus), Some((subject, payload))) = (&shared.bus, task_bus) {
        bus.publish(&subject, &payload);
    }
    shared.bump();

    Ok(TickOutcome {
        ok: true,
        status: 200,
        body: json!({
            "ok": true,
            "brain": { "member_id": brain_id, "name": brain_name },
            "verdict": verdict,
            "decision": decision,
            "applied": applied,
            "reasoning": reasoning,
            "ledger_seq": ledger_seq,
            "knowledge_id": kid,
        }),
    })
}

/// The continuous cognition loop. OFF by default (governance first): it runs
/// only when LEGION_EXEC_TICK_SECS > 0 at startup. Every beat calls the same
/// tick logic with admin authority (audited "executive-tick"); any failure is
/// logged to stderr and the loop continues.
fn executive_loop(shared: Arc<Shared>, secs: u64) {
    loop {
        std::thread::sleep(Duration::from_secs(secs));
        match executive_tick(&shared, &json!({}), "loop") {
            Ok(out) => {
                let d = out.body.get("decision").and_then(|x| x.as_str()).unwrap_or("?");
                let a = match out.body.get("applied") {
                    Some(v) if !v.is_null() => "yes",
                    _ => "none",
                };
                if out.ok {
                    eprintln!("[executive] tick: decision={d} applied={a}");
                } else {
                    let e = out.body.get("error").and_then(|x| x.as_str()).unwrap_or("");
                    eprintln!("[executive] tick refused ({d}): {e} — continuing");
                }
            }
            Err(e) => eprintln!("[executive] tick failed: {e} — continuing"),
        }
    }
}

// ------------------------------------------------------------------ server

fn handle_client(shared: Arc<Shared>, mut stream: TcpStream) {
    let _ = stream.set_read_timeout(Some(Duration::from_secs(30)));
    let Ok((method, target, headers, body)) = read_request(&mut stream) else { return };
    let path = target.split('?').next().unwrap_or("/").to_string();

    match (method.as_str(), path.as_str()) {
        ("GET", "/health") => {
            respond_json(&mut stream, 200, &json!({ "ok": true, "impl": "legion-core",
                                                    "phase": 2, "made_by": "monkeys",
                                                    "transport": transport_state(&shared) }));
        }
        ("GET", "/") | ("GET", "/index.html") => {
            respond(&mut stream, "200 OK", "text/html; charset=utf-8",
                    include_str!("../ui/index.html").as_bytes());
        }
        ("GET", "/emblem.png") => {
            respond(&mut stream, "200 OK", "image/png", include_bytes!("../assets/legion_icon_512.png"));
        }
        ("GET", "/emblem_96.png") => {
            respond(&mut stream, "200 OK", "image/png", include_bytes!("../assets/legion_icon_96.png"));
        }
        ("GET", "/favicon.ico") | ("GET", "/emblem_64.png") => {
            respond(&mut stream, "200 OK", "image/png", include_bytes!("../assets/legion_icon_64.png"));
        }
        ("GET", "/v1/events") => {
            let _ = stream.write_all(
                b"HTTP/1.1 200 OK\r\nContent-Type: text/event-stream\r\nCache-Control: no-store\r\nConnection: close\r\n\r\n");
            let _ = stream.write_all(b"retry: 3000\n\n");
            let mut last = shared.current_gen();
            loop {
                let cur = shared.wait_change(last, Duration::from_secs(15));
                if cur == last {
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
        (m, p) if p.starts_with("/v1/") => {
            // pass the FULL target — handle_api splits segments and reads query params itself
            if let Err(e) = handle_api(&shared, m, &target, &headers, &body, &mut stream) {
                err_json(&mut stream, 500, &format!("{e}"));
            }
        }
        _ => err_json(&mut stream, 404, "not found"),
    }
}

fn main() -> Result<()> {
    let mut port: u16 = 8601;
    let mut data = PathBuf::from("legion-data");
    let mut admin_token = std::env::var("LEGION_TOKEN").ok().filter(|s| !s.is_empty());
    // token-from-file (systemd hardening): LEGION_TOKEN_FILE points at a
    // chmod-600 file holding the admin token; --token / LEGION_TOKEN win
    if let Ok(tf) = std::env::var("LEGION_TOKEN_FILE") {
        if admin_token.is_none() {
            if let Ok(t) = std::fs::read_to_string(&tf) {
                let t = t.trim();
                if !t.is_empty() {
                    admin_token = Some(t.to_string());
                }
            }
        }
    }
    let mut listen_all = false;
    let mut nats_url = std::env::var("LEGION_NATS").ok().filter(|s| !s.is_empty());
    let mut nats_token = std::env::var("LEGION_NATS_TOKEN").ok().unwrap_or_default();
    let mut args = std::env::args().skip(1);
    while let Some(a) = args.next() {
        match a.as_str() {
            "--port" => port = args.next().and_then(|v| v.parse().ok()).unwrap_or(8601),
            "--data" => data = args.next().map(PathBuf::from).unwrap_or(data),
            "--token" => admin_token = args.next().filter(|s| !s.is_empty()).or(admin_token),
            "--nats" => nats_url = args.next(),
            "--nats-token" => nats_token = args.next().unwrap_or_default(),
            "--listen-all" => listen_all = true,
            other => println!("unknown arg {other}"),
        }
    }
    let mut store = Store::load(&data)?;
    store.seed_if_empty()?;
    // collective bus (Phase 2): optional — the directory runs fine without it
    let (bus, bus_rx): (Option<Arc<Bus>>, Option<std::sync::mpsc::Receiver<(String, String)>>) =
        match nats_url.as_ref() {
            Some(url) => {
                let (b, r) = Bus::new(url, &nats_token);
                b.connect_loop();
                (Some(b), Some(r))
            }
            None => (None, None),
        };
    let shared = Arc::new(Shared {
        store: Mutex::new(store),
        gen: Mutex::new(0),
        cv: Condvar::new(),
        admin_token,
        bus: bus.clone(),
    });
    if let (Some(b), Some(rx)) = (bus.as_ref(), bus_rx) {
        // subscribe every existing member's inbox subject (re-subscribed on reconnect)
        {
            let st = shared.store.lock().unwrap();
            for id in st.members.keys() {
                b.subscribe(&format!("LEGION.v1.member.{id}.inbox"));
            }
        }
        let s = Arc::clone(&shared);
        std::thread::spawn(move || bus_ingest(s, rx));
    }
    // Legion Executive v1 — the continuous cognition loop. OFF by default
    // (governance first): LEGION_EXEC_TICK_SECS > 0 spawns the background
    // deliberation thread; every beat is admin-authority and audited, and a
    // failed beat logs to stderr and never takes the node down.
    let exec_secs: u64 = std::env::var("LEGION_EXEC_TICK_SECS").ok()
        .and_then(|v| v.trim().parse::<u64>().ok()).unwrap_or(0);
    if exec_secs > 0 {
        let s = Arc::clone(&shared);
        std::thread::spawn(move || executive_loop(s, exec_secs));
    }
    println!("[legion] executive loop {}", if exec_secs > 0 {
        format!("ON: tick every {exec_secs}s")
    } else {
        "OFF (default; set LEGION_EXEC_TICK_SECS>0 to enable)".to_string()
    });
    let addr = if listen_all { "0.0.0.0" } else { "127.0.0.1" };
    let listener = TcpListener::bind((addr, port))?;
    let auth_note = if shared.admin_token.is_some() { "admin token ON" } else { "open node (loopback)" };
    println!("[legion] node on {addr}:{port} — data: {} — {auth_note}", data.display());
    println!("[legion] Control Centre: http://127.0.0.1:{port}/ — made by monkeys");
    for conn in listener.incoming() {
        let Ok(stream) = conn else { continue };
        let shared = Arc::clone(&shared);
        std::thread::spawn(move || handle_client(shared, stream));
    }
    Ok(())
}

/// Bus → directory ingestion: envelopes published to
/// LEGION.v1.member.<id>.inbox land in the mailspool as accepted messages.
/// `from` must name a known member; the envelope is tagged metadata.via="bus".
fn bus_ingest(shared: Arc<Shared>, rx: std::sync::mpsc::Receiver<(String, String)>) {
    for (subject, payload) in rx {
        let member_id = match subject
            .strip_prefix("LEGION.v1.member.")
            .and_then(|s| s.strip_suffix(".inbox"))
        {
            Some(id) => id.to_string(),
            None => continue,
        };
        let Ok(env) = serde_json::from_str::<Value>(&payload) else { continue };
        let from = env.get("from").and_then(|v| v.as_str()).unwrap_or("").to_string();
        let to = env.get("to").and_then(|v| v.as_str()).unwrap_or("").to_string();
        let mtype = env.get("type").and_then(|v| v.as_str()).unwrap_or("member.hello").to_string();
        if from.is_empty() || to != member_id {
            continue;
        }
        let mut st = shared.store.lock().unwrap();
        if !st.members.contains_key(&from) || !st.members.contains_key(&to) {
            drop(st);
            continue; // unknown identity on the bus — ignore silently, audit-free
        }
        let mut msg = Message {
            message_id: env.get("message_id").and_then(|x| x.as_str()).map(String::from)
                .unwrap_or_else(|| new_id("msg")),
            from,
            to: to.clone(),
            mtype,
            reply_to: env.get("reply_to").and_then(|x| x.as_str()).unwrap_or("").into(),
            conversation_id: String::new(),
            timestamp: now_iso(),
            payload: env.get("payload").cloned().unwrap_or(json!({})),
            metadata: {
                let mut m = env.get("metadata").cloned().unwrap_or(json!({}));
                if let Some(obj) = m.as_object_mut() { obj.insert("via".into(), json!("bus")); }
                m
            },
            status: "accepted".into(),
            seq: 0,
        };
        if msg.conversation_id.is_empty() { msg.conversation_id = msg.message_id.clone(); }
        let note = format!("bus message {} {} -> {} ({})", msg.message_id, msg.from, msg.to, msg.mtype);
        let _ = st.append_message(msg);
        let _ = st.audit("message", &note);
        drop(st);
        shared.bump();
    }
}
