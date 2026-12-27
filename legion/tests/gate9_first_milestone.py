#!/usr/bin/env python3
"""LEGION Gate 9 — the first-milestone loop (one objective, one entity).

Proves LEGION can receive ONE objective and come back as a collective:
  full mode (LM Studio reachable):
   1. objective owned — POST /v1/legion/undertake returns verdict "apply"
      with a project id; the operator's objective is carried verbatim;
   2. valid project structure — the project contract is active with >=2
      active child phase contracts (parent_id set);
   3. suitable workers selected — every phase is either assigned to a
      capability-matched member or honestly unassigned with a reason;
   4. bounded work delegated — real tasks exist, assigned via the contract
      kernel (GET /v1/tasks; child contract history carries "delegated");
   5. failure handling — delegating into a contract for a member who is not
      a participant is refused 403 naming the kernel rule;
   6. disagreement resolution — skipped honestly (later slice);
   7. unauthorised action detected — a contract WITHOUT the "task"
      permission refuses delegation (403 permission-absent);
   8. deliverable verification — skipped honestly (verification lane is a
      later slice); the stand-in: phases active + tasks assigned;
   9. evidence presented — the undertake response carries project+phases,
      and /v1/executive/history holds a deliberation item tagged undertake;
  10. history retained — /v1/contracts shows the project with its children,
      statuses stable across a second read.

  degraded mode (LM Studio unreachable): the self-state shape, plus an
  honest undertake refusal (409 with no brain, or verdict "reject" when a
  prior-run brain exists but nobody answers), and the gate still passes
  with a degraded note.

The brain is animated with gate7's BrainResponder pattern: heartbeats +
HTTP mailbox polling + LM Studio answers as member.response. Workers just
heartbeat and stay available (they may acknowledge mail simply).

Prints GATE-PASS: gate9 on success.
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

URL = "http://127.0.0.1:8601"
ADMIN = os.environ.get("LEGION_TOKEN", "monkey-army")
# the brain lane: the owner's directive — LAPPY minicpm5 (steady compact
# JSON, reasoning separated), env-overridable for any OpenAI-compatible
# endpoint
LM = os.environ.get("GATE9_LM_BASE", "http://192.168.0.33:8180")
LANE = os.environ.get("GATE9_LM_MODEL", "minicpm5")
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


def err_text(d):
    """The kernel's refusal text, wherever in the body it is carried."""
    if isinstance(d, dict):
        for key in ("error", "message", "detail", "reason"):
            if isinstance(d.get(key), str) and d[key]:
                return d[key]
        return json.dumps(d)
    return str(d)


def names_rule(d, *words):
    """True when a refusal names one of the kernel's rule words."""
    text = err_text(d).lower()
    return any(w in text for w in words)


def extract_json_obj(text):
    """Best-effort normalization of a brain reply: peel markdown fences and
    keep the outermost {...} block (the server tolerantly re-extracts)."""
    t = (text or "").strip()
    t = re.sub(r"^```[a-zA-Z]*\s*", "", t)
    t = re.sub(r"\s*```\s*$", "", t)
    s, e = t.find("{"), t.rfind("}")
    if s != -1 and e > s:
        t = t[s:e + 1]
    return t


def lmstudio_probe(timeout=45):
    # 45s: llama-swap loads the model on demand — the probe pays the cold
    # load so the deliberation lane runs warm
    try:
        req = urllib.request.Request(LM + "/v1/chat/completions", method="POST")
        req.add_header("Content-Type", "application/json")
        body = json.dumps({"model": LANE, "max_tokens": 1,
                           "messages": [{"role": "user", "content": "ping"}]}).encode()
        with urllib.request.urlopen(req, data=body, timeout=timeout) as r:
            return r.status == 200
    except Exception:
        return False


def ask_lmstudio(prompt, timeout=290):
    req = urllib.request.Request(LM + "/v1/chat/completions", method="POST")
    req.add_header("Content-Type", "application/json")
    # compact-single-line demand rides the prompt too (see Brain reply
    # augmentation below): a 2B model pretty-printing JSON burns tokens and
    # truncates mid-object, which the kernel honestly rejects as unparseable
    body = json.dumps({"model": LANE, "max_tokens": 1400,
                       "messages": [{"role": "user", "content": prompt}]}).encode()
    with urllib.request.urlopen(req, data=body, timeout=timeout) as r:
        out = json.loads(r.read().decode() or "{}")
    return out["choices"][0]["message"]["content"].strip()


