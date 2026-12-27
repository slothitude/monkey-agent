"""Smoke test the FROZEN exe on :8621 (house gate style)."""
import base64
import io
import json
import sys
import time
import urllib.error
import urllib.request

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

BASE = "http://127.0.0.1:8621"
steps = []


def check(name, ok):
    steps.append(bool(ok))
    print(("  ✓ " if ok else "  ✗ ") + name)


def call(path, data=None, method=None, hdr=None, t=180):
    req = urllib.request.Request(BASE + path, method=method or ("POST" if data is not None else "GET"))
    for k, v in (hdr or {}).items():
        req.add_header(k, v)
    try:
        with urllib.request.urlopen(req, data=data, timeout=t) as r:
            return r.status, json.loads(r.read())
    except urllib.error.HTTPError as e:
        try:
            return e.code, json.loads(e.read())
        except Exception:
            return e.code, {}
    except Exception as e:
        return 0, {"error": f"{type(e).__name__}: {e}"}


# wait for the exe
up = False
for _ in range(30):
    st, h = call("/healthz", t=5)
    if st == 200:
        up = True
        break
    time.sleep(2)
check("frozen exe healthz reachable", up)
check("exe ocr loaded + honest verifiers",
      (h.get("ocr") or {}).get("loaded") is True
      and "vision" in (h.get("verifiers") or {}) and h.get("ok") is True)

from PIL import Image, ImageDraw, ImageFont


def font(sz, bold=False):
    for p in ([r"C:\Windows\Fonts\arialbd.ttf"] if bold else []) + [r"C:\Windows\Fonts\arial.ttf"]:
        try:
            return ImageFont.truetype(p, sz)
        except Exception:
            continue
    return ImageFont.load_default()


img = Image.new("RGB", (1654, 2338), "white")
d = ImageDraw.Draw(img)
d.text((160, 150), "FROZEN EXE SMOKE TEST", fill="black", font=font(88, True))
d.text((160, 330), "ORDER #SMOKE-9042", fill="black", font=font(66, True))
d.text((160, 470), "TOTAL: AU$77.50", fill="black", font=font(72, True))
buf = io.BytesIO()
img.save(buf, format="PNG")
png = buf.getvalue()

st, sc = call("/v1/scan", data=png, hdr={"Content-Type": "application/octet-stream"}, t=120)
check("exe scan: verdict ok + three versions + rectified",
      st == 200 and (sc.get("quality") or {}).get("verdict") == "ok"
      and all(k in (sc.get("images") or {}) for k in ("colour", "enhanced", "binary"))
      and bool(sc.get("rectified")))
check("exe scan preserves original bytes",
      base64.b64decode(sc.get("original_b64", "")) == png)

st, rd = call("/v1/read", data=png, hdr={"Content-Type": "application/octet-stream"}, t=300)
md = (rd.get("ocr") or {}).get("markdown", "")
check("exe read: pipeline ok with decision",
      st == 200 and rd.get("ok") is True and rd.get("decision") in ("verified", "unverified"))
check("exe read: extraction needles (#SMOKE-9042 / 77.50)",
      "9042" in md and "77.50" in md)
check("exe read: verifications present",
      len(rd.get("verifications") or []) > 0 and rd.get("intelligence"))

st, lk = call("/v1/lookup", data=json.dumps({"term": "9042"}).encode(),
              hdr={"Content-Type": "application/json"}, t=60)
check("exe lookup returns provenance passage",
      st == 200 and len(lk.get("passages") or []) > 0
      and all(p.get("doc_id") and p.get("page") is not None for p in lk.get("passages")))

st, gui = call("/", t=15)
try:
    raw = urllib.request.urlopen(BASE + "/", timeout=15).read()
    gui_ok = st >= 0 and b"<!DOCTYPE html" in raw[:64] and b"manifest" in raw
except Exception:
    gui_ok = False
check("exe serves the PWA dashboard", gui_ok)

print("-" * 60)
passed = sum(1 for s in steps if s)
print(f"steps: {passed}/{len(steps)} passed")
print("GATE-PASS: exe-smoke" if passed == len(steps) else "GATE-FAIL: exe-smoke")
sys.exit(0 if passed == len(steps) else 1)
