//! The six tools the model can call, mirroring the original minion's set.
//! v1 deviations from the original: run_bash runs synchronously with a
//! timeout (no setsid/background-log machinery — that's a terminal-REPL
//! feature; the GUI shows output inline instead), and there is no
//! wait_background tool.

use crate::config::{expand_tilde, Config};
use anyhow::{anyhow, Result};
use serde_json::{json, Value};
use std::io::Write;
use std::path::{Path, PathBuf};
use std::process::{Command, Stdio};

pub const SYSTEM_PROMPT: &str = "You are a coding agent working in the user's current directory. \
Use the provided tools to inspect and modify code. Take one concrete step at a time. \
If your runtime does NOT support native tool calls, emit a standalone text-protocol call exactly like: \
[minion_tool_call]{\"name\": \"read_file\", \"arguments\": {\"path\": \"foo.py\"}}[/minion_tool_call] \
Emit nothing before or after a tool call; wait for the Observation. When showing a tool-call example, \
use prose or a code block so it is not a standalone tool call. When the task is done, reply in plain prose.";

pub fn final_answer_tool() -> Value {
    json!({
        "type": "function",
        "function": {
            "name": "final_answer",
            "description": "Return a complete, concise visible answer to the user. Use this when no more tool calls are needed.",
            "parameters": {
                "type": "object",
                "properties": {
                    "answer": {"type": "string", "description": "The complete concise answer to show to the user. Keep it short and do not trail off."},
                    "status": {"type": "string", "enum": ["answered", "blocked"]}
                },
                "required": ["answer"]
            }
        }
    })
}

pub fn tool_schemas() -> Vec<Value> {
    vec![
        json!({"type": "function", "function": {"name": "read_file", "description": "Read a file's contents. Returns lines numbered (1-based, like `cat -n`). Large files return only a window — pass `offset` (1-based start line) and `limit` (max lines, default 400) to page through; a header shows the visible range and total line count.",
            "parameters": {"type": "object", "properties": {"path": {"type": "string"}, "offset": {"type": "integer", "description": "1-based line to start from (default 1)"}, "limit": {"type": "integer", "description": "max lines to return (default 400; <=0 reads to end)"}}, "required": ["path"]}}}),
        json!({"type": "function", "function": {"name": "write_file", "description": "Write (overwrite) a file",
            "parameters": {"type": "object", "properties": {"path": {"type": "string"}, "content": {"type": "string"}}, "required": ["path", "content"]}}}),
        json!({"type": "function", "function": {"name": "edit_file", "description": "Replace one exact occurrence of `old` with `new` in a file. Prefer raw file text; if you paste read_file's numbered lines, the `<n>\\t` line-number prefixes are stripped automatically.",
            "parameters": {"type": "object", "properties": {"path": {"type": "string"}, "old": {"type": "string"}, "new": {"type": "string"}}, "required": ["path", "old", "new"]}}}),
        json!({"type": "function", "function": {"name": "list_dir", "description": "List a directory",
            "parameters": {"type": "object", "properties": {"path": {"type": "string"}}}}}),
        json!({"type": "function", "function": {"name": "run_bash", "description": "Run a shell command (cmd on Windows, sh elsewhere) synchronously with a timeout (default 180s). Output (stdout+stderr) is returned, capped at ~20K chars. For long-running servers/builds, keep the command in the background yourself (e.g. `start /b` on Windows, `&` on Unix) or raise the timeout. Do NOT use `sleep N` as a chaining trick.",
            "parameters": {"type": "object", "properties": {"command": {"type": "string"}, "timeout": {"type": "integer", "description": "seconds before the command is killed (default 180, max 600)"}}, "required": ["command"]}}}),
        final_answer_tool(),
    ]
}

pub fn needs_approval(name: &str) -> bool {
    matches!(name, "write_file" | "edit_file" | "run_bash")
}

