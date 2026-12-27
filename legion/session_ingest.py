#!/usr/bin/env python3
"""session_ingest.py — 6.3 conversation ingestion (monkey sessions -> fabric).

The Monkey engine persists chat sessions as flat JSON files under
`<minion_home>/sessions/<session_id>.json` (minion-rs/src/sessions.rs shape:
{id, messages:[{role, content}], title, model, created_at, updated_at, cwd,
...}). This module contributes ONE knowledge item per NEW or CHANGED session
to the LEGION node:

  POST /v1/knowledge {"title", "content", "kind": "conversation",
                      "tags": ["session"], "access": "private",
                      "source": "session:<id>", "contributed_by": <member>}

Chat history is personal: access defaults to "private" so only the
contributing member (and admin) ever sees it (6.2 ACLs).

Idempotency: a small state JSON (default <sessions_dir>/.legion-ingest-state.json)
tracks each ingested session's mtime + size + sha256. Unchanged sessions are
skipped; a changed session produces a NEW item carrying the same source
"session:<id>" — the node has no knowledge update/delete route, so the fresh
digest co-exists with the stale one and the newest one is the one to trust.

Everything is stdlib; per-item 4xx/5xx are collected as errors, never raised —
one bad session must never stop the rest.
"""
import argparse
import hashlib
import json
import os
import sys
import time
import urllib.request
import urllib.error

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

STATE_NAME = ".legion-ingest-state.json"
TITLE_MAX = 120      # "session: <title or id>" cap
LINE_MAX = 200       # per-turn cap
CONTENT_MAX = 4000   # whole-digest cap
DEFAULT_LAST_N = 6   # trailing turns shown per session


# ---- digest ------------------------------------------------------------
def _turn_text(msg):
    """Human text of one message. content may be a string, an array of
    string/parts, or an object — mirror the shapes sessions.rs tolerates."""
    c = msg.get("content") if isinstance(msg, dict) else None
    if isinstance(c, str):
        return c.strip()
    if isinstance(c, list):
        parts = []
        for p in c:
            if isinstance(p, str):
                parts.append(p.strip())
            elif isinstance(p, dict):
                t = p.get("text") or p.get("content") or ""
                if isinstance(t, str):
                    parts.append(t.strip())
        return " ".join(x for x in parts if x)
    if isinstance(c, dict):
        t = c.get("text") or c.get("content") or ""
        return t.strip() if isinstance(t, str) else ""
    return ""


def _clip(s, n):
    s = (s or "").strip()
    return s if len(s) <= n else s[: n - 1].rstrip() + "…"


def session_digest(data, sid, last_n=DEFAULT_LAST_N):
    """Compact digest: who/what header, then the last N turns, capped."""
    title = data.get("title") if isinstance(data.get("title"), str) else ""
    model = data.get("model") if isinstance(data.get("model"), str) else ""
    msgs = data.get("messages") if isinstance(data.get("messages"), list) else []
    turns = [m for m in msgs
             if isinstance(m, dict) and m.get("role") != "system"]
    head = [f"session {sid}",
            f"title: {title or '(untitled)'}",
            f"model: {model or '(unknown)'}",
            f"turns: {len(turns)} (showing last {min(last_n, len(turns))})"]
    lines = list(head)
    shown = 0
    for m in reversed(turns):
        if shown >= last_n:
            break
        text = _turn_text(m)
        if not text:
            continue
        line = _clip(f"{m.get('role', '?')}: {text}", LINE_MAX)
        if sum(len(x) + 1 for x in lines) + len(line) + 1 > CONTENT_MAX:
            lines.append("[... older turns omitted ...]")
            break
        lines.append(line)
        shown += 1
    return "\n".join(lines)


def session_title(data, sid):
    t = data.get("title") if isinstance(data.get("title"), str) else ""
    return _clip(f"session: {t or sid}", TITLE_MAX)


# ---- state -------------------------------------------------------------
def _fingerprint(path):
    st = os.stat(path)
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return {"mtime": round(st.st_mtime, 3), "size": st.st_size,
            "hash": h.hexdigest()}


def _load_state(path):
    try:
        with open(path, encoding="utf-8") as f:
            d = json.load(f)
        return d.get("sessions", {}) if isinstance(d, dict) else {}
    except Exception:
        return {}


def _save_state(path, sessions):
    try:
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump({"sessions": sessions,
                       "updated_at": time.time()}, f, indent=2)
        os.replace(tmp, path)
    except Exception:
        pass  # state loss is honest: worst case we re-contribute a digest


