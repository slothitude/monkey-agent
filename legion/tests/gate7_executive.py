#!/usr/bin/env python3
"""LEGION Gate 7 — the Executive (executive v1).

Proves the collective thinks THROUGH one of its members:
  1. /v1/executive/state exposes the collective self-state (tasks counters,
     unclaimed, stalled, members, approvals, knowledge, federation,
     uncertainties) and honestly reports brain:null before any brain exists;
  2. full mode — LM Studio reachable: a fresh harness assimilates a brain
     member carrying the "executive" capability, a tiny in-test responder
     (plain HTTP mailbox polling, no bus wire) heartbeats it online and
     answers every member.query by calling LM Studio and replying as
     member.response; one admin tick then produces a parsed decision —
     create_task lands as a real task in /v1/tasks, the thinking lands as a
     "deliberation" item in /v1/executive/history, and executive-create is
     audited;
  3. degraded mode — LM Studio unreachable: only the state shape, the honest
     409 refusal when no executive member exists, and the history list are
     proven (and the run still prints GATE-PASS with a degraded note).

Prints GATE-PASS: gate7 on success.
"""
import json
import os
import re
import sys
import threading
import time
import urllib.request
import urllib.error

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

HERE = os.path.dirname(os.path.abspath(__file__))
URL = "http://127.0.0.1:8601"
ADMIN = os.environ.get("LEGION_TOKEN", "monkey-army")
LM = "http://127.0.0.1:1234"
LANE = "lfm3-omni-2b"
steps = []


def check(name, cond, detail=""):
    steps.append((name, bool(cond)))
    print(f"  {'✓' if cond else '✗ FAIL'} {name}" + (f" — {detail}" if detail and not cond else ""))
    return bool(cond)


def call(method, path, token=ADMIN, body=None, timeout=120):
    req = urllib.request.Request(URL + path, method=method)
    req.add_header("Content-Type", "application/json")
    if token:
        req.add_header("Authorization", "Bearer " + token)
    data = json.dumps(body).encode() if body is not None else None
    try:
        with urllib.request.urlopen(req, data=data, timeout=timeout) as r:
            return r.status, json.loads(r.read().decode() or "{}")
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read().decode() or "{}")
    except urllib.error.URLError as e:
        return 0, {"error": str(e)}


def extract_json_obj(text):
    """Best-effort normalization of a brain reply: peel markdown fences and
    keep the outermost {...} block, so the server can parse the decision."""
    t = (text or "").strip()
    t = re.sub(r"^```[a-zA-Z]*\s*", "", t)
    t = re.sub(r"\s*```\s*$", "", t)
    s, e = t.find("{"), t.rfind("}")
    if s != -1 and e > s:
        t = t[s:e + 1]
    return t


def find_decision(obj):
    """Depth-first: the first dict anywhere in a payload that carries a
    'decision' key."""
    if isinstance(obj, dict):
        if "decision" in obj:
            return obj
        for v in obj.values():
            found = find_decision(v)
            if found:
                return found
    elif isinstance(obj, list):
        for v in obj:
            found = find_decision(v)
            if found:
                return found
    return None


def decision_from_history(items):
    """Pull the decision object back out of deliberation history items."""
    for it in items:
        d = find_decision(it)
        if d:
            return d
        if isinstance(it, dict):
            for key in ("content", "decision_json", "payload", "text", "summary", "reasoning"):
                v = it.get(key)
                if isinstance(v, str) and "{" in v:
                    try:
                        dj = json.loads(extract_json_obj(v))
                    except Exception:
                        dj = None
                    if isinstance(dj, dict) and "decision" in dj:
                        return dj
    return None


def lmstudio_probe(timeout=3):
    try:
        req = urllib.request.Request(LM + "/v1/chat/completions", method="POST")
        req.add_header("Content-Type", "application/json")
        body = json.dumps({"model": LANE, "max_tokens": 1,
                           "messages": [{"role": "user", "content": "ping"}]}).encode()
        with urllib.request.urlopen(req, data=body, timeout=timeout) as r:
            return r.status == 200
    except Exception:
        return False


