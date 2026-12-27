#!/usr/bin/env python3
"""legion_connector.py — Monkey's auto-assimilation (ROADMAP 4.2).

When MINION_LEGION_URL is set, the Monkey GUI spawns this connector:

  1. one-time: a harness ("monkey-gui-<host>") and a member
     ("Monkey-<host>", capabilities chat/monkey) are registered; credentials
     persist in ~/.minion/legion_member.json (identity is permanent);
  2. the member heartbeats while the GUI is open (honest presence);
  3. member.query mail into its inbox is rendered in the chat window AND
     auto-answered through Monkey's OWN active provider (the brain in
     ~/.minion/providers.json) — the loop closes on both ends: the chat
     window already reaches the collective via the engine's LEGION provider
     (providers.legion.json), and the collective reaches the chat window
     here.

Everything is stdlib; every failure degrades to a log line, never a GUI
crash. Permissions still govern both directions — the collective's
default-deny applies to Monkey like to any member.
"""
import json
import os
import socket
import sys
import threading
import time
import urllib.request
import urllib.error

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

POLL_S = 3.0
BEAT_S = 30.0
INGEST_S = 15 * 60  # 6.3: session -> knowledge fabric sweep cadence


def _http(method, url, token=None, body=None, timeout=90):
    req = urllib.request.Request(url, method=method)
    req.add_header("Content-Type", "application/json")
    if token:
        req.add_header("Authorization", "Bearer " + token)
    data = json.dumps(body).encode() if body is not None else None
    try:
        with urllib.request.urlopen(req, data=data, timeout=timeout) as r:
            return r.status, json.loads(r.read().decode() or "{}")
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read().decode() or "{}")
    except Exception as e:
        return 0, {"error": f"{type(e).__name__}: {e}"}


def _minion_home():
    return os.path.expanduser(os.environ.get("MINION_HOME") or "~/.minion")


def _active_provider():
    """The brain: Monkey's active provider from providers.json."""
    p = os.path.join(_minion_home(), "providers.json")
    try:
        with open(p, encoding="utf-8") as f:
            cfg = json.load(f)
        items = cfg.get("providers", [])
        name = cfg.get("active")
        prov = next((x for x in items if x.get("name") == name), None) or (items[0] if items else None)
        return prov
    except Exception:
        return None


def _ask_brain(question):
    prov = _active_provider()
    if not prov:
        return "(Monkey has no provider configured — attach one in ⚙ settings)"
    kind = prov.get("kind", "openai")
    base = prov.get("base_url", "").rstrip("/")
    key = prov.get("api_key", "")
    model = prov.get("model", "")
    try:
        if kind == "anthropic":
            url = base + "/v1/messages"
            s, out = _http("POST", url, token=key, body={
                "model": model, "max_tokens": 600,
                "messages": [{"role": "user", "content": question}]}, timeout=120)
            if s == 200 and out.get("content"):
                return out["content"][0].get("text", "").strip() or "(empty answer)"
            return f"(brain error {s}: {json.dumps(out)[:140]})"
        url = base + "/chat/completions"
        s, out = _http("POST", url, token=key, body={
            "model": model, "max_tokens": 600,
            "messages": [{"role": "user", "content": question}]}, timeout=120)
        if s == 200:
            ch = out.get("choices", [])
            if ch:
                return (ch[0].get("message", {}).get("content") or "(empty answer)").strip()
        return f"(brain error {s}: {json.dumps(out)[:140]})"
    except Exception as e:
        return f"(brain unreachable: {type(e).__name__})"


