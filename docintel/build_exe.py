"""Build the standalone Windows EXE for LEGION Document Intelligence.

Run with the docintel venv python:
    docintel\\venv\\Scripts\\python.exe docintel\\build_exe.py

Produces dist\\docintel\\ — docintel.exe + _internal (bundled python, cv2,
numpy, PIL, LiteParse, GUI shell). The OCR model dir (docintel\\models) is
copied NEXT TO the exe on first run so the model stays out of the unpack
path and remains swappable.
"""
import os
import shutil
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
PY = os.path.join(HERE, "venv", "Scripts", "python.exe")
DIST = os.path.join(HERE, "dist")

DATA = [
    ("docintel_gui.html", "."),
    ("manifest.webmanifest", "."),
    ("sw.js", "."),
    ("icon.svg", "."),
]

cmd = [PY, "-m", "PyInstaller", "--noconfirm", "--clean", "--onedir", "--name", "docintel",
       "--distpath", DIST, "--workpath", os.path.join(HERE, "build"),
       "--specpath", HERE]
for src, dst in DATA:
    cmd += ["--add-data", f"{os.path.join(HERE, src)};{dst}"]
# LiteParse is imported lazily inside the engine and loads a native module;
# force-collection keeps its binaries and data.
cmd += ["--collect-all", "liteparse"]
cmd += ["--hidden-import", "scanner", "--hidden-import", "verify",
        "--hidden-import", "intelligence"]
cmd += [os.path.join(HERE, "docintel_service.py")]

print("[build]", " ".join(cmd), flush=True)
rc = subprocess.call(cmd)
if rc != 0:
    print("GATE-FAIL: pyinstaller exited", rc)
    sys.exit(rc)

# Ship the model dir beside the exe (persistent, swappable, not unpacked).
app_dir = os.path.join(DIST, "docintel")
models_src = os.path.join(HERE, "models")
models_dst = os.path.join(app_dir, "models")
if os.path.isdir(models_src) and not os.path.isdir(models_dst):
    print("[models] copying OCRia-nano model dir (~99 MiB)...", flush=True)
    shutil.copytree(models_src, models_dst)

readme_dst = os.path.join(app_dir, "README.txt")
with open(readme_dst, "w", encoding="utf-8") as f:
    f.write(
        "LEGION Document Intelligence — standalone build\n"
        "=================================================\n\n"
        "Run:  docintel.exe\n"
        "  - Dashboard:  http://127.0.0.1:8620/\n"
        "  - Port/env:   DOCINTEL_PORT, DOCINTEL_HOME, LITEPARSE_MODEL_DIR,\n"
        "                DOCINTEL_VISION_MODELS, DOCINTEL_JEV_URL, LEGION_URL+LEGION_TOKEN\n"
        "  - records\\    the append-only audit archive (originals + all versions)\n"
        "  - models\\     OCRia-nano (keep next to the exe; delete to re-pull)\n\n"
        "Installable as an app: open the dashboard in Chrome/Edge -> Install\n"
        "(PWA manifest + service worker are served by the exe).\n")

print("GATE-PASS: build_exe ->", app_dir)
