//! MCP (Model Context Protocol) client — stdio and streamable-HTTP transports.
//!
//! Config lives in ~/.minion/mcp.json:
//!   {"servers": [{"name": "fetch", "transport": "stdio", "command": "uvx",
//!                 "args": ["mcp-server-fetch"], "env": {}, "enabled": true},
//!                {"name": "remote", "transport": "http", "url": "https://host/mcp",
//!                 "enabled": true}]}
//!
//! Discovered tools are exposed to the model as mcp__<server>__<tool> and
//! routed back through tools/call. Server→client requests (sampling, roots)
//! are politely refused with method-not-found so servers never hang on us.

use anyhow::Result;
use serde_json::{json, Value};
use std::collections::HashMap;
use std::io::{BufRead, BufReader, Write};
use std::path::{Path, PathBuf};
use std::sync::mpsc;
use std::sync::{Arc, Mutex};
use std::time::Duration;

pub const INIT_TIMEOUT_SECS: u64 = 20;
pub const CALL_TIMEOUT_SECS: u64 = 120;
const PROTOCOL_VERSION: &str = "2025-06-18";

#[derive(Clone, Debug)]
pub struct McpServerDef {
    pub name: String,
    pub transport: String, // "stdio" | "http"
    pub command: Option<String>,
    pub args: Vec<String>,
    pub env: HashMap<String, String>,
    pub url: Option<String>,
    pub enabled: bool,
}

impl McpServerDef {
    pub fn from_json(v: &Value) -> Option<McpServerDef> {
        let name = v.get("name")?.as_str()?.to_string();
        if name.is_empty() {
            return None;
        }
        Some(McpServerDef {
            name,
            transport: match v.get("transport").and_then(|t| t.as_str()) {
                Some("http") => "http".to_string(),
                _ => "stdio".to_string(),
            },
            command: v.get("command").and_then(|c| c.as_str()).map(String::from),
            args: v
                .get("args")
                .and_then(|a| a.as_array())
                .map(|a| {
                    a.iter()
                        .filter_map(|x| x.as_str().map(String::from))
                        .collect()
                })
                .unwrap_or_default(),
            env: v
                .get("env")
                .and_then(|e| e.as_object())
                .map(|o| {
                    o.iter()
                        .filter_map(|(k, v)| {
                            v.as_str().map(|s| (k.clone(), s.to_string()))
                        })
                        .collect()
                })
                .unwrap_or_default(),
            url: v.get("url").and_then(|u| u.as_str()).map(String::from),
            enabled: v.get("enabled").and_then(|e| e.as_bool()).unwrap_or(true),
        })
    }

    pub fn to_json(&self) -> Value {
        json!({
            "name": self.name,
            "transport": self.transport,
            "command": self.command,
            "args": self.args,
            "env": self.env,
            "url": self.url,
            "enabled": self.enabled,
        })
    }
}

#[derive(Clone, Debug)]
pub struct McpTool {
    pub server: String,
    pub name: String,
    pub description: String,
    pub schema: Value,
}

fn mcp_path(minion_home: &Path) -> PathBuf {
    minion_home.join("mcp.json")
}

pub fn load_config(minion_home: &Path) -> Vec<McpServerDef> {
    let path = mcp_path(minion_home);
    if let Ok(text) = std::fs::read_to_string(&path) {
        if let Ok(v) = serde_json::from_str::<Value>(&text) {
            if let Some(items) = v.get("servers").and_then(|s| s.as_array()) {
                return items.iter().filter_map(McpServerDef::from_json).collect();
            }
        }
    }
    Vec::new()
}

pub fn save_config(minion_home: &Path, servers: &[McpServerDef]) -> Result<()> {
    std::fs::create_dir_all(minion_home)?;
    let path = mcp_path(minion_home);
    let data = json!({"servers": servers.iter().map(|s| s.to_json()).collect::<Vec<_>>()});
    let tmp = path.with_extension("json.tmp");
    std::fs::write(&tmp, serde_json::to_string_pretty(&data)?)?;
    std::fs::rename(&tmp, &path)?;
    Ok(())
}