/// Static risk classifier (v1 deviation: the original makes a cheap LLM call).
/// Returns (risk_level, rationale).
pub fn classify_risk(name: &str, args: &Value, cwd: &Path) -> (String, String) {
    match name {
        "write_file" | "edit_file" => {
            let path = args
                .get("path")
                .and_then(|p| p.as_str())
                .unwrap_or_default();
            let inside = path_is_inside(path, cwd);
            if inside {
                (
                    "LOW".into(),
                    format!(
                        "modifies {} inside the project directory (reversible via version control)",
                        display_short(path)
                    ),
                )
            } else {
                (
                    "HIGH".into(),
                    format!(
                        "modifies {} OUTSIDE the project directory",
                        display_short(path)
                    ),
                )
            }
        }
        "run_bash" => {
            let cmd = args
                .get("command")
                .and_then(|c| c.as_str())
                .unwrap_or_default();
            let lower = cmd.to_lowercase();
            let destructive = ["rm -rf", "del /s", "rmdir /s", "format ", "mkfs", "dd if=",
                               "shutdown", "reg delete", "remove-item -recurse -force",
                               ": > ", "> /dev/sd"];
            let risky = ["git push", "npm publish", "pip upload", "curl", "Invoke-WebRequest",
                         "chmod 777", "taskkill", "kill ", "drop table", "docker rm", "docker rmi"];
            if destructive.iter().any(|d| lower.contains(d)) {
                ("HIGH".into(), "potentially destructive / hard to reverse".into())
            } else if risky.iter().any(|r| lower.contains(r)) {
                ("MEDIUM".into(), "modifies state outside the working tree".into())
            } else {
                ("LOW".into(), "read-only or trivially reversible".into())
            }
        }
        _ => ("LOW".into(), String::new()),
    }
}

fn display_short(path: &str) -> String {
    let p = path.replace('\\', "/");
    match p.char_indices().rev().nth(24) {
        Some((idx, _)) => format!("…{}", &p[idx..]),
        None => p,
    }
}

fn path_is_inside(path: &str, cwd: &Path) -> bool {
    let p = expand_tilde(path);
    let p = if p.is_absolute() {
        p
    } else {
        cwd.join(p)
    };
    match (p.canonicalize(), cwd.canonicalize()) {
        (Ok(p), Ok(c)) => p.starts_with(&c),
        _ => false,
    }
}

fn resolve_path(path: &str, cwd: &Path) -> PathBuf {
    let p = expand_tilde(path);
    if p.is_absolute() {
        p
    } else {
        cwd.join(p)
    }
}

/// Escape tool-call delimiters so results re-entering model context can't
/// be mistaken for a fresh tool call (the original does the same).
pub fn escape_tool_tags(s: &str) -> String {
    s.replace("[minion_tool_call]", "[minion_tool_call-esc]")
        .replace("[/minion_tool_call]", "[/minion_tool_call-esc]")
}

pub fn execute(cfg: &Config, name: &str, args: &Value) -> Result<String> {
    match name {
        "read_file" => read_file(
            cfg,
            args.get("path").and_then(|p| p.as_str()).unwrap_or_default(),
            args.get("offset").and_then(|o| o.as_i64()).unwrap_or(1),
            args.get("limit").and_then(|l| l.as_i64()).unwrap_or(cfg.read_file_lines as i64),
        ),
        "write_file" => write_file(
            args.get("path").and_then(|p| p.as_str()).unwrap_or_default(),
            args.get("content").and_then(|c| c.as_str()).unwrap_or_default(),
        ),
        "edit_file" => edit_file(
            args.get("path").and_then(|p| p.as_str()).unwrap_or_default(),
            args.get("old").and_then(|o| o.as_str()).unwrap_or_default(),
            args.get("new").and_then(|n| n.as_str()).unwrap_or_default(),
        ),
        "list_dir" => list_dir(args.get("path").and_then(|p| p.as_str()).unwrap_or(".")),
        "run_bash" => run_bash(
            args.get("command").and_then(|c| c.as_str()).unwrap_or_default(),
            args.get("timeout").and_then(|t| t.as_i64()),
            cfg.bash_timeout_secs,
            cfg.tool_result_chars,
        ),
        other => Err(anyhow!("unknown tool: {}", other)),
    }
}

