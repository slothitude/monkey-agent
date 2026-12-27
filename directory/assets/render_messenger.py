"""Render a preview PNG of directory/assets/agent_messenger.svg geometry.
Mirrors the SVG primitives at 4x supersample — keep coordinates in sync."""
from PIL import Image, ImageDraw
import numpy as np

S = 4
W = 512 * S

def bbox(cx, cy, rx, ry=None):
    ry = rx if ry is None else ry
    return [(cx - rx) * S, (cy - ry) * S, (cx + rx) * S, (cy + ry) * S]

def hx(h):
    h = h.lstrip("#")
    return tuple(int(h[i:i + 2], 16) for i in (0, 2, 4))

c1, c2 = np.array(hx("#e18a5e"), float), np.array(hx("#b75836"), float)
xx, yy = np.meshgrid(np.arange(W), np.arange(W))
t = (xx + yy) / (2 * (W - 1))
grad = (c1[None, None, :] * (1 - t[..., None]) + c2[None, None, :] * t[..., None])
img = Image.fromarray(grad.astype(np.uint8), "RGB").convert("RGBA")
mask = Image.new("L", (W, W), 0)
ImageDraw.Draw(mask).rounded_rectangle([14 * S, 14 * S, 498 * S, 498 * S], radius=116 * S, fill=255)
img.putalpha(mask)
d = ImageDraw.Draw(img)

BROWN = hx("#6b4a38") + (255,)
TAN = hx("#f0cfa3") + (255,)
CREAM = hx("#f7ecd7") + (255,)
WHITE = (255, 255, 255, 255)
PUPIL = hx("#322a24") + (255,)
DARK = hx("#5d4130") + (255,)
HAT = hx("#211e1b") + (255,)
BAND = hx("#f3dfc0") + (255,)
BRIM = hx("#171513") + (255,)
CORAL = hx("#e18a5e") + (255,)

# big bubble: tail (polygon approximating the Q curve) + rounded rect
d.polygon([(150 * S, 350 * S), (118 * S, 408 * S), (196 * S, 366 * S)], fill=CREAM)
d.rounded_rectangle([92 * S, 118 * S, 420 * S, 366 * S], radius=64 * S, fill=CREAM)

# ears, head, patch
d.ellipse(bbox(178, 232, 30), fill=BROWN)
d.ellipse(bbox(334, 232, 30), fill=BROWN)
d.ellipse(bbox(178, 232, 17), fill=TAN)
d.ellipse(bbox(334, 232, 17), fill=TAN)
d.ellipse(bbox(256, 236, 74), fill=BROWN)
d.ellipse(bbox(216, 216, 24), fill=TAN)
d.ellipse(bbox(296, 216, 24), fill=TAN)
d.ellipse(bbox(256, 262, 58, 40), fill=TAN)

# eyes
d.ellipse(bbox(222, 220, 13, 15), fill=WHITE)
d.ellipse(bbox(290, 220, 13, 15), fill=WHITE)
d.ellipse(bbox(225, 223, 7), fill=PUPIL)
d.ellipse(bbox(287, 223, 7), fill=PUPIL)
d.ellipse(bbox(227.5, 219.5, 2), fill=WHITE)
d.ellipse(bbox(289.5, 219.5, 2), fill=WHITE)

def rotated_ellipse(cx, cy, rx, ry, angle, fill):
    pad = int(max(rx, ry) * S * 2)
    tmp = Image.new("RGBA", (pad, pad), (0, 0, 0, 0))
    td = ImageDraw.Draw(tmp)
    td.ellipse([pad / 2 - rx * S, pad / 2 - ry * S, pad / 2 + rx * S, pad / 2 + ry * S], fill=fill)
    tmp = tmp.rotate(angle, resample=Image.BICUBIC)
    img.alpha_composite(tmp, (int(cx * S - pad / 2), int(cy * S - pad / 2)))

rotated_ellipse(244, 258, 5, 7, 8, DARK)
rotated_ellipse(268, 258, 5, 7, 8, DARK)

# smile
p0, pc, p1 = (222 * S, 280 * S), (256 * S, 302 * S), (290 * S, 280 * S)
pts = []
for i in range(41):
    tt = i / 40
    pts.append(((1 - tt) ** 2 * p0[0] + 2 * tt * (1 - tt) * pc[0] + tt ** 2 * p1[0],
                (1 - tt) ** 2 * p0[1] + 2 * tt * (1 - tt) * pc[1] + tt ** 2 * p1[1]))
d.line(pts, fill=DARK, width=7 * S, joint="curve")
for pt in (p0, p1):
    d.ellipse([pt[0] - 3.5 * S, pt[1] - 3.5 * S, pt[0] + 3.5 * S, pt[1] + 3.5 * S], fill=DARK)

# top hat (rotate -7 like SVG group: PIL rotate(7))
hat = Image.new("RGBA", (W, W), (0, 0, 0, 0))
hd = ImageDraw.Draw(hat)
hd.rounded_rectangle([196 * S, 92 * S, 316 * S, 168 * S], radius=12 * S, fill=HAT)
hd.rounded_rectangle([208 * S, 102 * S, 228 * S, 160 * S], radius=9 * S, fill=(255, 255, 255, 20))
hd.rounded_rectangle([196 * S, 148 * S, 316 * S, 166 * S], radius=4 * S, fill=BAND)
hd.ellipse(bbox(256, 166, 92, 16), fill=BRIM)
hat = hat.rotate(7, resample=Image.BICUBIC, center=(256 * S, 150 * S))
img.alpha_composite(hat)

# reply bubble + typing dots
d.polygon([(428 * S, 430 * S), (448 * S, 456 * S), (402 * S, 442 * S)], fill=HAT)
d.rounded_rectangle([322 * S, 386 * S, 440 * S, 450 * S], radius=26 * S, fill=HAT)
for cx in (352, 380, 408):
    d.ellipse(bbox(cx, 418, 9), fill=CORAL)

out = img.resize((512, 512), Image.LANCZOS)
out.save(r"C:\Users\aaron\Desktop\minion\shots\agent_messenger_preview.png")
print("saved shots/agent_messenger_preview.png")