// ---------------------------------------------------------------------------
// transports

enum Conn {
    Stdio(StdioConn),
    Http(HttpConn),
}

impl Conn {
    fn request(&mut self, method: &str, params: Value, timeout_secs: u64) -> Result<Value, String> {
        match self {
            Conn::Stdio(c) => c.request(method, params, timeout_secs),
            Conn::Http(c) => c.request(method, params, timeout_secs),
        }
    }
    fn notify(&mut self, method: &str, params: Value) -> Result<(), String> {
        match self {
            Conn::Stdio(c) => c.notify(method, params),
            Conn::Http(c) => c.notify(method, params),
        }
    }
}

struct StdioConn {
    child: std::process::Child,
    stdin: Arc<Mutex<std::process::ChildStdin>>,
    rx: mpsc::Receiver<Value>,
    next_id: u64,
}

impl StdioConn {
    fn spawn(def: &McpServerDef) -> Result<StdioConn, String> {
        let command = def.command.as_deref().filter(|c| !c.is_empty()).ok_or_else(|| {
            format!("stdio server '{}' has no command", def.name)
        })?;
        const CREATE_NO_WINDOW: u32 = 0x0800_0000;
        let mut cmd = std::process::Command::new(command);
        cmd.args(&def.args)
            .stdin(std::process::Stdio::piped())
            .stdout(std::process::Stdio::piped())
            .stderr(std::process::Stdio::piped());
        for (k, v) in &def.env {
            cmd.env(k, v);
        }
        #[cfg(target_os = "windows")]
        {
            use std::os::windows::process::CommandExt;
            cmd.creation_flags(CREATE_NO_WINDOW);
        }
        let mut child = cmd.spawn().map_err(|e| format!("spawn {}: {}", command, e))?;

        let stdin = Arc::new(Mutex::new(child.stdin.take().ok_or("no stdin")?));
        let stdout = child.stdout.take().ok_or("no stdout")?;
        let stderr = child.stderr.take();

        // Drain stderr so chatty servers can't deadlock on a full pipe.
        if let Some(mut err) = stderr {
            std::thread::spawn(move || {
                let mut buf = String::new();
                let _ = std::io::Read::read_to_string(&mut err, &mut buf);
            });
        }

        let (tx, rx) = mpsc::channel::<Value>();
        let writer = Arc::clone(&stdin);
        std::thread::spawn(move || {
            let reader = BufReader::new(stdout);
            for line in reader.lines() {
                let Ok(line) = line else { break };
                let Ok(v) = serde_json::from_str::<Value>(&line) else { continue };
                let is_request = v.get("method").is_some() && v.get("id").is_some();
                if is_request {
                    // Refuse server→client requests (sampling/roots) so the
                    // server never waits on us; never forwarded downstream.
                    let id = v.get("id").cloned().unwrap_or(Value::Null);
                    let resp = json!({
                        "jsonrpc": "2.0", "id": id,
                        "error": {"code": -32601, "message": "minion: method not supported"},
                    });
                    if let Ok(mut w) = writer.lock() {
                        let _ = writeln!(w, "{}", resp);
                        let _ = w.flush();
                    }
                    continue;
                }
                if v.get("method").is_some() {
                    continue; // notification — ignore
                }
                if tx.send(v).is_err() {
                    break;
                }
            }
        });

        Ok(StdioConn { child, stdin, rx, next_id: 0 })
    }