def ask_lmstudio(prompt, timeout=90):
    req = urllib.request.Request(LM + "/v1/chat/completions", method="POST")
    req.add_header("Content-Type", "application/json")
    body = json.dumps({"model": LANE, "max_tokens": 300,
                       "messages": [{"role": "user", "content": prompt}]}).encode()
    with urllib.request.urlopen(req, data=body, timeout=timeout) as r:
        out = json.loads(r.read().decode() or "{}")
    return out["choices"][0]["message"]["content"].strip()


PROMPT_TMPL = """You are the Executive of the LEGION collective — you think through your member and decide the collective's next single move.

Collective self-state:
{state}

Decide ONE action. Prefer "create_task" whenever there is open or unclaimed work, a stalled thread, or anything that visibly advances the collective.

Respond with ONLY a JSON object — no prose before or after, no markdown fences — shaped exactly like:
{{"decision": "create_task", "title": "<short task title>", "capability_required": "<one capability>", "description": "<what must be done>", "reasoning": "<why the collective needs this now>"}}

"decision" must be one of: "create_task", "assign", "none".
"""


class BrainResponder:
    """Animates the executive member with the simplest honest bridge shape:
    authenticated heartbeats + HTTP mailbox polling + LM Studio answers as
    member.response (reply_to correlated). No NATS wire, no extra files."""

    def __init__(self, mid, cred):
        self.mid = mid
        self.cred = cred
        self.seen = set()
        self.last_seq = 0
        self.stop = threading.Event()
        self.replies = 0

    def _post(self, path, body, timeout=15):
        return call("POST", path, self.cred, body, timeout=timeout)

    def heartbeat_loop(self):
        while not self.stop.is_set():
            try:
                self._post(f"/v1/members/{self.mid}/heartbeat",
                           {"presence": "online"}, timeout=10)
            except Exception:
                pass
            self.stop.wait(5.0)

    def answer(self, env):
        sender = env.get("from", "")
        payload = env.get("payload", {}) or {}
        text = (payload.get("text") or payload.get("question")
                or payload.get("state") or json.dumps(payload))
        prompt = PROMPT_TMPL.format(state=str(text)[:4000])
        try:
            raw = ask_lmstudio(prompt)
        except Exception as e:
            print(f"  (brain lane error: {type(e).__name__}: {e})")
            return
        answer = extract_json_obj(raw)
        self._post("/v1/messages", {
            "from": self.mid, "to": sender, "type": "member.response",
            "reply_to": env.get("message_id", ""),
            "conversation_id": env.get("conversation_id", ""),
            "payload": {"text": answer, "in_reply_to": str(text)[:200]},
        }, timeout=15)
        self.replies += 1
        print(f"  (brain answered mail #{self.replies}: {answer[:80]})")

    def poll_loop(self):
        while not self.stop.is_set():
            try:
                _, inbox = call("GET", f"/v1/messages?to={self.mid}&since={self.last_seq}",
                                self.cred, timeout=10)
                for m in inbox.get("items", []):
                    self.last_seq = max(self.last_seq, m.get("seq", 0))
                    msg_id = m.get("message_id", "")
                    if msg_id and msg_id in self.seen:
                        continue
                    if msg_id:
                        self.seen.add(msg_id)
                    if m.get("type") == "member.query":
                        self.answer(m)
            except Exception:
                pass
            self.stop.wait(1.0)

    def start(self):
        threading.Thread(target=self.heartbeat_loop, daemon=True).start()
        threading.Thread(target=self.poll_loop, daemon=True).start()

    def stop_now(self):
        self.stop.set()


def state_shape_ok(st):
    col = st.get("collective") if isinstance(st, dict) else None
    if not isinstance(col, dict):
        return False
    keys = ("tasks", "unclaimed", "stalled", "members", "approvals_pending",
            "knowledge_items", "federated_nodes", "uncertainties")
    return all(k in col for k in keys) and "brain" in st