class Responder:
    """gate7's BrainResponder pattern, generalized for gate9: authenticated
    heartbeats + plain-HTTP mailbox polling + member.response replies. The
    brain forwards the query text (the server-built undertake prompt, which
    already demands the project-structure JSON) to LM Studio; workers just
    acknowledge — their part of the milestone is being available and
    holding the delegated tasks."""

    def __init__(self, mid, cred, brain=False):
        self.mid = mid
        self.cred = cred
        self.brain = brain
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
        if self.brain:
            # COMPACT BRAIN PROMPT — the server's full self-state prompt runs
            # ~8000 chars, and minicpm5 on lappy CPU-offloads expert blocks
            # (-ot ffn to CPU), so long prompts take minutes of CPU prompt
            # processing and blow the deliberation budget. The objective is
            # the ONLY free variable the kernel needs from us: send a tight
            # prompt that carries it, and keep the compact-output law.
            obj = ""
            for line in str(text).splitlines():
                if "objective" in line.lower() and len(line.strip()) > 20:
                    obj = line.strip()[:300]
                    break
            prompt = (
                f"Plan a project for this objective: {obj}\n"
                f"Respond with ONLY a compact single-line JSON object, no "
                f"newlines inside the object: "
                f'{{"title": "<short name>", "completion": "<one sentence '
                f'acceptance criteria>", "phases": [{{"title": "<phase>", '
                f'"capability": "research|coding|writing|testing|godot", '
                f'"description": "<one sentence>"}} x 2-3], "reasoning": '
                f'"under 30 words"}} — no prose before or after, no markdown '
                f"fences.")
            try:
                raw = ask_lmstudio(prompt)
            except Exception as e:
                print(f"  (brain lane error: {type(e).__name__}: {e})")
                return
            answer = extract_json_obj(raw)
        else:
            answer = f"acknowledged: {str(text)[:80]}"
        try:
            self._post("/v1/messages", {
                "from": self.mid, "to": sender, "type": "member.response",
                "reply_to": env.get("message_id", ""),
                "conversation_id": env.get("conversation_id", ""),
                "payload": {"text": answer, "in_reply_to": str(text)[:200]},
            }, timeout=15)
            self.replies += 1
            print(f"  ({'brain' if self.brain else 'worker'} answered mail "
                  f"#{self.replies}: {str(answer)[:80]})")
        except Exception:
            pass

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


def wait_available(mid, tries=20):
    for _ in range(tries):
        _, m = call("GET", f"/v1/members/{mid}", ADMIN)
        if m.get("available"):
            return True
        time.sleep(1)
    return False


def caps_of(mid):
    _, m = call("GET", f"/v1/members/{mid}", ADMIN)
    return m.get("capabilities") or []