    fn request(&mut self, method: &str, params: Value, timeout_secs: u64) -> Result<Value, String> {
        self.next_id += 1;
        let id = self.next_id;
        let req = json!({"jsonrpc": "2.0", "id": id, "method": method, "params": params});
        {
            let mut w = self.stdin.lock().map_err(|_| "stdin lock poisoned")?;
            writeln!(w, "{}", req).map_err(|e| format!("write to {}: {}", method, e))?;
            w.flush().map_err(|e| format!("flush: {}", e))?;
        }
        let deadline = Duration::from_secs(timeout_secs);
        let started = std::time::Instant::now();
        loop {
            let remaining = deadline.checked_sub(started.elapsed()).ok_or_else(|| {
                format!("{} timed out after {}s", method, timeout_secs)
            })?;
            match self.rx.recv_timeout(remaining) {
                Ok(v) => {
                    if v.get("id") == Some(&json!(id)) {
                        if let Some(err) = v.get("error") {
                            let msg = err
                                .get("message")
                                .and_then(|m| m.as_str())
                                .unwrap_or("unknown MCP error");
                            return Err(format!("{} failed: {}", method, msg));
                        }
                        return Ok(v.get("result").cloned().unwrap_or(Value::Null));
                    }
                    // stale response to an older id — drop it
                }
                Err(mpsc::RecvTimeoutError::Timeout) => {
                    return Err(format!("{} timed out after {}s", method, timeout_secs));
                }
                Err(mpsc::RecvTimeoutError::Disconnected) => {
                    return Err(format!("server closed the stream during {}", method));
                }
            }
        }
    }

    fn notify(&mut self, method: &str, params: Value) -> Result<(), String> {
        let note = json!({"jsonrpc": "2.0", "method": method, "params": params});
        let mut w = self.stdin.lock().map_err(|_| "stdin lock poisoned")?;
        writeln!(w, "{}", note).map_err(|e| format!("write {}: {}", method, e))?;
        w.flush().map_err(|e| format!("flush: {}", e))?;
        Ok(())
    }
}

impl Drop for StdioConn {
    fn drop(&mut self) {
        let _ = self.child.kill();
        let _ = self.child.wait();
    }
}

struct HttpConn {
    url: String,
    agent: ureq::Agent,
    session: Option<String>,
    next_id: u64,
}

impl HttpConn {
    fn connect(url: &str) -> Result<HttpConn, String> {
        Ok(HttpConn {
            url: url.to_string(),
            agent: ureq::AgentBuilder::new()
                .timeout_connect(Duration::from_secs(10))
                .build(),
            session: None,
            next_id: 0,
        })
    }

    fn send(&mut self, body: &Value, timeout_secs: u64) -> Result<ureq::Response, String> {
        let mut req = self
            .agent
            .post(&self.url)
            .set("Content-Type", "application/json")
            .set("Accept", "application/json, text/event-stream")
            .timeout(Duration::from_secs(timeout_secs));
        if let Some(s) = &self.session {
            req = req.set("Mcp-Session-Id", s);
        }
        match req.send_json(body) {
            Ok(resp) => {
                if let Some(sid) = resp.header("Mcp-Session-Id") {
                    self.session = Some(sid.to_string());
                }
                Ok(resp)
            }
            Err(ureq::Error::Status(code, resp)) => {
                let body = resp.into_string().unwrap_or_default();
                Err(format!("HTTP {} from MCP server: {}", code, truncate(&body, 300)))
            }
            Err(e) => Err(format!("connection error: {}", e)),
        }
    }

    fn request(&mut self, method: &str, params: Value, timeout_secs: u64) -> Result<Value, String> {
        self.next_id += 1;
        let id = self.next_id;
        let body = json!({"jsonrpc": "2.0", "id": id, "method": method, "params": params});
        let resp = self.send(&body, timeout_secs)?;
        let ct = resp.content_type().to_string();
        if ct.contains("text/event-stream") {
            let reader = BufReader::new(resp.into_reader());
            for line in reader.lines() {
                let Ok(line) = line else { break };
                let line = line.trim_end_matches(['\r', '\n']);
                let Some(data) = line.strip_prefix("data:") else { continue };
                let Ok(v) = serde_json::from_str::<Value>(data.trim_start()) else { continue };
                if v.get("id") == Some(&json!(id)) {
                    if let Some(err) = v.get("error") {
                        let msg = err.get("message").and_then(|m| m.as_str()).unwrap_or("unknown MCP error");
                        return Err(format!("{} failed: {}", method, msg));
                    }
                    return Ok(v.get("result").cloned().unwrap_or(Value::Null));
                }
            }
            Err(format!("{}: SSE stream ended without a response", method))
        } else {
            let v: Value = resp
                .into_json()
                .map_err(|e| format!("bad JSON from MCP server: {}", e))?;
            if let Some(err) = v.get("error") {
                let msg = err.get("message").and_then(|m| m.as_str()).unwrap_or("unknown MCP error");
                return Err(format!("{} failed: {}", method, msg));
            }
            Ok(v.get("result").cloned().unwrap_or(Value::Null))
        }
    }

