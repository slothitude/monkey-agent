"""Render assets/minion_icon_512.png from the same geometry as minion_icon.svg.

Headless Edge can't run under the DSH sandbox (mojo IPC needs named pipes),
so this Pillow renderer draws the identical primitives at 4x supersample and
downscales with LANCZOS. Keep coordinates in sync with the SVG.
"""
from PIL import Image, ImageDraw
import numpy as np

S = 4                # supersample factor
W = 512 * S          # working canvas

def bbox(cx, cy, rx, ry=None):
    ry = rx if ry is None else ry
    return [(cx - rx) * S, (cy - ry) * S, (cx + rx) * S, (cy + ry) * S]

def hx(h):
    h = h.lstrip("#")
    return tuple(int(h[i:i + 2], 16) for i in (0, 2, 4))

# --- badge with diagonal gradient ------------------------------------------
c1, c2 = np.array(hx("#e18a5e"), float), np.array(hx("#b75836"), float)
xx, yy = np.meshgrid(np.arange(W), np.arange(W))
t = (xx + yy) / (2 * (W - 1))
grad = (c1[None, None, :] * (1 - t[..., None]) + c2[None, None, :] * t[..., None])
img = Image.fromarray(grad.astype(np.uint8), "RGB").convert("RGBA")

mask = Image.new("L", (W, W), 0)
ImageDraw.Draw(mask).rounded_rectangle([14 * S, 14 * S, 498 * S, 498 * S],
                                       radius=116 * S, fill=255)
img.putalpha(mask)
d = ImageDraw.Draw(img)

BROWN = hx("#6b4a38") + (255,)
TAN = hx("#f0cfa3") + (255,)
WHITE = (255, 255, 255, 255)
PUPIL = hx("#322a24") + (255,)
DARK = hx("#5d4130") + (255,)
HAT = hx("#211e1b") + (255,)
BAND = hx("#f3dfc0") + (255,)
BRIM = hx("#171513") + (255,)

# --- ears, head, face patch --------------------------------------------------
d.ellipse(bbox(112, 312, 54), fill=BROWN)
d.ellipse(bbox(400, 312, 54), fill=BROWN)
d.ellipse(bbox(112, 312, 30), fill=TAN)
d.ellipse(bbox(400, 312, 30), fill=TAN)
d.ellipse(bbox(256, 318, 132), fill=BROWN)
d.ellipse(bbox(204, 290, 42), fill=TAN)
d.ellipse(bbox(308, 290, 42), fill=TAN)
d.ellipse(bbox(256, 356, 106, 76), fill=TAN)

# --- eyes ---------------------------------------------------------------------
d.ellipse(bbox(212, 294, 16, 19), fill=WHITE)
d.ellipse(bbox(300, 294, 16, 19), fill=WHITE)
d.ellipse(bbox(215, 297, 9), fill=PUPIL)
d.ellipse(bbox(297, 297, 9), fill=PUPIL)
d.ellipse(bbox(218, 293.5, 2.6), fill=WHITE)
d.ellipse(bbox(300, 293.5, 2.6), fill=WHITE)

# --- nostrils (rotated ellipses via tiny layers) -------------------------------
def rotated_ellipse(cx, cy, rx, ry, angle, fill):
    pad = int(max(rx, ry) * S * 2)
    tmp = Image.new("RGBA", (pad, pad), (0, 0, 0, 0))
    td = ImageDraw.Draw(tmp)
    td.ellipse([pad / 2 - rx * S, pad / 2 - ry * S,
                pad / 2 + rx * S, pad / 2 + ry * S], fill=fill)
    tmp = tmp.rotate(angle, resample=Image.BICUBIC)  # + = CCW, matches SVG rotate(-a)
    img.alpha_composite(tmp, (int(cx * S - pad / 2), int(cy * S - pad / 2)))

rotated_ellipse(240, 354, 6.5, 8.5, 8, DARK)
rotated_ellipse(272, 354, 6.5, 8.5, 8, DARK)

# --- smile (quadratic bezier) ---------------------------------------------------
p0 = (214 * S, 386 * S)
pc = (256 * S, 414 * S)
p1 = (298 * S, 386 * S)
pts = []
for i in range(41):
    tt = i / 40
    pts.append(((1 - tt) ** 2 * p0[0] + 2 * tt * (1 - tt) * pc[0] + tt ** 2 * p1[0],
                (1 - tt) ** 2 * p0[1] + 2 * tt * (1 - tt) * pc[1] + tt ** 2 * p1[1]))
d.line(pts, fill=DARK, width=8 * S, joint="curve")
for pt in (p0, p1):  # round caps
    d.ellipse([pt[0] - 4 * S, pt[1] - 4 * S, pt[0] + 4 * S, pt[1] + 4 * S], fill=DARK)

# --- top hat (drawn straight, then rotated -7 deg like the SVG group) -----------
hat = Image.new("RGBA", (W, W), (0, 0, 0, 0))
hd = ImageDraw.Draw(hat)
hd.rounded_rectangle([178 * S, 84 * S, 334 * S, 214 * S], radius=16 * S, fill=HAT)
hd.rounded_rectangle([192 * S, 96 * S, 218 * S, 198 * S], radius=12 * S, fill=(255, 255, 255, 20))
hd.rounded_rectangle([178 * S, 172 * S, 334 * S, 202 * S], radius=4 * S, fill=BAND)
hd.ellipse(bbox(256, 212, 124, 25), fill=BRIM)
hat = hat.rotate(7, resample=Image.BICUBIC, center=(256 * S, 200 * S))
img.alpha_composite(hat)

# --- downscale + save ------------------------------------------------------------
out = img.resize((512, 512), Image.LANCZOS)
out.save(r"C:\Users\aaron\Desktop\minion\assets\minion_icon_512.png")
out.resize((64, 64), Image.LANCZOS).save(r"C:\Users\aaron\Desktop\minion\assets\minion_icon_64.png")
print("saved minion_icon_512.png and minion_icon_64.png")
