#!/usr/bin/env python3
"""bridge_bigllm.py — the external-brain adapter (ROADMAP 4.3/4.4, Gate 3).

Animates ONE registered LEGION member by connecting it to a real brain:
  - big-llm lane   (Anthropic wire, rog :8582, model = lane name)
  - LM Studio      (OpenAI wire,    rog :1234, model = lmstudio id)

What it does:
  1. finds the member by name, rotates its credential via the admin
     (returned once, cached in bridge_creds.json next to this script);
  2. subscribes the member's inbox subject on the NATS bus;
  3. heartbeats the member online every --interval seconds (the bridge IS
     the member's connection — honest presence);
  4. on mail: member.query / member.hello with a question → call the brain
     → answer back as member.response (from = the member, reply_to set).

Permissions still govern every hop: the collective's default-deny applies
to the bridge like to any member.

Usage:
  python bridge_bigllm.py --url http://127.0.0.1:8601 --admin-token <tok> \
      --member-name big-llm-gpt --brain bigllm --lane gpt \
      --bus-url nats://137.23.15.204:8784 --bus-token <tok>
"""
import argparse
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

HERE = os.path.dirname(os.path.abspath(__file__))
CREDS_FILE = os.path.join(HERE, "bridge_creds.json")


def http(method, url, path, token=None, body=None, timeout=120):
    req = urllib.request.Request(url.rstrip("/") + path, method=method)
    req.add_header("Content-Type", "application/json")
    if token:
        req.add_header("Authorization", "Bearer " + token)
    data = json.dumps(body).encode() if body is not None else None
    try:
        with urllib.request.urlopen(req, data=data, timeout=timeout) as r:
            return r.status, json.loads(r.read().decode() or "{}")
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read().decode() or "{}")


class Wire:
    """Minimal NATS wire session (same shape proven in Gate 2)."""

    def __init__(self, host, port, token):
        self.sock = socket.create_connection((host, port), 10)
        self.f = self.sock.makefile("rb")
        info = self.f.readline().decode()
        if not info.startswith("INFO"):
            raise RuntimeError("bus: no INFO greeting")
        conn = json.dumps({"verbose": False, "pedantic": False, "tls_required": False,
                           "auth_token": token, "lang": "py", "version": "0", "protocol": 1})
        self.sock.sendall(f"CONNECT {conn}\r\nPING\r\n".encode())
        ack = self.f.readline().decode()
        if not ack.startswith("PONG"):
            raise RuntimeError(f"bus handshake rejected: {ack}")

    def sub(self, subject, sid):
        self.sock.sendall(f"SUB {subject} {sid}\r\nPING\r\n".encode())
        while True:
            line = self.f.readline().decode().strip()
            if line == "PONG":
                return

    def read_msg(self, timeout_s=30):
        """Read the next MSG frame; keep the connection healthy while waiting.

        On idle timeout we PING the server ourselves (liveness probe) —
        this also answers the server's own PINGs, which otherwise pile up
        and get us disconnected after ~2 unanswered pings.
        Returns (subject, payload) or None on timeout."""
        self.sock.settimeout(timeout_s)
        while True:
            try:
                line = self.f.readline().decode().strip()
            except Exception:
                try:
                    self.sock.sendall(b"PING\r\n")
                except Exception:
                    return None  # socket is dead
                continue
            if not line:
                return None  # closed
            if line.startswith("MSG "):
                parts = line.split()
                n = int(parts[-1])
                payload = self.f.read(n)
                self.f.read(2)
                return parts[1], payload.decode()
            if line.startswith("PING"):
                try:
                    self.sock.sendall(b"PONG\r\n")
                except Exception:
                    return None
                continue
            if line.startswith("-ERR"):
                print(f"[bridge] bus error: {line[:120]}")
                return None
            # PONG / INFO / other: keep reading


