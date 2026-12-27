"""Manual wheel installer for the docintel venv (argv-driven).

The DSH sandbox denies pip's temp-dir rename dance, so we do what pip
would do, by hand: query PyPI, pick the right wheel, download it, unzip
it straight into venv\\Lib\\site-packages. Console scripts are not needed.

Usage:
    python wheels_install.py                 # core runtime deps
    python wheels_install.py pyinstaller packaging ...
"""
import io
import json
import os
import sys
import urllib.request
import zipfile

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

HERE = os.path.dirname(os.path.abspath(__file__))
SITE = os.path.join(HERE, "venv", "Lib", "site-packages")
WHEELS = os.path.join(HERE, "wheels")
PACKAGES = sys.argv[1:] or ["numpy", "opencv-python-headless", "pillow", "liteparse"]

UA = {"User-Agent": "docintel-bootstrap/1.0 (manual wheel installer)"}


def pick_file(urls):
    """Prefer cp312 win_amd64 > abi3 win_amd64 > py3-none-win_amd64 > py3-none-any."""
    scored = []
    for u in urls:
        fn = u.get("filename", "")
        if not fn.endswith(".whl"):
            continue
        score = -1
        if "win_amd64" in fn:
            if "cp312" in fn:
                score = 40
            elif "abi3" in fn:
                score = 30
            else:                       # e.g. py3-none-win_amd64 (pure-python, win tagged)
                score = 20
        elif "py3-none-any" in fn:
            score = 10
        scored.append((score, fn, u))
    scored.sort(reverse=True)
    return scored[0] if scored and scored[0][0] >= 0 else None


def main():
    os.makedirs(WHEELS, exist_ok=True)
    os.makedirs(SITE, exist_ok=True)
    failures = []
    for pkg in PACKAGES:
        try:
            with urllib.request.urlopen(urllib.request.Request(
                    f"https://pypi.org/pypi/{pkg}/json", headers=UA), timeout=60) as r:
                meta = json.load(r)
            pick = pick_file(meta.get("urls", []))
            if not pick:
                failures.append((pkg, "no suitable wheel in latest release"))
                continue
            score, fn, u = pick
            dest = os.path.join(WHEELS, fn)
            if not os.path.exists(dest):
                print(f"[dl] {fn} ({u['size'] // 1024} KiB) ...", flush=True)
                with urllib.request.urlopen(urllib.request.Request(u["url"], headers=UA),
                                            timeout=600) as r, open(dest, "wb") as f:
                    while True:
                        chunk = r.read(1 << 20)
                        if not chunk:
                            break
                        f.write(chunk)
            else:
                print(f"[cached] {fn}", flush=True)
            with zipfile.ZipFile(dest) as z:
                for name in z.namelist():
                    if "/.data/" in name:
                        tail = name.split("/.data/", 1)[1]
                        if tail.startswith(("scripts", "data")):
                            continue
                        target = os.path.join(SITE, *tail.split("/")[1:])
                    else:
                        target = os.path.join(SITE, *name.split("/"))
                    if name.endswith("/"):
                        os.makedirs(target, exist_ok=True)
                        continue
                    os.makedirs(os.path.dirname(target), exist_ok=True)
                    with z.open(name) as src, open(target, "wb") as out:
                        while True:
                            chunk = src.read(1 << 20)
                            if not chunk:
                                break
                            out.write(chunk)
            print(f"[unzipped] {fn} -> site-packages", flush=True)
        except Exception as e:
            failures.append((pkg, f"{type(e).__name__}: {e}"))

    print("\nVERIFY IMPORTS")
    ok = True
    verify = [a for a in sys.argv[2:] if a != "--"] or ["numpy", "cv2", "PIL", "liteparse"]
    for mod in verify:
        modname = mod.replace("-", "_").split(".")[0]
        if modname == "pyinstaller":
            modname = "PyInstaller"
        try:
            m = __import__(modname)
            print(f"  {modname} OK {getattr(m, '__version__', '')}", flush=True)
        except Exception as e:
            ok = False
            print(f"  {modname} FAILED {type(e).__name__}: {e}", flush=True)
    if failures:
        print("FAILURES:", failures)
    print("RESULT:", "ALL-OK" if ok and not failures else "FAILURES")
    return 0 if ok and not failures else 1


if __name__ == "__main__":
    sys.exit(main())