    fn notify(&mut self, method: &str, params: Value) -> Result<(), String> {
        let body = json!({"jsonrpc": "2.0", "method": method, "params": params});
        self.send(&body, 15).map(|_| ())
    }
}

fn truncate(s: &str, max: usize) -> String {
    if s.chars().count() <= max {
        s.to_string()
    } else {
        format!("{}…", s.chars().take(max).collect::<String>())
    }
}

fn connect(def: &McpServerDef) -> Result<Conn, String> {
    let mut conn = match def.transport.as_str() {
        "http" => {
            let url = def.url.clone().ok_or_else(|| format!("http server '{}' has no url", def.name))?;
            Conn::Http(HttpConn::connect(&url)?)
        }
        _ => Conn::Stdio(StdioConn::spawn(def)?),
    };
    conn.request(
        "initialize",
        json!({
            "protocolVersion": PROTOCOL_VERSION,
            "capabilities": {},
            "clientInfo": {"name": "minion-rs", "version": "0.1.0"},
        }),
        INIT_TIMEOUT_SECS,
    )?;
    conn.notify("notifications/initialized", json!({}))?;
    Ok(conn)
}

fn fetch_tools(conn: &mut Conn, server: &str) -> Result<Vec<McpTool>, String> {
    let result = conn.request("tools/list", json!({}), INIT_TIMEOUT_SECS)?;
    let mut out = Vec::new();
    if let Some(items) = result.get("tools").and_then(|t| t.as_array()) {
        for item in items {
            let name = item.get("name").and_then(|n| n.as_str()).unwrap_or("");
            if name.is_empty() {
                continue;
            }
            out.push(McpTool {
                server: server.to_string(),
                name: name.to_string(),
                description: item
                    .get("description")
                    .and_then(|d| d.as_str())
                    .unwrap_or("")
                    .to_string(),
                schema: item
                    .get("inputSchema")
                    .cloned()
                    .unwrap_or_else(|| json!({"type": "object", "properties": {}})),
            });
        }
    }
    Ok(out)
}

// ---------------------------------------------------------------------------
// manager

pub struct Manager {
    pub clients: Vec<McpClient>,
    pub statuses: Vec<Value>, // latest status per configured server, for the GUI
}

pub struct McpClient {
    pub def: McpServerDef,
    pub conn: Conn,
    pub tools: Vec<McpTool>,
}

impl Manager {
    pub fn new() -> Self {
        Manager { clients: Vec::new(), statuses: Vec::new() }
    }

    /// Best-effort connect of every enabled server; records status, never fails.
    pub fn connect_all(&mut self, defs: &[McpServerDef]) {
        for def in defs {
            let status = match self.connect_one(def) {
                Ok(n) => json!({"name": def.name, "ok": true, "tools": n, "error": Value::Null}),
                Err(e) => json!({"name": def.name, "ok": false, "tools": 0, "error": e}),
            };
            self.record_status(status);
        }
    }

    fn record_status(&mut self, status: Value) {
        let name = status.get("name").and_then(|n| n.as_str()).unwrap_or("").to_string();
        self.statuses.retain(|s| s.get("name").and_then(|n| n.as_str()) != Some(name.as_str()));
        self.statuses.push(status);
    }

    fn connect_one(&mut self, def: &McpServerDef) -> Result<usize, String> {
        self.disconnect(&def.name);
        let mut conn = connect(def)?;
        let tools = fetch_tools(&mut conn, &def.name)?;
        let n = tools.len();
        self.clients.push(McpClient { def: def.clone(), conn, tools });
        Ok(n)
    }