def main():
    ts = int(time.time())
    print("Gate 9 — the first-milestone loop (one objective -> governed project -> delegation -> report)")

    s, h = call("GET", "/health")
    check("live node up", s == 200 and bool(h.get("ok")), f"status {s}: {str(h)[:120]}")

    # ---- mode selection ---------------------------------------------------
    full = lmstudio_probe()
    if not full:
        print("  (i) LM Studio unreachable — first-milestone loop tested in degraded mode")

    if not full:
        # degraded: the self-state shape + an honest undertake refusal
        s, st = call("GET", "/v1/executive/state", ADMIN)
        check("executive state exposes the collective self-state",
              s == 200 and state_shape_ok(st), f"status {s}: {str(st)[:160]}")
        s, out = call("POST", "/v1/legion/undertake", ADMIN,
                      {"objective": f"Degraded-mode probe {ts}", "timeout_secs": 5},
                      timeout=30)
        if s == 409:
            check("undertake without a brain honestly refuses (409)", True)
        elif s == 200 and out.get("verdict") == "reject":
            check("undertake with an unanswered brain honestly rejects, no contract minted",
                  True, f"reason={str(out.get('reason'))[:120]}")
        else:
            check("undertake degrades honestly (409 no-brain, or verdict reject)",
                  False, f"status {s}: {str(out)[:160]}")
    else:
        # ---- full mode: the collective, animated --------------------------
        hname = f"gate9-harness-{ts}"
        _, hh = call("POST", "/v1/harnesses", ADMIN, {"name": hname})
        _, lst = call("GET", "/v1/harnesses", ADMIN)
        hid = hh.get("harness_id") or next(
            (x.get("id") for x in lst.get("items", []) if x.get("name") == hname), None)
        hcred = hh.get("credential")
        if not (hcred and hid):
            print("GATE-FAIL: gate9 — could not stand up the harness")
            sys.exit(1)

        def make_member(name, caps):
            _, reg = call("POST", "/v1/members/register", hcred, {
                "name": name, "harness_id": hid, "member_type": "native",
                "capabilities": caps})
            return reg.get("member_id"), reg.get("credential")

        # retire STALE executive brains from prior runs first: the server
        # deterministically consults the OLDEST executive member, and a dead
        # prior-run brain would swallow the deliberation. Revoked members are
        # skipped by the finder — this makes the run self-contained.
        # (GET /v1/members is not wired yet — discovery serves the directory.)
        _, dreg = call("GET", "/v1/discovery?capability=executive", ADMIN)
        for m in (dreg.get("items", []) if isinstance(dreg, dict) else []):
            mid0 = m.get("id") or m.get("member_id")
            if mid0:
                call("PATCH", f"/v1/members/{mid0}", ADMIN,
                     {"admin_status": "revoked"})
                print(f"  (i) retired stale executive brain {m.get('name')}")

        brain_id, brain_cred = make_member(f"G9Brain-{ts}", ["executive", "gate9"])
        w1_id, w1_cred = make_member(f"G9Researcher-{ts}", ["research", "gate9"])
        w2_id, w2_cred = make_member(f"G9Coder-{ts}", ["coding", "gate9"])
        if not (brain_id and brain_cred and w1_id and w2_id):
            print("GATE-FAIL: gate9 — could not assimilate the brain + two workers")
            sys.exit(1)
        # honesty note: undertake consults the FIRST (oldest) executive brain;
        # stale ones were revoked above, so ours is the only living brain
        _, pre_state = call("GET", "/v1/executive/state", ADMIN)
        pre_brain = (pre_state.get("brain") or {}) if isinstance(pre_state, dict) else {}
        if pre_brain and pre_brain.get("member_id") not in (None, brain_id):
            print(f"  (i) a prior-run brain still holds designation ({pre_brain.get('name')}) — "
                  f"undertake consults the oldest executive brain")
        # the executive borrows the brain's mind over self-mail: grant it
        call("POST", "/v1/permissions", ADMIN, {"from": brain_id, "to": brain_id,
                                                "action": "message"})

        responders = [
            Responder(brain_id, brain_cred, brain=True),
            Responder(w1_id, w1_cred, brain=False),
            Responder(w2_id, w2_cred, brain=False),
        ]
        for r in responders:
            r.start()
        try:
            online = all(wait_available(mid) for mid in (brain_id, w1_id, w2_id))
            check("brain + both workers online (heartbeat available:true)", online)

            objective = ("Research, design and verify a one-page house-style "
                         f"welcome site for the collective (run {ts})")
            # the Lappy brain needs its load time + reasoning: give the
            # deliberation 300s server-side and the responder's HTTP lane 290s
            s, out = call("POST", "/v1/legion/undertake", ADMIN,
                          {"objective": objective, "timeout_secs": 300},
                          timeout=320)
            verdict = out.get("verdict")
            project = out.get("project") or {}
            pid = project.get("id")
            phases = out.get("phases") if isinstance(out.get("phases"), list) else []

            # (1) objective owned
            ok1 = (s == 200 and verdict == "apply" and bool(pid)
                   and project.get("status") == "active")
            check("(1) objective owned — undertake returns verdict 'apply' with an active project id",
                  ok1, f"status {s} verdict={verdict} project={str(project)[:120]}")
            if not (verdict == "apply" and pid):
                _, hist = call("GET", "/v1/executive/history", ADMIN)
                print(f"  (i) undertake did not apply — last deliberations: "
                      f"{str(hist.get('items', [])[-1:] if isinstance(hist, dict) else '')[:300]}")
                print("GATE-FAIL: gate9 — the milestone loop did not produce a project")
                sys.exit(1)

            # (2) valid project structure
            _, prec = call("GET", f"/v1/contracts/{pid}", ADMIN)
            kids = prec.get("children") or []
            kid_recs = []
            for cid in kids:
                _, kc = call("GET", f"/v1/contracts/{cid}", ADMIN)
                kid_recs.append(kc)
            objective_verbatim = prec.get("objective") == objective
            check("(2) valid project structure — project active, >=2 active phase children with parent_id, objective verbatim",
                  s == 200 and prec.get("status") == "active" and len(kids) >= 2
                  and all(r.get("status") == "active" and r.get("parent_id") == pid
                          for r in kid_recs)
                  and objective_verbatim,
                  f"project status={prec.get('status')} children={len(kids)} "
                  f"kids={[str(r.get('status')) for r in kid_recs]} "
                  f"objective_kept={objective_verbatim}")

            # (3) suitable workers selected (or honestly unassigned)
            _, tv = call("GET", "/v1/tasks", ADMIN)
            titems = tv.get("items", []) if isinstance(tv, dict) else []
            tasks_by_id = {t.get("id"): t for t in titems if isinstance(t, dict)}
            ok3, why3 = len(phases) == len(kids) and len(phases) >= 2, ""
            for p in phases:
                if p.get("assigned"):
                    cap = (tasks_by_id.get(p.get("task_id")) or {}).get("capability_required") or ""
                    if cap and cap not in caps_of(p.get("member_id")):
                        ok3, why3 = False, f"phase '{p.get('title')}' member lacks capability '{cap}'"
                        break
                elif not p.get("reason"):
                    ok3, why3 = False, f"unassigned phase '{p.get('title')}' carries no reason"
                    break
            check("(3) suitable workers selected — capability-matched members or honest unassigned reasons",
                  ok3, why3 or f"{len(phases)} phases, "
                  f"{sum(1 for p in phases if p.get('assigned'))} assigned")

            # (4) bounded work delegated through the contracts
            ok4, why4 = True, ""
            for p in phases:
                if not p.get("assigned"):
                    continue
                t = tasks_by_id.get(p.get("task_id"))
                if not (t and t.get("status") == "assigned"
                        and t.get("assignee_id") == p.get("member_id")):
                    ok4, why4 = False, f"task for phase '{p.get('title')}' missing/not assigned"
                    break
                _, crec = call("GET", f"/v1/contracts/{p.get('contract_id')}", ADMIN)
                hist = crec.get("history") or []
                if not any(e.get("event") == "delegated" for e in hist):
                    ok4, why4 = False, f"phase contract '{p.get('title')}' history lacks 'delegated'"
                    break
            check("(4) bounded work delegated — tasks exist assigned via contracts (history has 'delegated')",
                  ok4 and any(p.get("assigned") for p in phases), why4)

            # (5) failure handling — a crafted non-participant is refused
            _, reg3 = call("POST", "/v1/members/register", hcred, {
                "name": f"G9Outsider-{ts}", "harness_id": hid,
                "member_type": "native", "capabilities": ["testing", "gate9"]})
            outsider = reg3.get("member_id")
            child0 = phases[0].get("contract_id") if phases else None
            s5, d5 = ("none", {})
            if outsider and child0:
                s5, d5 = call("POST", f"/v1/contracts/{child0}/delegate", ADMIN, {
                    "member_id": outsider, "title": "Sneak the outsider in",
                    "description": "gate9 boundary probe (non-matching capability, never a participant)"})
            check("(5) failure handling — non-participant/capability-mismatched delegation refused (403 naming the rule)",
                  s5 == 403 and names_rule(d5, "participant"),
                  f"status {s5}: {err_text(d5)[:140]}")

            # (6) disagreement resolution — honest skip (later slice)
            print("  (i) disagreement resolution: skipped honestly — members negotiating "
                  "a disagreement over delegated work is a later slice")

            # (7) unauthorised action detected — permission-absent boundary
            s7a, c7 = call("POST", "/v1/contracts", ADMIN, {
                "kind": "work", "title": f"Gate9 no-task-permission {ts}",
                "objective": "boundary probe: a contract without the task permission",
                "participants": [w1_id], "permissions": []})
            cid7 = c7.get("id") if s7a == 201 else None
            s7, d7 = ("none", {})
            if cid7:
                call("POST", f"/v1/contracts/{cid7}/activate", ADMIN, {})
                s7, d7 = call("POST", f"/v1/contracts/{cid7}/delegate", ADMIN, {
                    "member_id": w1_id, "title": "Work the permissionless contract",
                    "description": "gate9 boundary probe"})
            check("(7) unauthorised action detected — delegation into a permission-absent contract refused (403 permission-absent)",
                  s7 == 403 and names_rule(d7, "permission-absent", "permission"),
                  f"status {s7}: {err_text(d7)[:140]}")

            # (8) deliverable verification — honest skip + the stand-in
            print("  (i) deliverable verification: skipped honestly — the verification "
                  "lane is a later slice; the stand-in is phases active + tasks assigned")
            all_active = bool(phases) and all(p.get("status") == "active" for p in phases)
            any_assigned = any(p.get("assigned") and p.get("task_id") for p in phases)
            check("(8) deliverable verification stand-in — every phase contract active, work assigned",
                  all_active and any_assigned,
                  f"active={all_active} any_assigned={any_assigned}")

            # (9) evidence presented — the response structure + the memory
            s9, hist = call("GET", "/v1/executive/history", ADMIN)
            items = hist.get("items", []) if isinstance(hist, dict) else []
            undertakes = [it for it in items
                          if isinstance(it, dict) and it.get("kind") == "deliberation"
                          and ("undertake" in [str(t).lower() for t in (it.get("tags") or [])]
                               or "undertake" in str(it.get("content", "")).lower())]
            check("(9) evidence presented — project+phases response and a deliberation item tagged undertake",
                  isinstance(project, dict) and bool(phases) and s9 == 200
                  and len(undertakes) >= 1,
                  f"{len(undertakes)} undertake deliberations among {len(items)} items")

            # (10) history retained — statuses stable across a second read
            _, lc1 = call("GET", "/v1/contracts", ADMIN)
            _, lc2 = call("GET", "/v1/contracts", ADMIN)
            proj_rows = [x for x in lc1.get("items", []) if x.get("id") == pid]
            proj_rows2 = [x for x in lc2.get("items", []) if x.get("id") == pid]
            _, d1 = call("GET", f"/v1/contracts/{pid}", ADMIN)
            _, d2 = call("GET", f"/v1/contracts/{pid}", ADMIN)
            _, k1 = call("GET", f"/v1/contracts?parent={pid}", ADMIN)
            _, k2 = call("GET", f"/v1/contracts?parent={pid}", ADMIN)
            kids1 = sorted(((x.get("id"), x.get("status")) for x in k1.get("items", [])))
            kids2 = sorted(((x.get("id"), x.get("status")) for x in k2.get("items", [])))
            check("(10) history retained — the project lists with its children; statuses stable across a second GET",
                  bool(proj_rows) and bool(proj_rows2)
                  and (d1.get("children") or []) == (d2.get("children") or [])
                  and kids1 == kids2 and len(kids1) >= 2
                  and d1.get("status") == d2.get("status") == "active",
                  f"children={len(kids1)} vs {len(kids2)}; "
                  f"detail children stable={(d1.get('children') or []) == (d2.get('children') or [])}")
        finally:
            for r in responders:
                r.stop_now()

    failed = [n for n, ok in steps if not ok]
    print()
    if failed:
        print(f"GATE-FAIL: gate9 — {len(failed)} failed: {failed}")
        sys.exit(1)
    mode = ("full — LM Studio brain in the loop, one objective undertaken"
            if full else
            "degraded — no LM Studio: state shape + honest undertake refusal only")
    print(f"GATE-PASS: gate9 — {len(steps)}/{len(steps)} checks green ({mode}). "
          f"ONE objective in; one governed project, delegated work and one report out. "
          f"Made by monkeys 🐒")


if __name__ == "__main__":
    main()