# ---- main entry --------------------------------------------------------
def ingest_sessions(sessions_dir, url, token, limit=None, state_path=None,
                    contributed_by="", last_n=DEFAULT_LAST_N):
    """Scan *.json session files and POST one knowledge item per NEW/CHANGED
    session. Returns {"ingested": n, "skipped": n, "errors": [str, ...]}."""
    state_path = state_path or os.path.join(sessions_dir, STATE_NAME)
    state = _load_state(state_path)
    errors = []

    # newest-first like the engine's own session list; only flat <id>.json
    entries = []
    try:
        names = os.listdir(sessions_dir)
    except OSError as e:
        return {"ingested": 0, "skipped": 0,
                "errors": [f"{sessions_dir}: {type(e).__name__}: {e}"]}
    for name in names:
        if name.startswith(".") or not name.endswith(".json"):
            continue  # state file, editor temps
        p = os.path.join(sessions_dir, name)
        if not os.path.isfile(p):
            continue
        try:
            entries.append((os.stat(p).st_mtime, p))
        except OSError:
            continue
    entries.sort(reverse=True)
    if limit is not None:
        entries = entries[: max(0, int(limit))]

    ingested = skipped = 0
    for _, path in entries:
        try:
            with open(path, encoding="utf-8") as f:
                data = json.load(f)
        except Exception as e:
            errors.append(f"{os.path.basename(path)}: "
                          f"{type(e).__name__}: {e}")
            continue
        if not isinstance(data, dict):
            errors.append(f"{os.path.basename(path)}: not a JSON object")
            continue
        sid = data.get("id") if isinstance(data.get("id"), str) and data.get("id") \
            else os.path.splitext(os.path.basename(path))[0]
        try:
            fp = _fingerprint(path)
        except OSError as e:
            errors.append(f"session {sid}: {type(e).__name__}: {e}")
            continue
        prev = state.get(sid)
        if isinstance(prev, dict) and prev.get("hash") == fp["hash"]:
            prev.update(fp)  # mtime/size churn, same bytes — still unchanged
            skipped += 1
            continue

        body = {
            "title": session_title(data, sid),
            "content": session_digest(data, sid, last_n=last_n),
            "kind": "conversation",
            "tags": ["session"],
            "access": "private",
            "source": f"session:{sid}",
            "contributed_by": contributed_by or sid,
        }
        status, out = _post_knowledge(url, token, body)
        if status == 201:
            ingested += 1
            state[sid] = fp
        else:
            errors.append(f"session {sid}: HTTP {status}: "
                          f"{json.dumps(out)[:140]}")

    _save_state(state_path, state)
    return {"ingested": ingested, "skipped": skipped, "errors": errors}


def _post_knowledge(url, token, body, timeout=30):
    req = urllib.request.Request(url.rstrip("/") + "/v1/knowledge",
                                 method="POST")
    req.add_header("Content-Type", "application/json")
    if token:
        req.add_header("Authorization", "Bearer " + token)
    data = json.dumps(body).encode()
    try:
        with urllib.request.urlopen(req, data=data, timeout=timeout) as r:
            return r.status, json.loads(r.read().decode() or "{}")
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read().decode() or "{}")
    except Exception as e:
        return 0, {"error": f"{type(e).__name__}: {e}"}


def main(argv=None):
    ap = argparse.ArgumentParser(
        description="Ingest Monkey session files into the LEGION knowledge "
                    "fabric as private conversation items (6.3).")
    ap.add_argument("--dir", required=True, help="sessions directory")
    ap.add_argument("--url", default="http://127.0.0.1:8601",
                    help="LEGION node base url")
    ap.add_argument("--token", default="", help="member credential (or admin)")
    ap.add_argument("--member", default="", help="contributing member id")
    ap.add_argument("--limit", type=int, default=None,
                    help="at most N newest sessions")
    args = ap.parse_args(argv)
    out = ingest_sessions(args.dir, args.url, args.token, limit=args.limit,
                          contributed_by=args.member)
    print(f"session ingest: ingested={out['ingested']} "
          f"skipped={out['skipped']} errors={len(out['errors'])} "
          f"(dir={args.dir} url={args.url})")
    for e in out["errors"]:
        print(f"  error: {e}", file=sys.stderr)
    return 1 if out["errors"] else 0


if __name__ == "__main__":
    sys.exit(main())
