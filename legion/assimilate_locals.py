#!/usr/bin/env python3
"""assimilate_locals.py — remote-provider adapter (ROADMAP 4.3/4.4 seed).

Probes the local AI services and registers everything it finds as LEGION
members under the `external-brains` harness:
  - big-llm web-brain lanes   (Anthropic wire  127.0.0.1:8582, 7 sites)
  - LM Studio local models    (OpenAI wire     127.0.0.1:1234)

Idempotent: members whose name is already registered are skipped.
Usage:
  python assimilate_locals.py --url http://127.0.0.1:8601 --token <admin-token>
"""
import argparse
import json
import sys
import urllib.request
import urllib.error

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

BIGLLM_SITES = ["gpt", "claude", "deepseek", "gemini", "grok", "mistral", "huggingchat"]
LMSTUDIO_CAPS = {
    "glm-ocr": ["ocr", "vision"],
    "text-embedding-nomic-embed-text-v1.5": ["embeddings"],
    "lfm3-omni-2b": ["multimodal", "audio"],
    "d1-omni-2b": ["multimodal", "audio"],
}


def call(url, method, path, token, body=None):
    req = urllib.request.Request(url.rstrip("/") + path, method=method)
    req.add_header("Content-Type", "application/json")
    if token:
        req.add_header("Authorization", "Bearer " + token)
    data = json.dumps(body).encode() if body is not None else None
    try:
        with urllib.request.urlopen(req, data=data, timeout=10) as r:
            return r.status, json.loads(r.read().decode() or "{}")
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read().decode() or "{}")
    except Exception as e:
        return 0, {"error": str(e)}


def probe_models(base):
    try:
        req = urllib.request.Request(base.rstrip("/") + "/v1/models")
        with urllib.request.urlopen(req, timeout=4) as r:
            return [m["id"] for m in json.loads(r.read().decode()).get("data", [])]
    except Exception:
        return []


def ensure_harness(url, token):
    s, lst = call(url, "GET", "/v1/harnesses", token)
    for h in lst.get("items", []):
        if h["name"] == "external-brains":
            return h["id"]
    s, out = call(url, "POST", "/v1/harnesses", token,
                  {"name": "external-brains", "host": "rog", "endpoint": "http://127.0.0.1"})
    if s != 201:
        sys.exit(f"harness registration refused: {out.get('error')}")
    print(f"harness external-brains registered ({out['credential']} — store it)")
    return call(url, "GET", "/v1/harnesses", token)[1]["items"] and _harness_id(url, token)


def _harness_id(url, token):
    _, lst = call(url, "GET", "/v1/harnesses", token)
    return next(h["id"] for h in lst["items"] if h["name"] == "external-brains")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", default="http://127.0.0.1:8601")
    ap.add_argument("--token", required=True)
    ap.add_argument("--skip-bigllm", action="store_true")
    ap.add_argument("--skip-lmstudio", action="store_true")
    a = ap.parse_args()

    hid = ensure_harness(a.url, a.token)
    _, lst = call(a.url, "GET", "/v1/discovery", a.token)
    have = {m["name"] for m in lst.get("items", [])}
    added = skipped = 0

    def register(name, mtype, caps, model, endpoint, desc):
        nonlocal added, skipped
        if name in have:
            print(f"  = {name} already registered")
            skipped += 1
            return None
        s, out = call(a.url, "POST", "/v1/members/register", a.token, {
            "name": name, "member_type": mtype, "harness_id": hid,
            "capabilities": caps, "model": model, "endpoints": [endpoint],
            "description": desc,
        })
        if s != 201:
            print(f"  ! {name}: {out.get('error')}")
            return None
        mid = out["member_id"]
        call(a.url, "POST", f"/v1/members/{mid}/heartbeat", a.token, {"presence": "online"})
        print(f"  + {name} assimilated ({mid})")
        added += 1
        return mid

    if not a.skip_bigllm:
        print("== big-llm lanes ==")
        models = []
        try:
            req = urllib.request.Request("http://127.0.0.1:8582/v1/models")
            with urllib.request.urlopen(req, timeout=4) as r:
                models = [m["id"] for m in json.loads(r.read().decode()).get("data", [])]
        except Exception as e:
            print(f"  ! big-llm unreachable ({e})")
        for site in BIGLLM_SITES:
            live = site in models or f"bridge-{site}" in models
            register(f"big-llm-{site}", "remote",
                     ["model-inference", "communication"],
                     site, "http://127.0.0.1:8582",
                     f"big-llm web brain lane — {site}" + ("" if live else " (lane offline)"))

    if not a.skip_lmstudio:
        print("== LM Studio models ==")
        models = probe_models("http://127.0.0.1:1234")
        if not models:
            print("  ! LM Studio unreachable on :1234")
        for m in models:
            caps = ["model-inference"] + LMSTUDIO_CAPS.get(m, ["chat"])
            if "embed" in m:
                kind = "embedding model"
            elif "ocr" in m:
                kind = "OCR model"
            else:
                kind = "local model"
            register(f"lmstudio-{m}", "remote", caps, m, "http://127.0.0.1:1234/v1",
                     f"LM Studio {kind}")

    s, stats = call(a.url, "GET", "/v1/stats", a.token)
    print(f"\nadded {added}, skipped {skipped}")
    print(f"node: {stats.get('members')} members · {stats.get('online')} online · "
          f"{stats.get('harnesses')} harnesses")


if __name__ == "__main__":
    main()