class Connector:
    def __init__(self, app, url, admin_or_cred):
        self.app = app
        self.url = url.rstrip("/")
        self.admin = admin_or_cred
        self.cred_file = os.path.join(_minion_home(), "legion_member.json")
        self.state = {}
        self.last_seq = 0
        self.handled = set()

    def log(self, msg):
        print(f"[legion] {msg}", file=sys.stderr)

    # ---- identity ------------------------------------------------------
    def ensure_identity(self):
        host = socket.gethostname().lower().split(".")[0]
        try:
            with open(self.cred_file, encoding="utf-8") as f:
                self.state = json.load(f)
        except Exception:
            self.state = {}
        if self.state.get("member_cred"):
            return True
        try:
            # harness: reuse the given credential if it already owns one, else create
            s, out = _http("POST", f"{self.url}/v1/harnesses", self.admin,
                           {"name": f"monkey-gui-{host}"})
            hcred = out.get("credential", "")
            s2, lst = _http("GET", f"{self.url}/v1/harnesses", self.admin)
            hid = next((x["id"] for x in lst.get("items", []) if x.get("name") == f"monkey-gui-{host}"), "")
            if not hcred:
                # harness existed — its credential came from the env instead
                hcred = self.admin
            s3, reg = _http("POST", f"{self.url}/v1/members/register", hcred, {
                "name": f"Monkey-{host}", "harness_id": hid,
                "member_type": "native",
                "capabilities": ["chat", "monkey"],
                "model": (_active_provider() or {}).get("model", "")})
            if s3 != 201 or "credential" not in reg:
                # name taken — the member exists (identity survives); rotate its
                # credential via the admin bearer and adopt it
                s4, d = _http("GET", f"{self.url}/v1/discovery", self.admin)
                mid = next((x["id"] for x in d.get("items", [])
                            if x.get("name") == f"Monkey-{host}"), "")
                if not mid:
                    self.log(f"register failed: {reg.get('error', s3)}")
                    return False
                s5, rot = _http("PATCH", f"{self.url}/v1/members/{mid}", self.admin,
                                {"rotate_credential": True})
                if s5 != 200 or "credential" not in rot:
                    self.log(f"credential rotation failed: {rot.get('error', s5)}")
                    return False
                self.state = {"harness_id": hid, "member_id": mid,
                              "member_cred": rot["credential"], "url": self.url}
                os.makedirs(os.path.dirname(self.cred_file), exist_ok=True)
                with open(self.cred_file, "w", encoding="utf-8") as f:
                    json.dump(self.state, f, indent=2)
                self.log(f"adopted existing member {mid} (rotated credential)")
                return True
            self.state = {"harness_id": hid, "member_id": reg["member_id"],
                          "member_cred": reg["credential"],
                          "url": self.url}
            os.makedirs(os.path.dirname(self.cred_file), exist_ok=True)
            with open(self.cred_file, "w", encoding="utf-8") as f:
                json.dump(self.state, f, indent=2)
            self.log(f"assimilated as {reg['member_id']} (harness {hid})")
            return True
        except Exception as e:
            self.log(f"identity error: {type(e).__name__}: {e}")
            return False

    # ---- loops ---------------------------------------------------------
    def heartbeat_loop(self):
        while True:
            s, out = _http("POST", f"{self.url}/v1/members/{self.state['member_id']}/heartbeat",
                           self.state["member_cred"], {"presence": "online"}, timeout=10)
            if s in (401, 403):
                self.log(f"heartbeat refused ({s}) — re-assimilating")
                try:
                    os.remove(self.cred_file)
                except OSError:
                    pass
                if not self.ensure_identity():
                    time.sleep(BEAT_S)
                continue
            time.sleep(BEAT_S)

    def ingest_loop(self):
        # 6.3: monkey chat sessions -> the knowledge fabric (private items),
        # one sweep ~20s after start, then every 15 min. Quiet on failure:
        # the next tick retries, the GUI never notices.
        try:
            sys.path.insert(0, os.path.join(
                os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                "legion"))
            import session_ingest
        except Exception as e:
            self.log(f"session ingest unavailable: {type(e).__name__}: {e}")
            return
        sdir = os.path.join(_minion_home(), "sessions")
        time.sleep(20)
        while True:
            try:
                out = session_ingest.ingest_sessions(
                    sdir, self.url, self.state.get("member_cred") or self.admin,
                    contributed_by=self.state.get("member_id", ""))
                if out.get("ingested") or out.get("errors"):
                    self.log(f"session ingest: {out.get('ingested', 0)} ingested, "
                             f"{out.get('skipped', 0)} skipped, "
                             f"{len(out.get('errors', []))} errors")
            except Exception as e:
                self.log(f"session ingest error: {type(e).__name__}: {e}")
            time.sleep(INGEST_S)

    def poll_loop(self):
        # start from NOW: skip the historical mailbox — a fresh connector
        # answers mail that arrives while it is resident, not history
        s, inbox = _http("GET",
                         f"{self.url}/v1/messages?to={self.state['member_id']}",
                         self.state["member_cred"], timeout=10)
        if s == 200:
            self.last_seq = max((m.get("seq", 0) for m in inbox.get("items", [])),
                                default=self.last_seq)
            self.log(f"mailbox synced to seq {self.last_seq} (history skipped)")
        while True:
            s, inbox = _http("GET",
                             f"{self.url}/v1/messages?to={self.state['member_id']}&since={self.last_seq}",
                             self.state["member_cred"], timeout=10)
            if s == 200:
                for m in inbox.get("items", []):
                    self.last_seq = max(self.last_seq, m.get("seq", 0))
                    try:
                        self.handle_mail(m)
                    except Exception as e:
                        self.log(f"mail handler error: {type(e).__name__}: {e}")
            time.sleep(POLL_S)

    def handle_mail(self, m):
        mid_msg = m.get("message_id", "")
        if mid_msg and mid_msg in self.handled:
            return  # the inbox filter re-shows the tail item; dedupe here
        if mid_msg:
            self.handled.add(mid_msg)
        if m.get("type") not in ("member.query", "member.hello"):
            return
        sender = m.get("from", "")
        text = (m.get("payload") or {}).get("text") or ""
        if not text:
            return
        self.log(f"mail from {sender}: {text[:60]}")
        answer = _ask_brain(text)
        s, out = _http("POST", f"{self.url}/v1/messages", self.state["member_cred"], {
            "from": self.state["member_id"], "to": sender,
            "type": "member.response", "reply_to": m.get("message_id", ""),
            "conversation_id": m.get("conversation_id", ""),
            "payload": {"text": answer}})
        shown = answer if s == 201 else f"{answer}\n(delivery refused {s}: {out.get('error', '')})"
        try:
            self.app.root.after(0, lambda: self.app.legion_mail("collective", text, shown))
        except Exception:
            pass

    def run(self):
        if not self.ensure_identity():
            self.log("no identity — connector standing down")
            return
        threading.Thread(target=self.heartbeat_loop, daemon=True).start()
        threading.Thread(target=self.ingest_loop, daemon=True).start()
        self.poll_loop()


def maybe_start(app):
    """Called by the GUI at startup. Never raises."""
    url = os.environ.get("MINION_LEGION_URL", "").strip()
    if not url:
        return
    cred = os.environ.get("MINION_LEGION_TOKEN", "").strip() or "monkey-army"
    c = Connector(app, url, cred)
    threading.Thread(target=c.run, daemon=True).start()