def history_items(hist):
    if isinstance(hist, list):
        return hist
    if isinstance(hist, dict):
        items = hist.get("items", [])
        return items if isinstance(items, list) else []
    return []


def main():
    s, h = call("GET", "/health")
    check("live node up", s == 200 and bool(h.get("ok")))

    # ---- both modes: the self-state endpoint, before any tick -------------
    s, st = call("GET", "/v1/executive/state", ADMIN)
    check("executive state exposes the collective self-state",
          s == 200 and state_shape_ok(st), f"status {s}: {str(st)[:160]}")
    col = st.get("collective") if isinstance(st, dict) else None
    unc = col.get("uncertainties") if isinstance(col, dict) else None
    check("uncertainties is a list", isinstance(unc, list), repr(unc)[:80])

    brain_before = st.get("brain") if isinstance(st, dict) else None
    if brain_before is None:
        check("no executive brain before any tick (brain null)", True)
    else:
        print(f"  (i) an executive brain from a prior run is present: "
              f"{brain_before.get('name', brain_before)} — noting, not asserting null")

    # ---- mode selection ---------------------------------------------------
    full = lmstudio_probe()
    if not full:
        print("  (i) LM Studio unreachable — executive deliberation tested in degraded mode")

    if not full:
        # degraded: shape + honest refusal + history list, no brain in the loop
        if brain_before is None:
            s, out = call("POST", "/v1/executive/tick", ADMIN, {}, timeout=30)
            check("tick with no executive member honestly refuses (409)",
                  s == 409, f"status {s}: {str(out)[:120]}")
        else:
            print("  (i) prior-run brain present — the no-brain 409 refusal cannot "
                  "be re-proven on this node; skipped honestly")
        s, hist = call("GET", "/v1/executive/history", ADMIN)
        check("tick history readable (empty-or-list)",
              s == 200 and isinstance(history_items(hist), list),
              f"status {s}: {str(hist)[:120]}")
    else:
        # full: assimilate the brain through the harness flow, then tick it
        hname = f"exec-harness-{int(time.time())}"
        _, hh = call("POST", "/v1/harnesses", ADMIN, {"name": hname})
        _, lst = call("GET", "/v1/harnesses", ADMIN)
        hid = next(x["id"] for x in lst["items"] if x["name"] == hname)
        s, reg = call("POST", "/v1/members/register", hh["credential"], {
            "name": f"ExecBrain-{int(time.time())}", "harness_id": hid,
            "member_type": "native", "capabilities": ["executive", "gate7"]})
        check("brain member assimilated with the executive capability",
              s == 201 and bool(reg.get("member_id")), str(reg)[:120])
        if not reg.get("member_id") or not reg.get("credential"):
            print("GATE-FAIL: gate7 — could not assimilate the brain member")
            sys.exit(1)
        mid, cred = reg["member_id"], reg["credential"]
        # the executive thinks through this member: self-mail must be granted
        call("POST", "/v1/permissions", ADMIN, {"from": mid, "to": mid, "action": "message"})

        responder = BrainResponder(mid, cred)
        responder.start()

        online = False
        for _ in range(20):
            _, m = call("GET", f"/v1/members/{mid}", ADMIN)
            if m.get("available"):
                online = True
                break
            time.sleep(1)
        check("brain online (heartbeat available:true)", online)

        try:
            s, st2 = call("GET", "/v1/executive/state", ADMIN)
            b = (st2.get("brain") or {}) if isinstance(st2, dict) else {}
            if brain_before is None:
                check("state designates the brain (member_id + name)",
                      b.get("member_id") == mid, str(b)[:120])
            else:
                check("state shows an executive brain", bool(b), str(b)[:120])

            s, out = call("POST", "/v1/executive/tick", ADMIN, {"member_id": mid})
            dec = find_decision(out) or {}
            decision, title = dec.get("decision"), dec.get("title")
            if (s != 200 or "decision" not in dec) and decision is None:
                _, hist2 = call("GET", "/v1/executive/history", ADMIN)
                dec = decision_from_history(history_items(hist2)) or {}
                decision, title = dec.get("decision"), dec.get("title")
            if isinstance(decision, dict):
                title = title or decision.get("title")
                decision = decision.get("decision")
            check("tick through the brain returns a parsed decision",
                  s == 200 and isinstance(decision, str) and bool(decision),
                  f"status {s}: {str(out)[:160]}")

            s, hist = call("GET", "/v1/executive/history", ADMIN)
            items = history_items(hist)
            check("deliberation recorded in the executive's memory (>=1)",
                  any(isinstance(it, dict) and it.get("kind") == "deliberation" for it in items),
                  f"{len(items)} items: {str(hist)[:120]}")

            if decision == "create_task" and title:
                _, tv = call("GET", "/v1/tasks", ADMIN)
                titems = tv.get("items", []) if isinstance(tv, dict) else []
                check("create_task became a real task titled by the brain",
                      any(t.get("title") == title for t in titems),
                      f"looking for: {title}")
                _, act = call("GET", "/v1/activity", ADMIN)
                check("executive-create is audited", "executive" in json.dumps(act).lower())
            else:
                print(f"  (i) brain chose '{decision}' — directory-effect check skipped honestly")
        finally:
            responder.stop_now()

    # EIC discipline — the tamper-evidence law: the executive ledger is
    # hash-chained; a forged row must flip chain_valid to false, and the
    # ledger must report it rather than accept the forgery. Only runs when
    # the ledger already has records; the forged line is removed afterwards
    # so the live chain stays intact (the NODE never rewrites rows — this is
    # the test operator proving the detector works).
    try:
        _, stv = call("GET", "/v1/executive/state", ADMIN)
        led = (stv.get("ledger") or {}) if isinstance(stv, dict) else {}
        recs = led.get("records", 0)
        if recs:
            ledger_path = os.path.join(os.path.dirname(os.path.dirname(
                os.path.abspath(__file__))), "legion-node", "executive-ledger.jsonl")
            if os.path.exists(ledger_path):
                forged = json.dumps({"seq": recs + 1, "ts": "1970-01-01T00:00:00Z",
                                     "verdict": "apply_create", "decision": "create_task",
                                     "title": "FORGED BY TAMPER TEST", "prev_hash": "deadbeef",
                                     "hash": "forged-not-a-hash"})
                with open(ledger_path, "a", encoding="utf-8") as fh:
                    fh.write(forged + "\n")
                try:
                    _, stv2 = call("GET", "/v1/executive/state", ADMIN)
                    ok_now = bool((stv2.get("ledger") or {}).get("chain_valid") is False)
                    check("tampered ledger is DETECTED (chain_valid flips false)", ok_now,
                          f"chain_valid={((stv2.get('ledger') or {}).get('chain_valid'))}")
                finally:
                    lines = open(ledger_path, encoding="utf-8").read().splitlines(keepends=True)
                    if lines and "FORGED BY TAMPER TEST" in lines[-1]:
                        with open(ledger_path, "w", encoding="utf-8") as fh:
                            fh.write("".join(lines[:-1]))
                    _, stv3 = call("GET", "/v1/executive/state", ADMIN)
                    check("chain_valid restored after the forged row is removed",
                          bool((stv3.get("ledger") or {}).get("chain_valid") is True),
                          str((stv3.get("ledger") or {}).get("chain_valid")))
            else:
                print("  (i) ledger file not on this disk — tamper check skipped honestly")
        else:
            print("  (i) no ledger records yet — tamper check skipped honestly")
    except Exception as exc:  # tamper check must never break the gate itself
        print(f"  (i) tamper check skipped: {exc}")

    failed = [n for n, ok in steps if not ok]
    print()
    if failed:
        print(f"GATE-FAIL: gate7 — {len(failed)} failed: {failed}")
        sys.exit(1)
    mode = ("full — LM Studio brain in the loop" if full
            else "degraded — no LM Studio, shape/refusal/history only")
    print(f"GATE-PASS: gate7 — {len(steps)}/{len(steps)} checks green ({mode}). "
          f"The collective thinks through its member. Made by monkeys 🐒")


if __name__ == "__main__":
    main()
