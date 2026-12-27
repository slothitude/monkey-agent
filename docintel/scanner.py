#!/usr/bin/env python3
"""LEGION Document Intelligence — Stage 1: OpenCV acquisition.

Finds the paper in a photo, flattens it, cleans it, and judges it
honestly. The classic photocopier front-end, per owner canon:

    edge detect + contours  -> find the page
    polygon approx          -> four corners
    perspective transform   -> flatten (rectify)
    Hough median angle      -> rotation fix (deskew)
    background illumination -> shadow removal
    CLAHE + denoise + sharpen -> OCR-enhanced grayscale (B)
    adaptive threshold      -> binary (C)

THREE versions per page, all preserved:
    A colour    — the rectified page in original colour (the evidence)
    B enhanced  — shadow-removed grayscale, contrast-fixed, denoised, sharpened
    C binary    — adaptive threshold, for structure/bboxes

QUALITY GATE (runs before OCR — a photocopier that lies is worse than
one that says "re-shoot"): four corners visible? blur? glare? brightness?
text contrast? resolution sufficient? Poor quality returns an honest
"re-shoot-needed" verdict with reasons — never garbage text.

Importable (scanner.acquire / scanner.quality_report) AND standalone:

    python scanner.py photo.jpg --out pages/            # writes A/B/C + quality.json

Requires: opencv-python-headless, numpy (installed in docintel\\venv).
"""
from __future__ import annotations

import argparse
import base64
import json
import os
import sys

import cv2
import numpy as np

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

# Quality-gate thresholds (tuned for a rectified page around 1200-2500 px wide).
MIN_LONG_EDGE = 800          # resolution: rectified long edge, px
BLUR_VARIANCE_MIN = 30.0     # variance of Laplacian below this = too blurry
GLARE_FRACTION = 0.03        # >3% near-saturated pixels = glare
BRIGHTNESS_MIN = 60.0        # mean luminance below this = too dark
BRIGHTNESS_MAX = 228.0       # mean luminance above this = washed out
TEXT_COVERAGE_MIN = 0.004    # <0.4% dark pixels = text too light / missing
TEXT_COVERAGE_MAX = 0.75     # >75% dark pixels = too dark / inverted


# --------------------------------------------------------------------------
# helpers
# --------------------------------------------------------------------------
def decode_image(data: bytes) -> np.ndarray:
    """Raw image bytes -> BGR ndarray. Raises ValueError on undecodable bytes."""
    arr = np.frombuffer(data, dtype=np.uint8)
    img = cv2.imdecode(arr, cv2.IMREAD_COLOR)
    if img is None:
        raise ValueError("bytes are not a decodable image (png/jpg/...)")
    return img


def encode_png(img: np.ndarray) -> bytes:
    ok, buf = cv2.imencode(".png", img)
    if not ok:
        raise ValueError("png encode failed")
    return buf.tobytes()


def order_corners(pts: np.ndarray) -> np.ndarray:
    """Order 4 points: top-left, top-right, bottom-right, bottom-left."""
    pts = np.array(pts, dtype="float32").reshape(4, 2)
    s = pts.sum(axis=1)
    d = np.diff(pts, axis=1).reshape(-1)
    tl = pts[np.argmin(s)]
    br = pts[np.argmax(s)]
    tr = pts[np.argmin(d)]
    bl = pts[np.argmax(d)]
    return np.array([tl, tr, br, bl], dtype="float32")


