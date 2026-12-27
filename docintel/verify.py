#!/usr/bin/env python3
"""LEGION Document Intelligence — Stage 3: verification. Two lanes, honest.

Lane A — vision: a chat-completions model behind Lappy llama-swap that can
actually SEE images. Owner canon order: qwen35-4b -> glm-ocr -> omni-look.
The lane PROBES first (OpenAI-style image_url content parts); the first
model that answers with text over an image becomes the verifier and is
named in every result and in /healthz. Extra house candidates
(qwen35-vision, d1-omni, minicpm5) can be enabled with
DOCINTEL_VISION_MODELS (comma list) — never silently substituted.
llama-server multimodal needs its mmproj: qwen35-4b currently answers
"image input is not supported ... you may need to provide the mmproj".
If NO model accepts images the lane degrades honestly to "unverified" —
it never fakes a score.

Lane B — MiniCPM-OCR-Jev score service: ON-DEMAND ONLY. The engine is
NEVER deployed from here; if the house stands it up (per
OpenBMB/MiniCPM-OCC docs) and DOCINTEL_JEV_URL is configured, this lane
POSTs /v1/score {items:[{original_image, render_image, ocr_text}]} and
reads back prob_1. When unconfigured: status "not-configured".

Every result names which verifier ran and what it scored, or honestly why
nothing ran.
"""
from __future__ import annotations

import base64
import io
import json
import os
import re
import time
import urllib.error
import urllib.request

LLAMA_URL = os.environ.get("DOCINTEL_LLAMA_URL", "http://192.168.0.33:8180")
# LIVE PROOF 2026-12-28: qwen35-vision carries the mmproj on llama-swap and
# answered a real image in 4.7s ("a pinball machine with red flippers") —
# it leads the canon order; qwen35-4b is the text-only sibling
CANON_CANDIDATES = ["qwen35-vision", "qwen35-4b", "glm-ocr", "omni-look"]
EXTRA_CANDIDATES = ["d1-omni", "minicpm5"]
JEV_URL = os.environ.get("DOCINTEL_JEV_URL", "").strip()
VERIFY_TIMEOUT = float(os.environ.get("DOCINTEL_VERIFY_TIMEOUT", "90"))

VERIFY_PROMPT = (
    "You are verifying OCR output against the source image crop of a document.\n"
    "The image shows a small crop of a page. The candidate text below was read "
    "from this crop by an OCR engine.\n\n"
    "CANDIDATE TEXT: <<<\n{candidate}\n>>>\n\n"
    "Compare the candidate against what is actually printed in the image. "
    "Ignore case and whitespace differences; judge the characters/numbers.\n"
    "Reply with ONLY one JSON object and nothing else:\n"
    '{{"matches": true or false, "score": 0.0 to 1.0, "reason": "short reason"}}\n'
    "score: 1.0 exact match, down to 0.0 completely wrong text."
)


def _b64_png_from_bytes(data: bytes) -> str:
    return base64.b64encode(data).decode()


def _tiny_test_image() -> str:
    """A small PNG with known text, for the acceptance probe."""
    from PIL import Image, ImageDraw
    img = Image.new("RGB", (320, 96), "white")
    d = ImageDraw.Draw(img)
    d.text((20, 32), "HELLO 4821", fill="black")
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return base64.b64encode(buf.getvalue()).decode()