fn read_file(cfg: &Config, path: &str, offset: i64, limit: i64) -> Result<String> {
    if path.is_empty() {
        return Err(anyhow!("read_file: path is required"));
    }
    let full = resolve_path(path, &cfg.cwd);
    let text = std::fs::read_to_string(&full)
        .map_err(|e| anyhow!("could not read {}: {}", full.display(), e))?;
    let lines: Vec<&str> = text.lines().collect();
    let total = lines.len() as i64;
    let start = (offset.max(1) - 1) as usize;
    let limit = if limit <= 0 { usize::MAX } else { limit as usize };
    let end = (start + limit).min(total as usize);
    let mut out = String::new();
    if total == 0 {
        return Ok(format!("{} (empty file)", full.display()));
    }
    out.push_str(&format!(
        "{} | showing lines {}-{} of {}\n",
        full.display(),
        start + 1,
        end,
        total
    ));
    for (i, line) in lines[start..end].iter().enumerate() {
        out.push_str(&format!("{:>6}\t{}\n", start + i + 1, line));
    }
    Ok(out)
}

fn write_file(path: &str, content: &str) -> Result<String> {
    if path.is_empty() {
        return Err(anyhow!("write_file: path is required"));
    }
    let full = expand_tilde(path);
    if let Some(parent) = full.parent() {
        std::fs::create_dir_all(parent)?;
    }
    let tmp = full.with_extension(format!(
        "tmp{}",
        std::time::SystemTime::now()
            .duration_since(std::time::UNIX_EPOCH)
            .map(|d| d.subsec_nanos())
            .unwrap_or(0)
    ));
    std::fs::write(&tmp, content)?;
    std::fs::rename(&tmp, &full)?;
    Ok(format!(
        "wrote {} lines to {}",
        content.lines().count(),
        full.display()
    ))
}

/// Strip `cat -n`-style line-number prefixes if every non-empty line has one.
fn strip_line_numbers(s: &str) -> Option<String> {
    let mut out: Vec<String> = Vec::new();
    let mut saw_any = false;
    for line in s.split('\n') {
        if line.trim().is_empty() {
            out.push(String::new());
            continue;
        }
        let mut cut: Option<usize> = None;
        for (i, c) in line.char_indices() {
            if c == '\t' {
                let prefix = line[..i].trim();
                if !prefix.is_empty() && prefix.chars().all(|d| d.is_ascii_digit()) {
                    cut = Some(i + 1);
                }
                break;
            }
            if !c.is_ascii_digit() {
                break;
            }
        }
        match cut {
            Some(idx) => {
                saw_any = true;
                out.push(line[idx..].to_string());
            }
            None => return None, // one non-numbered line → not numbered input
        }
    }
    if saw_any { Some(out.join("\n")) } else { None }
}

fn edit_file(path: &str, old: &str, new: &str) -> Result<String> {
    if path.is_empty() {
        return Err(anyhow!("edit_file: path is required"));
    }
    if old.is_empty() {
        return Err(anyhow!("edit_file: `old` is required"));
    }
    let full = expand_tilde(path);
    let text = std::fs::read_to_string(&full)
        .map_err(|e| anyhow!("could not read {}: {}", full.display(), e))?;
    let (old, new) = match (strip_line_numbers(old), strip_line_numbers(new)) {
        (Some(o), Some(n)) => (o, n),
        (Some(o), None) => (o, new.to_string()),
        _ => (old.to_string(), new.to_string()),
    };
    let count = text.matches(&old).count();
    if count == 0 {
        return Err(anyhow!("edit_file: `old` not found in {}", full.display()));
    }
    if count > 1 {
        return Err(anyhow!(
            "edit_file: `old` matches {} times in {} — must match exactly once; add more context",
            count,
            full.display()
        ));
    }
    let updated = text.replacen(&old, &new, 1);
    std::fs::write(&full, &updated)?;
    let old_lines = old.lines().count();
    let new_lines = new.lines().count();
    Ok(format!(
        "edited {} ({} → {} lines)",
        full.display(),
        old_lines,
        new_lines
    ))
}

fn list_dir(path: &str) -> Result<String> {
    let full = expand_tilde(path);
    let mut dirs: Vec<String> = Vec::new();
    let mut files: Vec<String> = Vec::new();
    for entry in std::fs::read_dir(&full)?.flatten() {
        let name = entry.file_name().to_string_lossy().to_string();
        let is_dir = entry.file_type().map(|t| t.is_dir()).unwrap_or(false);
        if is_dir {
            dirs.push(format!("{}/", name));
        } else {
            files.push(name);
        }
        if dirs.len() + files.len() >= 2000 {
            break;
        }
    }
    dirs.sort();
    files.sort();
    let mut out = String::new();
    let all: Vec<String> = dirs.into_iter().chain(files).collect();
    if all.is_empty() {
        return Ok(format!("{} (empty directory)", full.display()));
    }
    out.push_str(&format!("{} | {} entries\n", full.display(), all.len()));
    for name in &all {
        out.push_str(&format!("  {}\n", name));
    }
    Ok(out)
}