# --------------------------------------------------------------------------
# document detection
# --------------------------------------------------------------------------
def find_document(img: np.ndarray) -> dict:
    """Find the page in the photo.

    Returns {corners: [[x,y]x4 ordered tl,tr,br,bl] | None,
             method: "quad" | "min-area-rect" | "full-page-scan" | "full-frame"}.
    corners is None when no quad was found; "full-page-scan" means the page
    fills the whole frame (a flat scan) — the paper IS the frame, which the
    quality gate accepts, while a true "full-frame" miss still flags the
    corner check."""
    h, w = img.shape[:2]
    gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
    blurred = cv2.GaussianBlur(gray, (5, 5), 0)
    edges = cv2.Canny(blurred, 50, 150)
    edges = cv2.dilate(edges, np.ones((3, 3), np.uint8), iterations=2)

    contours, _ = cv2.findContours(edges, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    if contours:
        biggest = sorted(contours, key=cv2.contourArea, reverse=True)[:6]
        frame_area = float(h * w)
        for c in biggest:
            area = cv2.contourArea(c)
            if area < 0.15 * frame_area:
                continue  # too small to be the page
            peri = cv2.arcLength(c, True)
            # tightest epsilon first: 0.02*peri (~145px at photo scale) cuts
            # the detected quad well inside the paper and clips real margins
            for eps_frac in (0.005, 0.01, 0.02):
                approx = cv2.approxPolyDP(c, eps_frac * peri, True)
                if len(approx) == 4:
                    return {"corners": order_corners(approx).tolist(), "method": "quad"}
        # no clean quad: fall back to the rotated min-area rect of the largest blob
        c = biggest[0]
        box = cv2.boxPoints(cv2.minAreaRect(c))
        if cv2.contourArea(c) >= 0.10 * frame_area:
            return {"corners": order_corners(box).tolist(), "method": "min-area-rect"}
    # no page quad at all: is the paper simply the whole frame (flat scan)?
    ring = np.concatenate([gray[:3, :].ravel(), gray[-3:, :].ravel(),
                           gray[:, :3].ravel(), gray[:, -3:].ravel()])
    if float(np.median(ring)) > 200:
        return {"corners": None, "method": "full-page-scan"}
    return {"corners": None, "method": "full-frame"}


def four_point_transform(img: np.ndarray, corners) -> np.ndarray:
    """Flatten the quad defined by corners (tl,tr,br,bl) onto a straight page.

    The quad is dilated ~1.5% outward about its centroid first: edge-detect
    quads land slightly INSIDE the paper, and clipping the outer strip cuts
    real text (margins, right-hand columns)."""
    pts = np.array(corners, dtype="float32")
    centroid = pts.mean(axis=0)
    pts = (centroid + (pts - centroid) * 1.015).astype("float32")
    (tl, tr, br, bl) = pts
    w_top = np.linalg.norm(tr - tl)
    w_bot = np.linalg.norm(br - bl)
    h_left = np.linalg.norm(bl - tl)
    h_right = np.linalg.norm(br - tr)
    out_w = int(max(w_top, w_bot))
    out_h = int(max(h_left, h_right))
    out_w, out_h = max(out_w, 32), max(out_h, 32)
    dst = np.array(
        [[0, 0], [out_w - 1, 0], [out_w - 1, out_h - 1], [0, out_h - 1]],
        dtype="float32",
    )
    m = cv2.getPerspectiveTransform(pts, dst)
    return cv2.warpPerspective(
        img, m, (out_w, out_h), flags=cv2.INTER_CUBIC,
        borderMode=cv2.BORDER_REPLICATE,
    )


def deskew(img: np.ndarray) -> tuple[np.ndarray, float]:
    """Rotation fix: median angle of long near-horizontal Hough lines -> 0.

    Returns (rotated_image, corrected_angle_degrees)."""
    gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY) if img.ndim == 3 else img
    edges = cv2.Canny(gray, 60, 180)
    lines = cv2.HoughLinesP(
        edges, rho=1, theta=np.pi / 180, threshold=90,
        minLineLength=max(img.shape[1] // 4, 60), maxLineGap=20,
    )
    if lines is not None and lines.ndim == 3:      # cv2 < 5 returns (N,1,4)
        lines = lines[:, 0, :]
    angles = []
    if lines is not None:
        for x1, y1, x2, y2 in lines[:, :4]:         # cv2 5.x returns (N,4)
            a = np.degrees(np.arctan2(y2 - y1, x2 - x1))
            if abs(a) < 15.0:  # only near-horizontal text/baseline lines
                angles.append(a)
    if len(angles) < 4:
        return img, 0.0
    angle = float(np.median(angles))
    if abs(angle) < 0.4:
        return img, 0.0
    h, w = img.shape[:2]
    m = cv2.getRotationMatrix2D((w // 2, h // 2), angle, 1.0)
    rotated = cv2.warpAffine(
        img, m, (w, h), flags=cv2.INTER_CUBIC,
        borderMode=cv2.BORDER_REPLICATE,
    )
    return rotated, angle


# --------------------------------------------------------------------------
# cleanup stages
# --------------------------------------------------------------------------
def remove_shadows(gray: np.ndarray) -> np.ndarray:
    """Shadow removal via background illumination: estimate the slowly
    varying illumination with a large morphological close, then divide."""
    kernel = cv2.getStructuringElement(
        cv2.MORPH_ELLIPSE,
        (max(gray.shape[1] // 12, 31) | 1, max(gray.shape[0] // 12, 31) | 1),
    )
    background = cv2.morphologyEx(gray, cv2.MORPH_CLOSE, kernel)
    background = cv2.medianBlur(background, 31)
    g = gray.astype(np.float32)
    b = background.astype(np.float32)
    b[b == 0] = 1.0
    norm = np.clip((g / b) * 255.0, 0, 255).astype(np.uint8)
    return norm


def enhance(gray_clean: np.ndarray) -> np.ndarray:
    """B: contrast (CLAHE) -> denoise -> unsharp-mask sharpen."""
    clahe = cv2.createCLAHE(clipLimit=2.0, tileGridSize=(8, 8))
    eq = clahe.apply(gray_clean)
    den = cv2.fastNlMeansDenoising(eq, None, h=8, templateWindowSize=7, searchWindowSize=21)
    blur = cv2.GaussianBlur(den, (0, 0), 3)
    sharp = cv2.addWeighted(den, 1.5, blur, -0.5, 0)
    return sharp


def binarize(enhanced_gray: np.ndarray) -> np.ndarray:
    """C: adaptive threshold + speck cleanup."""
    binimg = cv2.adaptiveThreshold(
        enhanced_gray, 255, cv2.ADAPTIVE_THRESH_GAUSSIAN_C,
        cv2.THRESH_BINARY, blockSize=35, C=15,
    )
    binimg = cv2.morphologyEx(binimg, cv2.MORPH_OPEN, np.ones((2, 2), np.uint8))
    return binimg


# --------------------------------------------------------------------------
# quality gate
# --------------------------------------------------------------------------
def quality_gate(colour: np.ndarray, enhanced: np.ndarray, corners_found: bool,
                 method: str) -> dict:
    """Judge the rectified page. Honest verdict: ok | re-shoot-needed + reasons.

    Checks owner canon: four corners visible? blur? glare? text too dark or
    washed? resolution sufficient?"""
    gray = cv2.cvtColor(colour, cv2.COLOR_BGR2GRAY) if colour.ndim == 3 else colour
    h, w = gray.shape[:2]
    reasons = []

    # corners
    if not corners_found:
        reasons.append("four page corners not visible (edge detect found no page quad)")

    # blur: variance of Laplacian on the enhanced page
    lap_var = float(cv2.Laplacian(enhanced, cv2.CV_64F).var())
    blur_score = round(lap_var, 2)
    if lap_var < BLUR_VARIANCE_MIN:
        reasons.append(f"too blurry (laplacian variance {blur_score} < {BLUR_VARIANCE_MIN})")

    # glare: near-saturated pixels + blob check. A uniformly bright page is
    # just white paper (a flat scan is ~100% saturated); glare is a specular
    # hotspot on an otherwise darker photo, so the check only fires when the
    # page is NOT uniformly bright.
    sat_frac = float(np.count_nonzero(gray >= 250)) / float(h * w)
    brightness = round(float(gray.mean()), 1)
    glare = sat_frac > GLARE_FRACTION and brightness < BRIGHTNESS_MAX - 8
    if glare:
        reasons.append(f"glare detected ({sat_frac:.1%} of page near-saturated)")

    # brightness — "washed out" is bright AND inkless (contrast gone); a
    # pristine white scan is bright WITH ink, which is just paper.
    binimg = binarize(enhanced)
    ink_frac = float(np.count_nonzero(binimg == 0)) / float(h * w)
    if brightness < BRIGHTNESS_MIN:
        reasons.append(f"too dark to read (mean luminance {brightness} < {BRIGHTNESS_MIN})")
    elif brightness > BRIGHTNESS_MAX and ink_frac < TEXT_COVERAGE_MIN:
        reasons.append(f"washed out / blank (mean luminance {brightness}, ink {ink_frac:.3%})")

    # text contrast: share of dark ink in the binary page
    if ink_frac < TEXT_COVERAGE_MIN:
        reasons.append(f"text too light or missing (ink coverage {ink_frac:.3%})")
    elif ink_frac > TEXT_COVERAGE_MAX:
        reasons.append(f"page too dark / inverted (ink coverage {ink_frac:.1%})")

    # resolution
    long_edge = max(w, h)
    if long_edge < MIN_LONG_EDGE:
        reasons.append(f"resolution insufficient (long edge {long_edge}px < {MIN_LONG_EDGE}px)")

    return {
        "corners_found": bool(corners_found),
        "corner_method": method,
        "blur_score": blur_score,
        "glare": bool(glare),
        "glare_fraction": round(sat_frac, 5),
        "brightness": brightness,
        "ink_coverage": round(ink_frac, 5),
        "resolution_px": {"width": int(w), "height": int(h)},
        "verdict": "re-shoot-needed" if reasons else "ok",
        "reasons": reasons,
    }


# --------------------------------------------------------------------------
# the pipeline
# --------------------------------------------------------------------------
def acquire(data: bytes) -> dict:
    """Full Stage 1 on raw image bytes.

    Returns {ok, quality, images:{colour,enhanced,binary} (png bytes),
             corners, deskew_angle, source_sha256} — or {ok:False, error}."""
    import hashlib

    try:
        img = decode_image(data)
    except ValueError as e:
        return {"ok": False, "error": str(e)}

    found = find_document(img)
    corners = found["corners"]
    corners_ok = corners is not None or found["method"] == "full-page-scan"
    if corners is not None:
        page = four_point_transform(img, corners)
    else:
        page = img.copy()  # flat scan or full-frame fallback
    page, angle = deskew(page)

    gray = cv2.cvtColor(page, cv2.COLOR_BGR2GRAY)
    clean = remove_shadows(gray)
    enh = enhance(clean)
    binimg = binarize(enh)

    quality = quality_gate(page, enh, corners_ok, found["method"])
    return {
        "ok": True,
        "quality": quality,
        "corners": corners,
        "deskew_angle": round(angle, 2),
        "images": {
            "colour": encode_png(page),      # A — evidence
            "enhanced": encode_png(enh),     # B — OCR input
            "binary": encode_png(binimg),    # C — structure
        },
        "source_sha256": hashlib.sha256(data).hexdigest(),
    }


def quality_report(data: bytes) -> dict:
    """Quality verdict only (what /v1/scan exposes)."""
    r = acquire(data)
    if not r.get("ok"):
        return r
    return {"ok": True, "quality": r["quality"], "deskew_angle": r["deskew_angle"],
            "source_sha256": r["source_sha256"]}


# --------------------------------------------------------------------------
# standalone CLI
# --------------------------------------------------------------------------
def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="docintel scanner — find paper, flatten, clean, judge")
    ap.add_argument("image", help="path to the photo")
    ap.add_argument("--out", default="pages", help="output directory (default ./pages)")
    args = ap.parse_args(argv)

    with open(args.image, "rb") as f:
        data = f.read()
    r = acquire(data)
    if not r.get("ok"):
        print(json.dumps(r, indent=2))
        return 1

    os.makedirs(args.out, exist_ok=True)
    stem = os.path.splitext(os.path.basename(args.image))[0]
    for name, blob in r["images"].items():
        path = os.path.join(args.out, f"{stem}.{name}.png")
        with open(path, "wb") as f:
            f.write(blob)
    out = {
        "quality": r["quality"],
        "deskew_angle": r["deskew_angle"],
        "corners": r["corners"],
        "written": [os.path.join(args.out, f"{stem}.{n}.png") for n in r["images"]],
    }
    with open(os.path.join(args.out, f"{stem}.quality.json"), "w", encoding="utf-8") as f:
        json.dump(out, f, indent=2)
    print(json.dumps(out, indent=2))
    return 0 if r["quality"]["verdict"] == "ok" else 2


if __name__ == "__main__":
    sys.exit(main())