class VisionVerifier:
    """Probing vision verifier over llama-swap chat completions."""

    def __init__(self, base_url: str = None, candidates: list = None):
        self.base_url = (base_url or LLAMA_URL).rstrip("/")
        env = os.environ.get("DOCINTEL_VISION_MODELS", "").strip()
        if env:
            self.candidates = [c.strip() for c in env.split(",") if c.strip()]
        else:
            self.candidates = list(candidates or CANON_CANDIDATES)
        self.active_model = None
        self.last_probe = None       # honest trace of the probe
        self.last_error = None
        self.last_probe_time = 0.0

    # ---- low level -------------------------------------------------------
    def _http(self, method: str, path: str, payload=None, timeout=None):
        req = urllib.request.Request(self.base_url + path, method=method)
        req.add_header("Content-Type", "application/json")
        data = json.dumps(payload).encode() if payload is not None else None
        try:
            with urllib.request.urlopen(req, data=data, timeout=timeout or VERIFY_TIMEOUT) as r:
                return r.status, r.read().decode("utf-8", "replace")
        except urllib.error.HTTPError as e:
            return e.code, e.read().decode("utf-8", "replace")
        except Exception as e:
            return 0, json.dumps({"error": f"{type(e).__name__}: {e}"})

    def _chat_with_image(self, model: str, image_b64: str, prompt: str):
        payload = {
            "model": model,
            "messages": [{
                "role": "user",
                "content": [
                    {"type": "image_url",
                     "image_url": {"url": "data:image/png;base64," + image_b64}},
                    {"type": "text", "text": prompt},
                ],
            }],
            "max_tokens": 220,
            "temperature": 0.0,
        }
        st, body = self._http("POST", "/v1/chat/completions", payload)
        text = ""
        if st == 200:
            try:
                text = (json.loads(body).get("choices") or [{}])[0] \
                    .get("message", {}).get("content", "") or ""
            except Exception:
                text = ""
        return st, text, body

    # ---- probe -----------------------------------------------------------
    def probe(self, refresh: bool = False) -> dict:
        """Try candidates in order; the first that answers text over an image wins."""
        self.last_probe_time = time.time()
        if self.active_model and not refresh:
            return {"ok": True, "model": self.active_model, "probed": self.last_probe}
        trace, b64 = [], _tiny_test_image()
        for model in self.candidates:
            st, text, raw = self._chat_with_image(model, b64,
                                                  "Transcribe exactly the text visible in this image. Reply with the text only.")
            accepted = st == 200 and bool(text.strip())
            trace.append({"model": model, "status": st, "accepted": accepted,
                          "answer": text[:80], "error": None if accepted else raw[:220]})
            if accepted:
                self.active_model = model
                self.last_probe = trace
                return {"ok": True, "model": model, "probed": trace}
        self.active_model = None
        self.last_probe = trace
        return {"ok": False, "model": None, "probed": trace,
                "error": "no candidate vision model accepted image content"}

    def status(self, refresh: bool = False) -> dict:
        r = self.probe(refresh=refresh)
        return {"model": r.get("model"), "ok": r.get("ok", False)}

    def cached_status(self) -> dict:
        """Last known state — NO network. healthz stays instant; refresh
        happens in background threads."""
        return {"model": self.active_model,
                "ok": bool(self.active_model),
                "probed_once": self.last_probe is not None}

    # ---- verification ----------------------------------------------------
    def _parse_score_json(self, text: str) -> dict:
        """Tolerant JSON extraction from a chatty model answer."""
        if not text:
            raise ValueError("empty answer")
        m = re.search(r"\{[^{}]*\}", text, re.S)
        if not m:
            raise ValueError(f"no JSON object in answer: {text[:120]!r}")
        j = json.loads(m.group(0))
        score = float(j.get("score", 0.0))
        return {"matches": bool(j.get("matches", score >= 0.5)),
                "score": max(0.0, min(1.0, score)),
                "reason": str(j.get("reason", ""))[:300]}

    def verify(self, image_png_b64: str, candidate_text: str, category: str = None) -> dict:
        """Score candidate text against an image crop. Honest envelope."""
        if not candidate_text or not str(candidate_text).strip():
            return {"verifier": "vision", "model": None, "score": None,
                    "ok": False, "status": "unverified", "error": "empty candidate text"}
        if not image_png_b64:
            return {"verifier": "vision", "model": None, "score": None,
                    "ok": False, "status": "unverified", "error": "empty image"}
        p = self.probe()
        if not p.get("ok"):
            self.last_error = p.get("error")
            return {"verifier": "vision", "model": None, "score": None,
                    "ok": False, "status": "unverified",
                    "error": "no vision verifier available: " + str(p.get("error"))[:200]}
        prompt = VERIFY_PROMPT.format(candidate=str(candidate_text)[:1500])
        if category:
            prompt += f'\nDocument field category: "{category}".'
        st, text, raw = self._chat_with_image(self.active_model, image_png_b64, prompt)
        if st != 200:
            self.last_error = raw[:300]
            return {"verifier": "vision", "model": self.active_model, "score": None,
                    "ok": False, "status": "unverified", "error": f"verifier HTTP {st}: {raw[:200]}"}
        try:
            j = self._parse_score_json(text)
        except Exception as e:
            self.last_error = str(e)
            return {"verifier": "vision", "model": self.active_model, "score": None,
                    "ok": False, "status": "unverified",
                    "error": f"unparseable verifier answer: {e}", "raw_answer": text[:300]}
        return {"verifier": "vision", "model": self.active_model,
                "score": j["score"], "matches": j["matches"], "reason": j["reason"],
                "ok": True, "status": "verified"}


class JevVerifier:
    """MiniCPM-OCR-Jev score service — ON DEMAND, never deployed by us."""

    def __init__(self, url: str = None):
        self.url = (url or JEV_URL).strip()

    @property
    def configured(self) -> bool:
        return bool(self.url)

    def score(self, original_b64: str, render_b64: str, ocr_text: str) -> dict:
        if not self.configured:
            return {"verifier": "jev", "status": "not-configured", "score": None}
        payload = {"items": [{
            "original_image": original_b64,
            "render_image": render_b64,
            "ocr_text": ocr_text,
        }]}
        req = urllib.request.Request(self.url.rstrip("/") + "/v1/score", method="POST")
        req.add_header("Content-Type", "application/json")
        try:
            with urllib.request.urlopen(req, data=json.dumps(payload).encode(),
                                        timeout=VERIFY_TIMEOUT) as r:
                body = json.loads(r.read().decode("utf-8", "replace") or "{}")
        except urllib.error.HTTPError as e:
            return {"verifier": "jev", "status": "error", "score": None,
                    "error": f"HTTP {e.code}: {e.read().decode('utf-8', 'replace')[:200]}"}
        except Exception as e:
            return {"verifier": "jev", "status": "error", "score": None,
                    "error": f"{type(e).__name__}: {e}"}
        items = body.get("items") if isinstance(body, dict) else body
        prob = None
        if isinstance(items, list) and items:
            first = items[0]
            prob = first.get("prob_1", first.get("prob1", first.get("score")))
        return {"verifier": "jev", "status": "verified" if prob is not None else "error",
                "score": float(prob) if prob is not None else None,
                "error": None if prob is not None else "no prob_1 in response"}


# module-level shared instances (the service uses these)
vision = VisionVerifier()
jev = JevVerifier()


if __name__ == "__main__":
    import sys
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    print("probing canon vision candidates:", vision.candidates)
    p = vision.probe(refresh=True)
    print("active vision verifier:", p.get("model") or "(none)")
    for t in p.get("probed", []):
        print(f"  {t['model']:16s} status={t['status']} accepted={t['accepted']}"
              + ("" if t["accepted"] else f"  {t['error'][:150]}"))
    print("jev:", "configured -> " + jev.url if jev.configured else "not-configured (on-demand lane)")
    if p.get("ok"):
        b64 = _tiny_test_image()
        r = vision.verify(b64, "HELLO 4821")
        print("self-test verify:", json.dumps(r))
