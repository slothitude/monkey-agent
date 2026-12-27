//! One JSON event per line on stdout. The tkinter GUI reads these lines and
//! renders them; the engine never assumes a terminal.

use serde_json::{json, Value};
use std::io::Write;

pub fn emit(mut event: Value) {
    if let Some(obj) = event.as_object_mut() {
        obj.entry("type")
            .or_insert(Value::String("event".into()));
    }
    let line = event.to_string();
    let mut out = std::io::stdout().lock();
    let _ = writeln!(out, "{}", line);
    let _ = out.flush();
}

/// Convenience: emit a typed event with extra fields merged in.
pub fn emit_kv(type_tag: &str, fields: Value) {
    let mut e = json!({ "type": type_tag });
    if let (Some(obj), Some(ext)) = (e.as_object_mut(), fields.as_object()) {
        for (k, v) in ext {
            obj.insert(k.clone(), v.clone());
        }
    }
    emit(e);
}

#[allow(dead_code)]
pub fn error(message: impl Into<String>) {
    emit_kv("error", json!({ "message": message.into() }));
}

/// Merge the top-level object fields of `extra` into `base` (extra wins).
pub fn merged(mut base: Value, extra: Value) -> Value {
    if let (Some(obj), Some(ext)) = (base.as_object_mut(), extra.as_object()) {
        for (k, v) in ext {
            obj.insert(k.clone(), v.clone());
        }
    }
    base
}