    /// Reconnect (or disconnect when disabled) one server; returns status Value.
    pub fn reconnect(&mut self, def: &McpServerDef) -> Value {
        if !def.enabled {
            self.disconnect(&def.name);
            let status = json!({"name": def.name, "ok": false, "tools": 0, "error": "disabled"});
            self.record_status(status.clone());
            return status;
        }
        let status = match self.connect_one(def) {
            Ok(n) => json!({"name": def.name, "ok": true, "tools": n, "error": Value::Null}),
            Err(e) => json!({"name": def.name, "ok": false, "tools": 0, "error": e}),
        };
        self.record_status(status.clone());
        status
    }

    pub fn disconnect(&mut self, name: &str) {
        self.clients.retain(|c| c.def.name != name);
    }

    /// All discovered tools, names mcp__<server>__<tool>, as model-facing
    /// function schemas.
    pub fn tool_schemas(&self) -> Vec<Value> {
        let mut out = Vec::new();
        for client in &self.clients {
            for t in &client.tools {
                let full = format!("mcp__{}__{}", t.server, t.name);
                let desc = if t.description.is_empty() {
                    format!("[MCP tool from server '{}']", t.server)
                } else {
                    format!("[MCP:{}] {}", t.server, t.description)
                };
                let schema = if t.schema.get("type").is_some() {
                    t.schema.clone()
                } else {
                    json!({"type": "object", "properties": {}})
                };
                out.push(json!({
                    "type": "function",
                    "function": {"name": full, "description": desc, "parameters": schema},
                }));
            }
        }
        out
    }

    pub fn needs_approval(full_name: &str) -> bool {
        full_name.starts_with("mcp__")
    }

    /// Route mcp__<server>__<tool> to its server via tools/call.
    pub fn call(&mut self, full_name: &str, args: &Value) -> Result<String, String> {
        let rest = full_name
            .strip_prefix("mcp__")
            .ok_or_else(|| "not an mcp tool".to_string())?;
        let (server, tool) = rest
            .split_once("__")
            .ok_or_else(|| format!("malformed mcp tool name: {}", full_name))?;
        let idx = self
            .clients
            .iter()
            .position(|c| c.def.name == server)
            .ok_or_else(|| format!("MCP server '{}' is not connected", server))?;
        let client = &mut self.clients[idx];
        let result = client
            .conn
            .request("tools/call", json!({"name": tool, "arguments": args}), CALL_TIMEOUT_SECS)?;
        let mut text = String::new();
        if let Some(items) = result.get("content").and_then(|c| c.as_array()) {
            for item in items {
                match item.get("type").and_then(|t| t.as_str()).unwrap_or("") {
                    "text" => {
                        if let Some(t) = item.get("text").and_then(|t| t.as_str()) {
                            if !text.is_empty() {
                                text.push('\n');
                            }
                            text.push_str(t);
                        }
                    }
                    "resource" => {
                        if let Some(uri) = item.pointer("/resource/uri").and_then(|u| u.as_str()) {
                            if !text.is_empty() {
                                text.push('\n');
                            }
                            text.push_str(&format!("[resource: {}]", uri));
                        }
                    }
                    _ => {}
                }
            }
        }
        if result.get("isError").and_then(|e| e.as_bool()).unwrap_or(false) {
            return Err(if text.is_empty() {
                "tool reported an error".to_string()
            } else {
                text
            });
        }
        if text.is_empty() {
            text = serde_json::to_string(&result).unwrap_or_else(|_| "{}".into());
        }
        Ok(text)
    }

    /// Status rows for the GUI: config + live status merged.
    pub fn status_rows(&self, defs: &[McpServerDef]) -> Vec<Value> {
        defs.iter()
            .map(|def| {
                let live = self
                    .statuses
                    .iter()
                    .find(|s| s.get("name").and_then(|n| n.as_str()) == Some(def.name.as_str()))
                    .cloned()
                    .unwrap_or_else(|| {
                        json!({"name": def.name, "ok": false, "tools": 0, "error": "not tried"})
                    });
                let mut row = def.to_json();
                if let (Some(o), Some(l)) = (row.as_object_mut(), live.as_object()) {
                    for (k, v) in l {
                        if k != "name" {
                            o.insert(k.clone(), v.clone());
                        }
                    }
                }
                row
            })
            .collect()
    }
}