const CREATE_NO_WINDOW: u32 = 0x0800_0000;

fn run_bash(command: &str, timeout: Option<i64>, default_timeout: u64, cap: usize) -> Result<String> {
    if command.trim().is_empty() {
        return Err(anyhow!("run_bash: command is required"));
    }
    let timeout_secs = timeout
        .filter(|t| *t > 0)
        .map(|t| t.min(600) as u64)
        .unwrap_or(default_timeout);

    #[cfg(target_os = "windows")]
    let mut cmd = {
        let mut c = Command::new("cmd");
        c.arg("/C").arg(command);
        c
    };
    #[cfg(not(target_os = "windows"))]
    let mut cmd = {
        let mut c = Command::new("sh");
        c.arg("-c").arg(command);
        c
    };

    cmd.stdout(Stdio::piped())
        .stderr(Stdio::piped())
        .stdin(Stdio::null());
    #[cfg(target_os = "windows")]
    {
        use std::os::windows::process::CommandExt;
        cmd.creation_flags(CREATE_NO_WINDOW);
    }

    let mut child = cmd.spawn()?;
    let mut stdout_pipe = child.stdout.take();
    let mut stderr_pipe = child.stderr.take();

    let started = std::time::Instant::now();
    let deadline = std::time::Duration::from_secs(timeout_secs);

    // Read both pipes to completion on helper threads so we never deadlock
    // on a full pipe while polling for exit.
    let t_out = std::thread::spawn(move || {
        let mut buf = String::new();
        if let Some(p) = stdout_pipe.as_mut() {
            let _ = std::io::Read::read_to_string(p, &mut buf);
        }
        buf
    });
    let t_err = std::thread::spawn(move || {
        let mut buf = String::new();
        if let Some(p) = stderr_pipe.as_mut() {
            let _ = std::io::Read::read_to_string(p, &mut buf);
        }
        buf
    });

    loop {
        match child.try_wait() {
            Ok(Some(status)) => {
                let out_s = t_out.join().unwrap_or_default();
                let err_s = t_err.join().unwrap_or_default();
                let mut merged = String::new();
                if !out_s.trim().is_empty() {
                    merged.push_str(&out_s);
                }
                if !err_s.trim().is_empty() {
                    if !merged.is_empty() {
                        merged.push('\n');
                    }
                    merged.push_str(&format!("[stderr]\n{}", err_s));
                }
                let mut result = format!("[exit {}]", status.code().unwrap_or(-1));
                let body = truncate(&merged, cap);
                result.push('\n');
                result.push_str(&body);
                return Ok(result);
            }
            Ok(None) => {
                if started.elapsed() > deadline {
                    let _ = child.kill();
                    let _ = child.wait();
                    let out_s = t_out.join().unwrap_or_default();
                    let err_s = t_err.join().unwrap_or_default();
                    let mut result = format!(
                        "[killed after {}s — still running; partial output]",
                        timeout_secs
                    );
                    let mut merged = out_s;
                    if !err_s.trim().is_empty() {
                        merged.push_str(&format!("\n[stderr]\n{}", err_s));
                    }
                    result.push('\n');
                    result.push_str(&truncate(&merged, cap));
                    return Ok(result);
                }
                std::thread::sleep(std::time::Duration::from_millis(100));
            }
            Err(e) => return Err(anyhow!("run_bash: {}", e)),
        }
    }
}

fn truncate(s: &str, max_chars: usize) -> String {
    let trimmed = s.trim();
    let n = trimmed.chars().count();
    if n <= max_chars {
        trimmed.to_string()
    } else {
        let head: String = trimmed.chars().take(max_chars / 2).collect();
        let tail: String = trimmed.chars().skip(n - max_chars / 2).collect();
        format!("{}\n[... {} chars truncated ...]\n{}", head, n - max_chars, tail)
    }
}

/// Best-effort flush for anything we wrote (not really needed, kept for parity).
#[allow(dead_code)]
fn noop_flush() {
    let _ = std::io::stdout().flush();
}