def call_brain(brain, lane, question, bigllm_url, lmstudio_url, timeout=150):
    if brain == "lmstudio":
        body = {"model": lane, "max_tokens": 300,
                "messages": [{"role": "user", "content": question}]}
        s, out = http("POST", lmstudio_url, "/v1/chat/completions", body=body, timeout=timeout)
        if s == 200:
            return out["choices"][0]["message"]["content"].strip()
        return f"(brain error {s}: {json.dumps(out)[:120]})"
    # bigllm — Anthropic wire on :8582, model = lane
    body = {"model": lane, "max_tokens": 300,
            "messages": [{"role": "user", "content": question}]}
    s, out = http("POST", bigllm_url, "/v1/messages", body=body, timeout=timeout)
    if s == 200 and out.get("content"):
        return out["content"][0].get("text", "").strip()
    return f"(brain error {s}: {json.dumps(out)[:120]})"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", default="http://127.0.0.1:8601")
    ap.add_argument("--admin-token", required=True)
    ap.add_argument("--member-name", required=True)
    ap.add_argument("--brain", choices=["bigllm", "lmstudio"], default="lmstudio")
    ap.add_argument("--lane", required=True, help="big-llm site name or lmstudio model id")
    ap.add_argument("--bigllm-url", default="http://127.0.0.1:8582")
    ap.add_argument("--lmstudio-url", default="http://127.0.0.1:1234")
    ap.add_argument("--bus-url", default="")
    ap.add_argument("--bus-token", default="")
    ap.add_argument("--interval", type=float, default=30.0)
    a = ap.parse_args()

    # 1. find the member
    s, d = http("GET", a.url, "/v1/discovery", a.admin_token)
    member = next((m for m in d.get("items", []) if m["name"] == a.member_name), None)
    if not member:
        sys.exit(f"member '{a.member_name}' not registered on {a.url}")
    mid = member["id"]

    # 2. rotate its credential (admin-only) — cache it
    creds = {}
    if os.path.exists(CREDS_FILE):
        with open(CREDS_FILE, encoding="utf-8") as f:
            creds = json.load(f)
    if mid not in creds:
        s, out = http("PATCH", a.url, f"/v1/members/{mid}", a.admin_token,
                      {"rotate_credential": True})
        if s != 200 or "credential" not in out:
            sys.exit(f"credential rotation failed: {out.get('error')}")
        creds[mid] = out["credential"]
        with open(CREDS_FILE, "w", encoding="utf-8") as f:
            json.dump(creds, f, indent=2)
    cred = creds[mid]
    print(f"[bridge] animating {a.member_name} ({mid}) with {a.brain}/{a.lane}")

    # 3. bus subscription (optional but the fast path)
    wire = None
    if a.bus_url:
        try:
            hp = a.bus_url.replace("nats://", "")
            host, port = hp.split(":")
            wire = Wire(host, int(port), a.bus_token)
            wire.sub(f"LEGION.v1.member.{mid}.inbox", sid=7)
            print(f"[bridge] subscribed LEGION.v1.member.{mid}.inbox")
        except Exception as e:
            print(f"[bridge] bus unavailable ({e}) — falling back to HTTP polling")
            wire = None

    def heartbeat_loop():
        misses = 0
        while True:
            try:
                s, out = http("POST", a.url, f"/v1/members/{mid}/heartbeat", cred,
                              {"presence": "online"}, timeout=10)
            except Exception as e:
                # node restarting / network blip — keep trying, the credential is fine
                misses += 1
                if misses % 5 == 0:
                    print(f"[bridge] heartbeat unreachable ({type(e).__name__}) — retrying")
                time.sleep(min(a.interval, 5.0))
                continue
            if s in (401, 403):
                print(f"[bridge] heartbeat refused ({s}): {out.get('error')} — standing down")
                os._exit(2)
            misses = 0
            time.sleep(a.interval)

    threading.Thread(target=heartbeat_loop, daemon=True).start()

    def handle(env):
        """answer one envelope"""
        sender = env.get("from", "")
        text = env.get("payload", {}).get("text") or env.get("payload", {}).get("question")
        if not text:
            return
        print(f"[bridge] {a.member_name} <- {sender}: {text[:80]}")
        answer = call_brain(a.brain, a.lane, text, a.bigllm_url, a.lmstudio_url)
        s, out = http("POST", a.url, "/v1/messages", cred, {
            "from": mid, "to": sender, "type": "member.response",
            "reply_to": env.get("message_id", ""),
            "conversation_id": env.get("conversation_id", ""),
            "payload": {"text": answer, "in_reply_to": text[:200]},
        })
        if s == 201:
            print(f"[bridge] {a.member_name} -> {sender}: {answer[:80]}")
        else:
            print(f"[bridge] reply refused ({s}): {out.get('error')} — "
                  f"the collective's default-deny applies to brains too")

    handled = set()

    def safe_handle(env):
        mid_msg = env.get("message_id", "")
        if mid_msg and mid_msg in handled:
            return  # wire and polling can both see the same mail
        handled.add(mid_msg)
        handle(env)

    if wire:
        # belt and braces: bus subscription is the fast path, HTTP polling is
        # the safety net (deduped by message_id)
        def poll_loop():
            last_seq = 0
            while True:
                try:
                    s, inbox = http("GET", a.url, f"/v1/messages?to={mid}&since={last_seq}",
                                    cred, timeout=10)
                    for m in inbox.get("items", []):
                        last_seq = max(last_seq, m.get("seq", 0))
                        safe_handle(m)
                except Exception:
                    pass
                time.sleep(5.0)
        threading.Thread(target=poll_loop, daemon=True).start()
        while True:
            got = wire.read_msg(timeout_s=30)
            if got:
                _, payload = got
                try:
                    safe_handle(json.loads(payload))
                except Exception as e:
                    print(f"[bridge] handler error: {e}")
    else:
        # poll the mailbox over HTTP
        last_seq = 0
        while True:
            s, inbox = http("GET", a.url, f"/v1/messages?to={mid}&since={last_seq}", cred)
            for m in inbox.get("items", []):
                last_seq = max(last_seq, m.get("seq", 0))
                safe_handle(m)
            time.sleep(3)


if __name__ == "__main__":
    main()
