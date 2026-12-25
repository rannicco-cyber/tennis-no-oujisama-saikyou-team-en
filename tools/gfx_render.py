import argparse
import json
import os
import re
import sys
from collections import defaultdict
from typing import Dict, List, Optional, Tuple

import numpy as np
from PIL import Image, ImageDraw, ImageFilter, ImageFont

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import common
import gfx_codec

GFX_DIR = os.path.join(common.TRANS_DIR, "gfx")
PATCHED_DIR = os.path.join(common.TRANS_DIR, "gfx_patched")
REVIEW_DIR = os.path.join(common.WORK_DIR, "gfx_review")

_FONTS_CFG = common.CONFIG.get("fonts", {})
FONT_BOLD = common.resolve_font_path(_FONTS_CFG.get("bold", ["segoeuib.ttf", "DejaVuSans-Bold.ttf", "LiberationSans-Bold.ttf"]))
FONT_ARIAL_B = common.resolve_font_path(_FONTS_CFG.get("arial_bold", ["arialbd.ttf", "LiberationSans-Bold.ttf", "DejaVuSans-Bold.ttf"]))
FONT_IMPACT = common.resolve_font_path(_FONTS_CFG.get("impact", ["impact.ttf", "DejaVuSans-Bold.ttf"]))
FONT_COND = common.resolve_font_path(_FONTS_CFG.get("condensed", ["bahnschrift.ttf", "DejaVuSansCondensed-Bold.ttf", "DejaVuSans-Bold.ttf"]))
FONT_VERD_B = common.resolve_font_path(_FONTS_CFG.get("verdana_bold", ["verdanab.ttf", "DejaVuSans-Bold.ttf"]))

_FONT_CACHE: Dict[Tuple[str, int], ImageFont.FreeTypeFont] = {}


def get_font(path: str, size: int) -> ImageFont.FreeTypeFont:
    key = (path, max(6, int(size)))
    if key not in _FONT_CACHE:
        _FONT_CACHE[key] = ImageFont.truetype(key[0], key[1])
    return _FONT_CACHE[key]


def fit_font(
    text: str,
    font_path: str,
    max_w: int,
    max_h: int,
    start_size: int = 24,
    min_size: int = 7,
    stroke_w: int = 0,
) -> Tuple[ImageFont.FreeTypeFont, Tuple[int, int, int, int]]:
    dummy = ImageDraw.Draw(Image.new("RGBA", (8, 8)))
    for sz in range(start_size, min_size - 1, -1):
        font = get_font(font_path, sz)
        bbox = dummy.textbbox((0, 0), text, font=font, stroke_width=stroke_w)
        tw = bbox[2] - bbox[0]
        th = bbox[3] - bbox[1]
        if tw <= max_w and th <= max_h:
            return font, bbox
    font = get_font(font_path, min_size)
    bbox = dummy.textbbox((0, 0), text, font=font, stroke_width=stroke_w)
    return font, bbox


def fit_multiline_font(
    lines: List[str],
    font_path: str,
    max_w: int,
    max_h: int,
    start_size: int = 18,
    min_size: int = 7,
    line_gap: int = 2,
    stroke_w: int = 0,
):
    dummy = ImageDraw.Draw(Image.new("RGBA", (8, 8)))
    for sz in range(start_size, min_size - 1, -1):
        font = get_font(font_path, sz)
        max_lw = 0
        total_h = 0
        bboxes = []
        for ln in lines:
            bb = dummy.textbbox((0, 0), ln if ln else " ", font=font, stroke_width=stroke_w)
            bboxes.append(bb)
            max_lw = max(max_lw, bb[2] - bb[0])
            total_h += (bb[3] - bb[1]) + line_gap
        total_h -= line_gap
        if max_lw <= max_w and total_h <= max_h:
            return font, bboxes, total_h
    font = get_font(font_path, min_size)
    bboxes = [dummy.textbbox((0, 0), ln if ln else " ", font=font, stroke_width=stroke_w) for ln in lines]
    total_h = sum((bb[3] - bb[1]) + line_gap for bb in bboxes) - line_gap
    return font, bboxes, total_h


def vis_bbox(arr: np.ndarray, alpha_thresh: int = 24) -> Optional[Tuple[int, int, int, int]]:
    ys, xs = np.where(arr[:, :, 3] > alpha_thresh)
    if len(xs) == 0:
        return None
    return (int(xs.min()), int(ys.min()), int(xs.max()), int(ys.max()))


def sample_fill_color(arr: np.ndarray, default=(240, 245, 255)) -> Tuple[int, int, int]:
    """Sample dominant visible text fill color (excluding dark outlines)."""
    mask = arr[:, :, 3] > 180
    if not np.any(mask):
        mask = arr[:, :, 3] > 60
    if not np.any(mask):
        return default
    rgb = arr[mask][:, :3].astype(np.float32)
    lum = 0.299 * rgb[:, 0] + 0.587 * rgb[:, 1] + 0.114 * rgb[:, 2]
    bright = rgb[lum > max(65.0, float(np.percentile(lum, 55)))]
    if len(bright) == 0:
        bright = rgb
    med = np.median(bright, axis=0)
    return (int(med[0]), int(med[1]), int(med[2]))


def has_dark_outline(arr: np.ndarray) -> bool:
    mask = arr[:, :, 3] > 180
    if mask.sum() < 20:
        return False
    rgb = arr[mask][:, :3].astype(np.float32)
    lum = 0.299 * rgb[:, 0] + 0.587 * rgb[:, 1] + 0.114 * rgb[:, 2]
    dark_frac = float((lum < 45).sum()) / len(lum)
    bright_frac = float((lum > 100).sum()) / len(lum)
    return dark_frac > 0.12 and bright_frac > 0.12


def has_soft_glow(arr: np.ndarray) -> bool:
    a = arr[:, :, 3]
    semi = ((a >= 15) & (a <= 190)).sum()
    solid = (a > 190).sum()
    return solid > 0 and semi > solid * 0.4


def sample_glow_color(arr: np.ndarray, default=(95, 195, 255)) -> Tuple[int, int, int]:
    a = arr[:, :, 3]
    halo = (a >= 20) & (a <= 160)
    if halo.sum() < 15:
        return default
    med = np.median(arr[halo][:, :3], axis=0)
    return (int(med[0]), int(med[1]), int(med[2]))


def draw_glow_text(
    canvas_size: Tuple[int, int],
    text: str,
    font: ImageFont.FreeTypeFont,
    pos: Tuple[int, int],
    fill=(255, 255, 255, 255),
    glow_rgb=(95, 195, 255),
    radius: float = 2.6,
    glow_strength: int = 2,
    stroke_w: int = 0,
    stroke_fill=(0, 0, 0, 255),
) -> Image.Image:
    w, h = canvas_size
    base = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    # Draw crisp mask for glow
    g_layer = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    gd = ImageDraw.Draw(g_layer)
    gd.text(pos, text, font=font, fill=(glow_rgb[0], glow_rgb[1], glow_rgb[2], 255), stroke_width=1, stroke_fill=(glow_rgb[0], glow_rgb[1], glow_rgb[2], 255))
    blurred = g_layer.filter(ImageFilter.GaussianBlur(radius=radius))
    for _ in range(glow_strength):
        base = Image.alpha_composite(base, blurred)

    # Second tighter brighter inner glow
    inner = g_layer.filter(ImageFilter.GaussianBlur(radius=max(0.8, radius * 0.45)))
    base = Image.alpha_composite(base, inner)

    # Crisp foreground text
    fg = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    fd = ImageDraw.Draw(fg)
    fd.text(pos, text, font=font, fill=fill, stroke_width=stroke_w, stroke_fill=stroke_fill)
    return Image.alpha_composite(base, fg)


# ---------------------------------------------------------------------------
# Style 1: Teal Nameplate (856..908, 2237..2240, 949, 2274)
# ---------------------------------------------------------------------------
def render_teal_nameplate(orig_im: Image.Image, text: str) -> Image.Image:
    w, h = orig_im.size
    arr = np.asarray(orig_im)
    fill_rgb = sample_fill_color(arr, default=(92, 178, 165))
    # Brighten slightly so thin English stems read super crisply on PS2 CRTs/emulators
    fill = (min(255, fill_rgb[0] + 22), min(255, fill_rgb[1] + 22), min(255, fill_rgb[2] + 20), 255)
    bb = vis_bbox(arr)
    # Match vertical center & left/center placement within safe margins
    cy = ((bb[1] + bb[3]) // 2) if bb else (h // 2 - 2)
    max_w = w - 6
    max_h = max(14, h - 8)
    font, tbb = fit_font(text, FONT_ARIAL_B, max_w, max_h, start_size=15, min_size=8, stroke_w=2)
    tw = tbb[2] - tbb[0]
    th = tbb[3] - tbb[1]
    x = max(2, (w - tw) // 2 - tbb[0])
    # If original name was left-aligned (like 949/2274), keep left margin clean
    if bb and bb[0] <= 12 and bb[2] < w - 16:
        x = max(2, bb[0] - tbb[0])
    y = max(1, min(h - th - 2, cy - th // 2 - tbb[1]))

    out = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    d = ImageDraw.Draw(out)
    d.text((x, y), text, font=font, fill=fill, stroke_width=2, stroke_fill=(0, 0, 0, 255))
    return out


# ---------------------------------------------------------------------------
# Style 2: School+Grade & Full Name Glow Banner (975..1027, 2241..2244)
# ---------------------------------------------------------------------------
def render_school_glow(orig_im: Image.Image, top_text: str, bottom_text: str) -> Image.Image:
    w, h = orig_im.size
    arr = np.asarray(orig_im)
    glow_rgb = sample_glow_color(arr, default=(140, 175, 220))
    # Clamp glow brightness so white text pops nicely
    glow_rgb = (max(100, glow_rgb[0]), max(120, glow_rgb[1]), max(150, glow_rgb[2]))
    bb = vis_bbox(arr)
    center_x = ((bb[0] + bb[2]) // 2) if bb else (w // 2)
    center_x = max(72, min(w - 72, center_x))

    # Top line: School & Grade
    f_top, tbb_top = fit_font(top_text, FONT_BOLD, w - 16, 18, start_size=14, min_size=9)
    tw_t = tbb_top[2] - tbb_top[0]
    tx = max(4, min(w - tw_t - 4, center_x - tw_t // 2)) - tbb_top[0]
    ty = 2 - tbb_top[1]
    top_layer = draw_glow_text((w, h), top_text, f_top, (tx, ty), fill=(242, 246, 255, 255), glow_rgb=glow_rgb, radius=1.8, glow_strength=2)

    # Bottom line: Full Name
    f_bot, tbb_bot = fit_font(bottom_text, FONT_BOLD, w - 14, 34, start_size=26, min_size=11)
    tw_b = tbb_bot[2] - tbb_bot[0]
    bx = max(4, min(w - tw_b - 4, center_x - tw_b // 2)) - tbb_bot[0]
    by = 21 - tbb_bot[1]
    bot_layer = draw_glow_text((w, h), bottom_text, f_bot, (bx, by), fill=(255, 255, 255, 255), glow_rgb=glow_rgb, radius=2.8, glow_strength=3)

    return Image.alpha_composite(top_layer, bot_layer)


# ---------------------------------------------------------------------------
# Style 3: Eye-Cutin Blue Bar (1234..1286, 2249..2252)
# ---------------------------------------------------------------------------
def render_eyebar(orig_im: Image.Image, text: str) -> Image.Image:
    w, h = orig_im.size
    arr = np.asarray(orig_im).copy()
    # Find where skin/eyes begin on the right side (x > 160)
    r, g, b, al = arr[:, :, 0].astype(int), arr[:, :, 1].astype(int), arr[:, :, 2].astype(int), arr[:, :, 3]
    skin = (al[:, 160:260] > 120) & (r[:, 160:260] > b[:, 160:260] + 22) & (r[:, 160:260] > 95)
    # Also catch black hair/outline right before eyes? Safer: check x>=195..205 fallback
    sx = np.where(skin.any(axis=0))[0]
    skin_start = int(160 + sx.min()) if len(sx) else 200
    erase_end = min(skin_start - 3, 200)

    # Erase teal/black Japanese name in x=[2..erase_end], y=[3..h-5] by replacing with clean row blue pixels
    # Detect blue bar pixels vs text pixels: blue bar has b > r + 40 and b > g + 15
    region = arr[3:h - 5, 2:erase_end]
    rr, gg, bb_c = region[:, :, 0].astype(int), region[:, :, 1].astype(int), region[:, :, 2].astype(int)
    is_blue = (region[:, :, 3] > 200) & (bb_c > rr + 35) & (bb_c > gg + 12)
    # Sample text fill color from non-blue bright pixels inside the text box
    txt_mask = (~is_blue) & (region[:, :, 3] > 180)
    fill_rgb = (105, 195, 182)
    if txt_mask.sum() > 20:
        t_rgb = region[txt_mask][:, :3]
        t_lum = 0.299 * t_rgb[:, 0] + 0.587 * t_rgb[:, 1] + 0.114 * t_rgb[:, 2]
        br = t_rgb[t_lum > 70]
        if len(br) > 5:
            med = np.median(br, axis=0)
            fill_rgb = (min(255, int(med[0]) + 18), min(255, int(med[1]) + 18), min(255, int(med[2]) + 18))

    # For each row, interpolate across non-blue runs using nearest clean blue pixels
    # Also expand text mask by 2px so black outline is completely removed!
    bad = ~is_blue
    # Simple 2px horizontal dilation of bad mask (where original bar was alpha>180)
    bar_alpha = region[:, :, 3] > 180
    bad_dil = bad.copy()
    for shift in (-2, -1, 1, 2):
        bad_dil |= np.roll(bad, shift, axis=1)
    bad_dil &= bar_alpha
    # Also vertical 1px dilation
    bad_v = bad_dil.copy()
    bad_v[:-1] |= bad_dil[1:]
    bad_v[1:] |= bad_dil[:-1]
    bad_dil = bad_v & bar_alpha

    # Find exact X span of text to avoid touching diagonal seam outside text
    for y_idx in range(region.shape[0]):
        row_bad = np.where(bad_dil[y_idx])[0]
        if len(row_bad) == 0:
            continue
        row_good = np.where((~bad_dil[y_idx]) & bar_alpha[y_idx])[0]
        if len(row_good) == 0:
            continue
        for c_i in range(3):
            vals = region[y_idx, row_good, c_i].astype(np.float32)
            region[y_idx, row_bad, c_i] = np.clip(np.interp(row_bad, row_good, vals), 0, 255).astype(np.uint8)
    arr[3:h - 5, 2:erase_end] = region

    out = Image.fromarray(arr, mode="RGBA")
    # Render crisp English name inside x=[12..erase_end-2], centered cleanly
    avail_w = max(80, erase_end - 16)
    font, tbb = fit_font(text, FONT_ARIAL_B, avail_w, 20, start_size=17, min_size=9, stroke_w=2)
    tw = tbb[2] - tbb[0]
    th = tbb[3] - tbb[1]
    # Right-align near the eyes (looks super authentic like original!)
    x = max(10, erase_end - tw - 6) - tbb[0]
    y = max(2, (h - th) // 2 - 1) - tbb[1]

    txt_layer = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    td = ImageDraw.Draw(txt_layer)
    td.text((x, y), text, font=font, fill=(fill_rgb[0], fill_rgb[1], fill_rgb[2], 255), stroke_width=2, stroke_fill=(0, 0, 0, 255))
    return Image.alpha_composite(out, txt_layer)


# ---------------------------------------------------------------------------
# Style 4: Golden Glowing Surname (1557..1609, 2245..2248)
# ---------------------------------------------------------------------------
def render_gold_surname(orig_im: Image.Image, text: str) -> Image.Image:
    w, h = orig_im.size
    arr = np.asarray(orig_im)
    bb = vis_bbox(arr)
    target_h = (bb[3] - bb[1]) if bb else 34
    target_cy = ((bb[1] + bb[3]) // 2) if bb else 18
    txt = text.upper()

    # Render wide bold Impact first so narrow canvases (45x64 like TACHIBANA) stay tall & readable!
    draw_w = max(w, len(txt) * 14 + 12)
    draw_h = max(h, target_h + 12)
    font, tbb = fit_font(txt, FONT_IMPACT, draw_w - 8, min(target_h + 2, 34), start_size=34, min_size=14, stroke_w=1)
    tw = tbb[2] - tbb[0]
    th = tbb[3] - tbb[1]
    sx = max(0, (draw_w - tw) // 2) - tbb[0]
    sy = max(2, (draw_h - th) // 2) - tbb[1]

    mask = Image.new("L", (draw_w, draw_h), 0)
    ImageDraw.Draw(mask).text((sx, sy), txt, font=font, fill=255)

    grad = np.zeros((draw_h, draw_w, 4), dtype=np.uint8)
    y0 = max(0, sy + tbb[1])
    y1 = min(draw_h - 1, y0 + max(1, th))
    for yy in range(draw_h):
        t = max(0.0, min(1.0, (yy - y0) / max(1, y1 - y0)))
        grad[yy, :, :] = (int(255 - 15 * t), int(238 - 108 * t), int(115 - 105 * t), 255)
    fg = Image.new("RGBA", (draw_w, draw_h), (0, 0, 0, 0))
    fg.paste(Image.fromarray(grad, mode="RGBA"), (0, 0), mask)

    glow = Image.new("RGBA", (draw_w, draw_h), (0, 0, 0, 0))
    ImageDraw.Draw(glow).text((sx, sy), txt, font=font, fill=(255, 130, 0, 255), stroke_width=2, stroke_fill=(255, 110, 0, 255))
    glow = glow.filter(ImageFilter.GaussianBlur(radius=2.0))

    outline = Image.new("RGBA", (draw_w, draw_h), (0, 0, 0, 0))
    ImageDraw.Draw(outline).text((sx, sy), txt, font=font, fill=(70, 25, 0, 255), stroke_width=1, stroke_fill=(70, 25, 0, 255))

    wide = Image.alpha_composite(Image.alpha_composite(glow, outline), fg)
    wbb = vis_bbox(np.asarray(wide), alpha_thresh=16)
    if wbb:
        wide = wide.crop((max(0, wbb[0] - 1), max(0, wbb[1] - 1), min(draw_w, wbb[2] + 2), min(draw_h, wbb[3] + 2)))
    # Fit into target (w-2, min(h-4, target_h+4)), allowing condensed horizontal scale only if needed
    max_tw = max(12, w - 2)
    max_th = max(16, min(h - 4, target_h + 4))
    new_w = min(max_tw, wide.width)
    new_h = min(max_th, wide.height)
    if wide.width > max_tw or wide.height > max_th:
        wide = wide.resize((new_w, new_h), Image.LANCZOS)

    out = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    px = max(0, (w - wide.width) // 2)
    py = max(0, min(h - wide.height, target_cy - wide.height // 2))
    out.paste(wide, (px, py), wide)
    return out


# ---------------------------------------------------------------------------
# Style 5: Move / Ability Cyan-Glow Banner (1615..1694, 1825..2059, 2725..2740, 2706)
# ---------------------------------------------------------------------------
def render_move_glow(orig_im: Image.Image, text: str) -> Image.Image:
    w, h = orig_im.size
    arr = np.asarray(orig_im)
    glow_rgb = sample_glow_color(arr, default=(90, 195, 255))
    # Keep cyan-blue vibrancy
    glow_rgb = (max(60, min(160, glow_rgb[0])), max(150, min(230, glow_rgb[1])), max(220, glow_rgb[2]))
    bb = vis_bbox(arr)
    cy = ((bb[1] + bb[3]) // 2) if bb else (h // 2 - 2)
    font, tbb = fit_font(text, FONT_BOLD, w - 18, h - 10, start_size=19, min_size=9)
    tw = tbb[2] - tbb[0]
    th = tbb[3] - tbb[1]
    x = (w - tw) // 2 - tbb[0]
    y = max(3, min(h - th - 3, cy - th // 2)) - tbb[1]
    return draw_glow_text((w, h), text, font, (x, y), fill=(248, 252, 255, 255), glow_rgb=glow_rgb, radius=2.6, glow_strength=3)


# ---------------------------------------------------------------------------
# Style 6: Character Profile Card (2292..2348, 256x256, exact 11 Y-rows)
# ---------------------------------------------------------------------------
DEFAULT_PROFILE_ROWS = [
    (3, 20), (26, 45), (48, 66), (73, 89), (96, 113),
    (119, 136), (143, 160), (165, 183), (189, 206), (213, 229), (236, 253),
]


def detect_profile_rows(arr: np.ndarray) -> List[Tuple[int, int]]:
    row_has = (arr[:, :, 3] > 35).any(axis=1)
    runs = []
    in_r = False
    rs = 0
    for y, v in enumerate(row_has):
        if v and not in_r:
            in_r = True
            rs = y
        elif not v and in_r:
            in_r = False
            if (y - 1) - rs >= 5:
                runs.append((rs, y - 1))
    if in_r and (len(row_has) - 1) - rs >= 5:
        runs.append((rs, len(row_has) - 1))
    if len(runs) == 11:
        return runs
    return DEFAULT_PROFILE_ROWS


def render_profile_card(orig_im: Image.Image, lines: List[str]) -> Image.Image:
    w, h = orig_im.size
    arr = np.asarray(orig_im)
    rows = detect_profile_rows(arr)
    out = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    d = ImageDraw.Draw(out)

    for i, text in enumerate(lines[:len(rows)]):
        y0, y1 = rows[i]
        row_h = max(12, y1 - y0)
        font, tbb = fit_font(text, FONT_BOLD, w - 6, min(16, row_h), start_size=13, min_size=8)
        th = tbb[3] - tbb[1]
        x = 2 - tbb[0]
        y = y0 + (row_h - th) // 2 - tbb[1]
        # Subtle dark drop shadow + crisp white text matching original profile aesthetic
        d.text((x + 1, y + 1), text, font=font, fill=(0, 0, 0, 210))
        d.text((x, y), text, font=font, fill=(248, 250, 255, 255))
    return out


# ---------------------------------------------------------------------------
# Style 7: Transparent UI Text / Credits / Banners
# ---------------------------------------------------------------------------
def _is_solid_black_bg(arr: np.ndarray) -> bool:
    """Detect textures that intentionally use opaque black RGB(0,0,0) A=255 background (additive blend)."""
    corners = np.array([arr[0, 0], arr[0, -1], arr[-1, 0], arr[-1, -1]], dtype=int)
    return bool(np.all(corners[:, 3] > 235) and np.all(corners[:, :3] < 15))


def render_transparent_ui(orig_im: Image.Image, entry: dict) -> Image.Image:
    w, h = orig_im.size
    arr = np.asarray(orig_im)
    solid_black = _is_solid_black_bg(arr)
    bg_rgba = (0, 0, 0, 255) if solid_black else (0, 0, 0, 0)

    # For solid-black additive textures, compute bbox on bright non-black pixels!
    if solid_black:
        lum_all = 0.299 * arr[:, :, 0] + 0.587 * arr[:, :, 1] + 0.114 * arr[:, :, 2]
        ys, xs = np.where(lum_all > 25)
        bb = (int(xs.min()), int(ys.min()), int(xs.max()), int(ys.max())) if len(xs) else None
        fg_mask = lum_all > 90
        fill_rgb = tuple(int(v) for v in np.median(arr[fg_mask][:, :3], axis=0)) if fg_mask.sum() > 10 else (245, 248, 255)
        outlined = False
        glowing = False
    else:
        bb = vis_bbox(arr)
        fill_rgb = sample_fill_color(arr, default=(245, 248, 255))
        outlined = has_dark_outline(arr)
        glowing = has_soft_glow(arr) and not outlined

    # Special case: TXDT 2278 Option menu values (shared baseline, exact bright/dim alignment, balanced gaps)
    if entry["fid"] == 2278:
        sub = entry["sub"]
        base_sub = sub % 10
        is_sel = sub < 10
        text = entry["en"]
        f_sz = 15 if base_sub == 9 else 17
        font = get_font(FONT_BOLD, f_sz)
        tmp_d = ImageDraw.Draw(Image.new("RGBA", (1, 1)))
        ref_bb = tmp_d.textbbox((0, 0), "H", font=font)
        tbb = tmp_d.textbbox((0, 0), text, font=font)
        if base_sub == 1:
            x_left = 0      # Normal (sprite origin x=429)
        elif base_sub == 2:
            x_left = 46     # Hard (sprite origin x=507 -> screen x=553)
        else:
            x_left = 5      # Easy/On/Stereo/Fixed (col 1) & Off/Mono/Always Behind (col 2)
        x = x_left - tbb[0]
        y = 12 - (ref_bb[3] - ref_bb[1]) // 2 - ref_bb[1]
        if is_sel:
            return draw_glow_text(
                (w, h), text, font, (x, y),
                fill=(255, 255, 255, 255),
                glow_rgb=(175, 215, 255),
                radius=1.0,
                glow_strength=1,
                stroke_w=0,
            )
        out = Image.new("RGBA", (w, h), (0, 0, 0, 0))
        d = ImageDraw.Draw(out)
        d.text((x + 1, y + 1), text, font=font, fill=(10, 15, 28, 220))
        d.text((x, y), text, font=font, fill=(138, 144, 156, 255))
        return out

    # Special case: TXDT 2679 vertical tournament bracket badges (Block A..E)
    if entry["fid"] == 2679 and not solid_black:
        m = re.search(r"\b([A-E])\b", entry["en"])
        letter = m.group(1) if m else "A"
        out = Image.new("RGBA", (w, h), (0, 0, 0, 0))
        d = ImageDraw.Draw(out)
        # Render crisp bold orange-gold letter (no thick closing stroke!) + vertical B-L-K below
        f_big = get_font(FONT_BOLD, 18)
        bb_l = d.textbbox((0, 0), letter, font=f_big)
        lx = 9 - (bb_l[2] - bb_l[0]) // 2 - bb_l[0]
        ly = 2 - bb_l[1]
        d.text((lx + 1, ly + 1), letter, font=f_big, fill=(35, 12, 0, 235))
        d.text((lx, ly), letter, font=f_big, fill=(255, 205, 45, 255))
        f_sm = get_font(FONT_BOLD, 10)
        for idx, ch in enumerate("BLK"):
            cb = d.textbbox((0, 0), ch, font=f_sm)
            cx_ch = 9 - (cb[2] - cb[0]) // 2 - cb[0]
            cy_ch = 23 + idx * 11 - cb[1]
            d.text((cx_ch + 1, cy_ch + 1), ch, font=f_sm, fill=(35, 12, 0, 235))
            d.text((cx_ch, cy_ch), ch, font=f_sm, fill=(255, 180, 40, 255))
        return out

    # Special case: TXDT 2388 fiery orange/gold Bonus menu banners ("Exhibition Match", etc.)
    if entry["fid"] == 2388:
        words = entry["en"].split(" ")
        if "\n" not in entry["en"] and len(words) == 2 and w <= 256 and h >= 96:
            text_use = words[0] + "\n" + words[1]
        else:
            text_use = entry["en"]
        lines = text_use.split("\n")
        font, bboxes, total_h = fit_multiline_font(lines, FONT_IMPACT, w - 8, h - 10, start_size=48, min_size=14, line_gap=2, stroke_w=2)
        out = Image.new("RGBA", (w, h), (0, 0, 0, 0))
        d = ImageDraw.Draw(out)
        # Active orange items are sub 0..2; inactive gray items are sub 4..6
        is_inactive = entry["sub"] >= 4
        fg_c = (195, 195, 195, 255) if is_inactive else (255, 175, 25, 255)
        st_c = (45, 45, 45, 255) if is_inactive else (140, 25, 0, 255)
        cy = ((bb[1] + bb[3]) // 2) if bb else (h // 2)
        cur_y = max(2, min(h - total_h - 2, cy - total_h // 2))
        for ln, lbb in zip(lines, bboxes):
            lw = lbb[2] - lbb[0]
            lh = lbb[3] - lbb[1]
            lx = (w - lw) // 2 - lbb[0]
            ly = cur_y - lbb[1]
            d.text((lx, ly), ln, font=font, fill=fg_c, stroke_width=2, stroke_fill=st_c)
            cur_y += lh + 2
        return out

    text = entry["en"]
    kind = entry.get("kind", "transparent_text")

    # Preserve PS2 button icon on ALL fid=2061 (h=32; L1/R1 subs 13,21 end at x=63, others at x=22)
    if entry["fid"] == 2061 and h == 32:
        icon_w = 64 if entry["sub"] in (13, 21) else 22
        out = Image.new("RGBA", (w, h), (0, 0, 0, 0))
        icon_crop = orig_im.crop((0, 0, min(icon_w, w), h))
        out.paste(icon_crop, (0, 0), icon_crop)
        d = ImageDraw.Draw(out)
        avail_w = max(12, w - icon_w - 3)
        font, tbb = fit_font(text, FONT_BOLD, avail_w, h - 6, start_size=14, min_size=8, stroke_w=1)
        th = tbb[3] - tbb[1]
        d.text((icon_w + 1 - tbb[0], (h - th) // 2 - 1 - tbb[1]), text, font=font, fill=(255, 240, 245, 255), stroke_width=1, stroke_fill=(0, 0, 0, 255))
        return out

    # Special multi-line handling (credits 2383 or any '\n' entry)
    if "\n" in text or kind == "credits":
        lines = text.split("\n")
        if bb:
            bw = max(40, bb[2] - bb[0] + 10)
            bh = max(16, bb[3] - bb[1] + 6)
            cx = (bb[0] + bb[2]) // 2
            cy = (bb[1] + bb[3]) // 2
            max_w = min(w - 12, max(bw, int(w * 0.88)))
            max_h = min(h - 8, max(bh, int(h * 0.88)))
        else:
            max_w, max_h, cx, cy = w - 12, h - 8, w // 2, h // 2

        sw = 2 if outlined else 0
        start_sz = 22 if h >= 64 else 16
        font, bboxes, total_h = fit_multiline_font(lines, FONT_BOLD, max_w, max_h, start_size=start_sz, min_size=8, line_gap=2, stroke_w=sw)
        out = Image.new("RGBA", (w, h), bg_rgba)
        d = ImageDraw.Draw(out)
        cur_y = max(2, min(h - total_h - 2, cy - total_h // 2))
        for ln, lbb in zip(lines, bboxes):
            lw = lbb[2] - lbb[0]
            lh = lbb[3] - lbb[1]
            lx = max(4, min(w - lw - 4, cx - lw // 2)) - lbb[0]
            ly = cur_y - lbb[1]
            if outlined:
                d.text((lx, ly), ln, font=font, fill=(*fill_rgb, 255), stroke_width=2, stroke_fill=(0, 0, 0, 255))
            else:
                d.text((lx + 1, ly + 1), ln, font=font, fill=(0, 0, 0, 175))
                d.text((lx, ly), ln, font=font, fill=(*fill_rgb, 255))
            cur_y += lh + 2
        return out

    # Single-line transparent text / banner
    if bb:
        left_gap = bb[0]
        right_gap = (w - 1) - bb[2]
        cy = (bb[1] + bb[3]) // 2
        orig_h = bb[3] - bb[1] + 1
    else:
        left_gap = right_gap = 10
        cy = h // 2
        orig_h = h - 8

    sw = 2 if (outlined and orig_h >= 22) else (1 if outlined else 0)
    max_h = max(10, min(h - 4, orig_h + 4))
    max_w = max(24, w - 8)
    start_sz = max(10, min(32, int(orig_h * 0.92) + 2))
    font, tbb = fit_font(text, FONT_BOLD, max_w, max_h, start_size=start_sz, min_size=7, stroke_w=sw)
    tw = tbb[2] - tbb[0]
    th = tbb[3] - tbb[1]

    if left_gap < 16 and right_gap > w * 0.35:
        x = max(2, left_gap) - tbb[0]
    elif right_gap < 16 and left_gap > w * 0.35:
        x = max(2, w - right_gap - tw) - tbb[0]
    else:
        cx = ((bb[0] + bb[2]) // 2) if bb else (w // 2)
        x = max(3, min(w - tw - 3, cx - tw // 2)) - tbb[0]
    y = max(1, min(h - th - 2, cy - th // 2)) - tbb[1]

    # Only apply soft Gaussian glow on larger text (orig_h >= 22) so small menu help lines stay razor-sharp!
    if glowing and orig_h >= 22:
        g_rgb = sample_glow_color(arr, default=(120, 195, 255))
        return draw_glow_text((w, h), text, font, (x, y), fill=(*fill_rgb, 255), glow_rgb=g_rgb, radius=1.3, glow_strength=1)

    out = Image.new("RGBA", (w, h), bg_rgba)
    d = ImageDraw.Draw(out)
    if outlined:
        d.text((x, y), text, font=font, fill=(*fill_rgb, 255), stroke_width=sw, stroke_fill=(0, 0, 0, 255))
    else:
        d.text((x + 1, y + 1), text, font=font, fill=(0, 0, 0, 200))
        d.text((x, y), text, font=font, fill=(*fill_rgb, 255))
    return out


# ---------------------------------------------------------------------------
# Style 8: Buttons, Tabs, Badges, Bar Overlays (preserve frames/icons/gradients!)
# ---------------------------------------------------------------------------
def draw_ps2_icon(draw: ImageDraw.ImageDraw, kind: str, cx: int, cy: int, r: int = 7):
    draw.ellipse([cx - r, cy - r, cx + r, cy + r], fill=(75, 78, 86, 255), outline=(0, 0, 0, 255), width=2)
    ir = r - 3
    if kind == "O":
        draw.ellipse([cx - ir, cy - ir, cx + ir, cy + ir], outline=(255, 65, 65, 255), width=2)
    elif kind == "X":
        draw.line([cx - ir, cy - ir, cx + ir, cy + ir], fill=(110, 210, 255, 255), width=2)
        draw.line([cx - ir, cy + ir, cx + ir, cy - ir], fill=(110, 210, 255, 255), width=2)
    elif kind == "SQ":
        draw.rectangle([cx - ir, cy - ir, cx + ir, cy + ir], outline=(255, 130, 200, 255), width=2)
    elif kind == "TRI":
        pts = [(cx, cy - ir), (cx - ir, cy + ir), (cx + ir, cy + ir)]
        draw.polygon(pts, outline=(90, 230, 140, 255))


def render_bar_overlay(orig_im: Image.Image, entry: dict) -> Image.Image:
    """Erase right-side JP hints on full-width bottom status bar and redraw clean PS2 button hints."""
    arr = np.asarray(orig_im).copy()
    w, h = orig_im.size
    if w < 300:
        return render_transparent_ui(orig_im, entry)
    # Detect vertical span of bar (typically bottom ~46 px on 640x448)
    row_op = (arr[:, :, 3] > 180).mean(axis=1)
    bar_ys = np.where(row_op > 0.5)[0]
    if len(bar_ys) == 0:
        return render_transparent_ui(orig_im, entry)
    y0, y1 = int(bar_ys.min()), int(bar_ys.max())
    # Clean left half of bar (e.g. x=40..280) gives the exact scanline gradient pattern!
    clean_x = min(120, w // 4)
    search_x0 = min(200, w // 3)
    ref_col = arr[y0:y1 + 1, clean_x, :3].astype(np.float32)  # (bh, 3)
    bar_roi = arr[y0:y1 + 1, :, :3].astype(np.float32)
    diff = np.abs(bar_roi - ref_col[:, None, :]).max(axis=2)
    hint_cols = np.where((diff[:, search_x0:] > 28).any(axis=0))[0]
    if len(hint_cols) == 0:
        return orig_im
    hx0 = max(search_x0, search_x0 + int(hint_cols.min()) - 4)
    hx1 = min(w - 4, search_x0 + int(hint_cols.max()) + 4)
    # Copy clean scanline vertical strip over hint region
    for x in range(hx0, hx1 + 1):
        arr[y0:y1 + 1, x, :3] = arr[y0:y1 + 1, clean_x, :3]

    out = Image.fromarray(arr, mode="RGBA")
    d = ImageDraw.Draw(out)
    text = entry["en"]
    # Explicit PS2 button hint tuples for known bottom bars
    BAR_HINTS_OVERRIDE = {
        (1134, 0): [("X", "Back"), ("O", "Confirm")],
        (1134, 2): [("START", "Done")],
        (1134, 3): [("O", "Confirm")],
    }
    tokens = BAR_HINTS_OVERRIDE.get((entry["fid"], entry["sub"]), [])
    if not tokens:
        # Parse hints like "X: Back  O: Confirm", "START: Finish", "O: Confirm", "Square: Help"
        for m in re.finditer(r"(START|SELECT|L1|R1|L2|R2|Square|Triangle|Cross|Circle|X|O)[:\s]+([^/|,]+?)(?=\s{2,}|\s+(?:START|SELECT|L1|R1|Square|Triangle|X|O)\b|$)", text):
            btn, lbl = m.group(1), m.group(2).strip()
            tokens.append((btn, lbl))
    if not tokens:
        # Simple right-aligned text draw
        font, tbb = fit_font(text, FONT_BOLD, w - 24, (y1 - y0) - 8, start_size=14, min_size=9, stroke_w=1)
        tw = tbb[2] - tbb[0]
        th = tbb[3] - tbb[1]
        cy = (y0 + y1) // 2 + 2
        d.text((w - tw - 16 - tbb[0], cy - th // 2 - tbb[1]), text, font=font, fill=(255, 255, 255, 255), stroke_width=1, stroke_fill=(0, 0, 0, 255))
        return out

    font = get_font(FONT_BOLD, 12)
    cy = (y0 + y1) // 2 + 2
    # Measure total width to right-align cleanly at x=w-16
    items_layout = []
    total_w = 0
    for btn, lbl in tokens:
        iw = 18 if btn in ("O", "X", "Square", "Triangle", "Cross", "Circle") else (len(btn) * 7 + 8)
        tbb = d.textbbox((0, 0), lbl, font=font, stroke_width=1)
        tw = tbb[2] - tbb[0]
        items_layout.append((btn, lbl, iw, tw, tbb))
        total_w += iw + 4 + tw + 12
    total_w -= 12
    cx_pos = max(200, w - 16 - total_w)
    for btn, lbl, iw, tw, tbb in items_layout:
        if btn in ("O", "Circle"):
            draw_ps2_icon(d, "O", cx_pos + 8, cy, r=7)
        elif btn in ("X", "Cross"):
            draw_ps2_icon(d, "X", cx_pos + 8, cy, r=7)
        elif btn == "Square":
            draw_ps2_icon(d, "SQ", cx_pos + 8, cy, r=7)
        elif btn == "Triangle":
            draw_ps2_icon(d, "TRI", cx_pos + 8, cy, r=7)
        else:
            d.rounded_rectangle([cx_pos, cy - 7, cx_pos + iw, cy + 7], radius=3, fill=(80, 84, 92, 255), outline=(0, 0, 0, 255))
            sb = d.textbbox((0, 0), btn, font=get_font(FONT_BOLD, 9))
            d.text((cx_pos + (iw - (sb[2] - sb[0])) // 2 - sb[0], cy - (sb[3] - sb[1]) // 2 - sb[1]), btn, font=get_font(FONT_BOLD, 9), fill=(255, 255, 255, 255))
        th = tbb[3] - tbb[1]
        d.text((cx_pos + iw + 4 - tbb[0], cy - th // 2 - tbb[1]), lbl, font=font, fill=(255, 255, 255, 255), stroke_width=1, stroke_fill=(0, 0, 0, 255))
        cx_pos += iw + 4 + tw + 12
    return out


def render_button_ui(orig_im: Image.Image, entry: dict) -> Image.Image:
    """Preserve button frame, gloss, bevel, and left orb while replacing JP glyphs with crisp EN."""
    arr = np.asarray(orig_im).copy()
    w, h = orig_im.size

    # Slanted red/blue bowling condition bars (2145[31..36]): must run BEFORE bar_overlay!
    if entry["fid"] == 2145 and entry["sub"] in (31, 32, 33, 34, 35, 36):
        is_red = entry["sub"] in (31, 32, 33)
        # Keep clean slanted ribbon ends, erase protruding JP strokes outside y=9..23 and inside ends
        clean_col = arr[9:24, 50, :].copy()
        arr[:9, :, :] = 0
        arr[24:, :, :] = 0
        arr[9:24, 54:456, :] = clean_col[:, None, :]
        # Also erase text tips bleeding into x=42..53 and x=456..470 while keeping ribbon silhouette
        for xr in (slice(42, 54), slice(456, 470)):
            end_roi = arr[9:24, xr, :]
            diff = np.abs(end_roi[:, :, :3].astype(int) - clean_col[:, None, :3].astype(int)).max(axis=2)
            bad = (end_roi[:, :, 3] > 80) & (diff > 40)
            end_roi[bad] = np.broadcast_to(clean_col[:, None, :], end_roi.shape)[bad]
        out = Image.fromarray(arr, mode="RGBA")
        d = ImageDraw.Draw(out)
        text = entry["en"]
        stroke_col = (55, 0, 0, 255) if is_red else (0, 12, 65, 255)
        if entry["sub"] in (33, 36):
            # Leave left space clear for dynamic digit 1..9
            avail_w = 320
            font, tbb = fit_font(text, FONT_BOLD, avail_w, 22, start_size=19, min_size=11, stroke_w=2)
            th = tbb[3] - tbb[1]
            tx = 128 - tbb[0]
            ty = 16 - th // 2 - tbb[1]
        else:
            avail_w = 380
            font, tbb = fit_font(text, FONT_BOLD, avail_w, 22, start_size=19, min_size=11, stroke_w=2)
            tw = tbb[2] - tbb[0]
            th = tbb[3] - tbb[1]
            tx = 62 + (avail_w - tw) // 2 - tbb[0]
            ty = 16 - th // 2 - tbb[1]
        d.text((tx, ty), text, font=font, fill=(255, 255, 255, 255), stroke_width=2, stroke_fill=stroke_col)
        return out

    # Check special fid overrides before generic bar/button logic
    if entry["fid"] in (2061, 2679):
        return render_transparent_ui(orig_im, entry)

    kind = entry.get("kind", "button")
    if kind == "bar_overlay":
        return render_bar_overlay(orig_im, entry)

    bb = vis_bbox(arr, alpha_thresh=100)
    if bb is None:
        return render_transparent_ui(orig_im, entry)

    bx0, by0, bx1, by1 = bb
    bw = bx1 - bx0 + 1
    bh = by1 - by0 + 1

    # Detect special glowing left orb (e.g. fid=855: bright cyan orb on x=0..34)
    has_left_orb = False
    inner_x0 = bx0 + 6
    inner_x1 = bx1 - 6
    # Use tighter vertical inset on short flat tabs (<= 32px) so top/bottom JP pixels never poke out!
    inner_y0 = by0 + (2 if bh <= 28 else 4)
    inner_y1 = by1 - (2 if bh <= 28 else 5)
    if entry["fid"] == 855 and w == 256 and h == 32:
        has_left_orb = True
        inner_x0 = 36
        inner_x1 = 160
        inner_y0 = 4
        inner_y1 = 22
    elif entry["fid"] in (793, 790) or (bh <= 24 and bw >= 48):
        inner_x0 = bx0 + 4
        inner_x1 = bx1 - 4
        inner_y0 = by0 + 2
        inner_y1 = by1 - 2
    elif bw >= 40 and bh >= 16:
        left_slice = arr[by0:by1 + 1, bx0:min(bx1, bx0 + 28)]
        cyan_px = (left_slice[:, :, 3] > 200) & (left_slice[:, :, 1] > 200) & (left_slice[:, :, 2] > 230) & (left_slice[:, :, 0] < 120)
        if cyan_px.sum() > 140 and entry["fid"] == 855:
            has_left_orb = True
            inner_x0 = 36
            inner_x1 = max(inner_x0 + 60, bx1 - 16)

    inner_x0 = max(0, min(w - 2, inner_x0))
    inner_x1 = max(inner_x0 + 4, min(w - 1, inner_x1))
    inner_y0 = max(0, min(h - 2, inner_y0))
    inner_y1 = max(inner_y0 + 4, min(h - 1, inner_y1))

    # Reconstruct clean background gradient inside [inner_y0..inner_y1, inner_x0..inner_x1]
    # Pick non-white pixels per row (handles white text on blue/slate/gold/gray buttons!)
    inner = arr[inner_y0:inner_y1 + 1, inner_x0:inner_x1 + 1]
    if inner.shape[0] > 2 and inner.shape[1] > 4:
        # Compute per-row clean background color from left/right border strips OR non-bright pixels
        for ry in range(inner.shape[0]):
            row = inner[ry]
            op = row[:, 3] > 180
            if not np.any(op):
                continue
            rgb = row[op][:, :3].astype(np.float32)
            # Detect whether text is lighter or darker than background using edge pixels
            edge_l = row[:min(4, len(row))]
            edge_r = row[max(0, len(row) - 4):]
            edges = np.concatenate([edge_l, edge_r], axis=0)
            e_op = edges[edges[:, 3] > 180][:, :3].astype(np.float32)
            if len(e_op) > 0:
                bg_est = np.median(e_op, axis=0)
                bg_lum = 0.299 * bg_est[0] + 0.587 * bg_est[1] + 0.114 * bg_est[2]
                # Keep pixels close to background luminance/color so text & text shadows disappear
                dist = np.abs(row[:, :3].astype(np.float32) - bg_est).sum(axis=1)
                clean = op & (dist < 48)
                fill_bg = np.median(row[clean][:, :3], axis=0) if clean.sum() >= 3 else bg_est
            else:
                lum = 0.299 * rgb[:, 0] + 0.587 * rgb[:, 1] + 0.114 * rgb[:, 2]
                fill_bg = np.median(rgb[lum <= np.percentile(lum, 50)], axis=0)
            # Erase only text-region pixels (inside inner box where row alpha > 160)
            # Avoid overwriting slanted transparent corners!
            if entry["fid"] == 855:
                # For slanted right edge, only overwrite pixels matching non-transparent interior
                mask_row = row[:, 3] > 200
                # Stay left of dark outer right bevel (dist from border blue)
                row_r, row_g, row_b = row[:, 0].astype(int), row[:, 1].astype(int), row[:, 2].astype(int)
                is_bevel_edge = (row_b < 90) & (row_r < 30)
                if np.any(is_bevel_edge):
                    # Clip to left of rightmost bevel inside text zone
                    edge_xs = np.where(is_bevel_edge & (np.arange(len(row)) > inner.shape[1] // 2))[0]
                    if len(edge_xs):
                        mask_row[edge_xs[0]:] = False
                row[mask_row, :3] = np.clip(fill_bg, 0, 255).astype(np.uint8)
            else:
                mask_row = row[:, 3] > 180
                row[mask_row, :3] = np.clip(fill_bg, 0, 255).astype(np.uint8)
        arr[inner_y0:inner_y1 + 1, inner_x0:inner_x1 + 1] = inner

    out = Image.fromarray(arr, mode="RGBA")
    d = ImageDraw.Draw(out)
    text = entry["en"]
    # Sample average background luminance to pick crisp white vs dark text
    mid_y = (inner_y0 + inner_y1) // 2
    mid_x = (inner_x0 + inner_x1) // 2
    bg_px = arr[mid_y, mid_x, :3].astype(float)
    bg_lum = 0.299 * bg_px[0] + 0.587 * bg_px[1] + 0.114 * bg_px[2]
    fg_col = (255, 255, 255, 255) if bg_lum < 195 else (20, 28, 42, 255)
    sh_col = (10, 20, 45, 210) if bg_lum < 195 else (255, 255, 255, 190)

    avail_w = max(20, inner_x1 - inner_x0 - 4)
    avail_h = max(10, inner_y1 - inner_y0 - 2)
    font, tbb = fit_font(text, FONT_BOLD, avail_w, avail_h, start_size=min(20, avail_h + 1), min_size=7)
    tw = tbb[2] - tbb[0]
    th = tbb[3] - tbb[1]
    tx = inner_x0 + (inner_x1 - inner_x0 - tw) // 2 - tbb[0]
    ty = inner_y0 + (inner_y1 - inner_y0 - th) // 2 - tbb[1]

    d.text((tx + 1, ty + 1), text, font=font, fill=sh_col)
    d.text((tx, ty), text, font=font, fill=fg_col)
    return out


# ---------------------------------------------------------------------------
# Review sheet helper
# ---------------------------------------------------------------------------
def save_ba_sheet(pairs: List[Tuple[str, Image.Image, Image.Image]], path: str, cols: int = 2, max_cell_w: int = 260, max_cell_h: int = 80):
    if not pairs:
        return
    cw = max_cell_w * 2 + 12
    ch = max_cell_h + 20
    rows = (len(pairs) + cols - 1) // cols
    sh = Image.new("RGBA", (cols * cw, rows * ch), (24, 28, 36, 255))
    dr = ImageDraw.Draw(sh)
    for i, (lbl, orig, new) in enumerate(pairs):
        cx = (i % cols) * cw
        cy = (i // cols) * ch
        dr.rectangle([cx + 1, cy + 1, cx + cw - 2, cy + ch - 2], outline=(55, 62, 76, 255))
        dr.text((cx + 4, cy + 2), lbl, fill=(255, 235, 110, 255))
        o = orig.copy(); n = new.copy()
        o.thumbnail((max_cell_w, max_cell_h), Image.LANCZOS)
        n.thumbnail((max_cell_w, max_cell_h), Image.LANCZOS)
        sh.paste(o, (cx + 4, cy + 17), o)
        sh.paste(n, (cx + 8 + max_cell_w, cy + 17), n)
    sh.save(path)


def main():
    ap = argparse.ArgumentParser(description="Render translated TXDT/JPFL graphics into translation/gfx_patched/.")
    ap.add_argument("--orig-iso", default=common.ORIG_ISO, help="Path to original Japanese v2.01 ISO")
    args = ap.parse_args()
    orig_iso = os.path.abspath(args.orig_iso)
    common.check(os.path.isfile(orig_iso), f"Missing original ISO: {orig_iso}", FileNotFoundError)

    os.makedirs(PATCHED_DIR, exist_ok=True)
    os.makedirs(REVIEW_DIR, exist_ok=True)

    # Clear old patched bins so rebuilds are deterministic
    for fn in os.listdir(PATCHED_DIR):
        os.remove(os.path.join(PATCHED_DIR, fn))

    moves = json.load(open(os.path.join(GFX_DIR, "moves.json"), encoding="utf-8"))
    profiles = json.load(open(os.path.join(GFX_DIR, "profiles.json"), encoding="utf-8"))
    chars = json.load(open(os.path.join(GFX_DIR, "characters.json"), encoding="utf-8"))
    ui_txdt = json.load(open(os.path.join(GFX_DIR, "ui_txdt.json"), encoding="utf-8"))
    ui_jpfl = json.load(open(os.path.join(GFX_DIR, "ui_jpfl.json"), encoding="utf-8"))

    # Group replacements by (kind, fid) -> {sub_idx: PIL.Image}
    txdt_jobs: Dict[int, List[Tuple[int, str, object]]] = defaultdict(list)
    jpfl_jobs: Dict[int, List[Tuple[int, str, object]]] = defaultdict(list)

    # 1. Moves (326)
    for fid_s, v in moves.items():
        if v.get("skip"):
            continue
        txdt_jobs[int(fid_s)].append((0, "move", v["en"]))

    # 2. Profiles (57)
    for fid_s, v in profiles.items():
        txdt_jobs[int(fid_s)].append((0, "profile", v["lines"]))

    # 3. Characters (334)
    for fid_s, name in chars["names_856"].items():
        txdt_jobs[int(fid_s)].append((0, "teal", name))
    for sub_s, name in chars["names_949"].items():
        txdt_jobs[949].append((int(sub_s), "teal", name))
    for sub_s, name in chars["names_2274"].items():
        txdt_jobs[2274].append((int(sub_s), "teal", name))
    for fid_s, info in chars["school_975"].items():
        txdt_jobs[int(fid_s)].append((0, "school", info))
    for fid_s, surname in chars["gold_1557"].items():
        txdt_jobs[int(fid_s)].append((0, "gold", surname))
    for fid_s, name in chars["eyebar_1234"].items():
        txdt_jobs[int(fid_s)].append((0, "eyebar", name))

    # 4. UI TXDT (341) - skip TXDT 954[0] full character VS artwork
    for e in ui_txdt:
        if e["fid"] == 954 and e["sub"] == 0:
            continue
        txdt_jobs[e["fid"]].append((e["sub"], "ui", e))

    # 5. UI JPFL (140)
    for e in ui_jpfl:
        jpfl_jobs[e["fid"]].append((e["sub"], "ui", e))

    entries = common.get_iso_entries(orig_iso)
    pb_base = entries["/PROJECT.BIN;1"]["lba"] * common.SECTOR_SIZE

    rev_moves, rev_chars, rev_profiles, rev_ui_txdt, rev_ui_jpfl, rev_fixes = [], [], [], [], [], []
    txdt_patched_files = 0
    jpfl_patched_files = 0
    total_rendered = 0
    orig_total_bytes = 0
    new_total_bytes = 0

    with open(orig_iso, "rb") as f:
        f.seek(pb_base)
        pb = common.parse_project_bin(f.read(common.PB_DATA_START))
        order = dict(pb["order_pairs"])

        # Process TXDT files
        for fid in sorted(txdt_jobs.keys()):
            f.seek(pb_base + common.PB_DATA_START + order[fid] * common.SECTOR_SIZE)
            raw = f.read(pb["recs"][fid][6])
            parsed = gfx_codec.parse_txdt(raw)
            repl = {}
            for sub_idx, style, payload in txdt_jobs[fid]:
                s = parsed["subs"][sub_idx]
                orig_im, _ = gfx_codec.decode_ps2_tex(s["p_raw"], s["c_raw"], s["w"], s["h"])
                if style == "move":
                    new_im = render_move_glow(orig_im, payload)
                    if len(rev_moves) < 20:
                        rev_moves.append((f"fid={fid} {payload}", orig_im, new_im))
                elif style == "profile":
                    new_im = render_profile_card(orig_im, payload)
                    if len(rev_profiles) < 6:
                        rev_profiles.append((f"fid={fid}", orig_im, new_im))
                elif style == "teal":
                    new_im = render_teal_nameplate(orig_im, payload)
                    if fid in (856, 857, 896, 949) and len([x for x in rev_chars if x[0].startswith("teal")]) < 4:
                        rev_chars.append((f"teal {fid}[{sub_idx}] {payload}", orig_im, new_im))
                elif style == "school":
                    new_im = render_school_glow(orig_im, payload["top"], payload["bottom"])
                    if fid in (975, 976, 1015, 2241):
                        rev_chars.append((f"sch {fid} {payload['bottom']}", orig_im, new_im))
                elif style == "gold":
                    new_im = render_gold_surname(orig_im, payload)
                    if fid in (1557, 1558, 1560, 1580, 1601):
                        rev_chars.append((f"gold {fid} {payload}", orig_im, new_im))
                elif style == "eyebar":
                    new_im = render_eyebar(orig_im, payload)
                    if fid in (1234, 1235, 1239, 1262, 1263):
                        rev_chars.append((f"eye {fid} {payload}", orig_im.crop((0, 0, 260, 32)), new_im.crop((0, 0, 260, 32))))
                elif style == "ui":
                    kind = payload.get("kind", "transparent_text")
                    if kind in ("button", "tab", "badge", "bar_overlay"):
                        new_im = render_button_ui(orig_im, payload)
                    else:
                        new_im = render_transparent_ui(orig_im, payload)
                    if len(rev_ui_txdt) < 28 and (fid in (733, 793, 851, 854, 855, 951, 952, 1134, 1359, 1536, 1696, 2061, 2145, 2168, 2169, 2278, 2383, 2388, 2679, 2691, 2707, 2712, 2715)):
                        o_disp = orig_im.crop((0, 400, 640, 448)) if (fid == 1134 and sub_idx in (0, 2, 3)) else orig_im
                        n_disp = new_im.crop((0, 400, 640, 448)) if (fid == 1134 and sub_idx in (0, 2, 3)) else new_im
                        if sub_idx == 0 or (fid == 2145 and sub_idx == 33) or (fid == 1134 and sub_idx == 2):
                            rev_ui_txdt.append((f"T{fid}[{sub_idx}] {kind}", o_disp, n_disp))
                    if (fid == 2145 and sub_idx in (31, 33, 34, 36)) or (fid == 2388 and sub_idx in (0, 4)) or (fid == 2679 and sub_idx in (0, 1, 2)):
                        rev_fixes.append((f"T{fid}[{sub_idx}]", orig_im, new_im))
                else:
                    raise ValueError(style)
                repl[sub_idx] = new_im
                total_rendered += 1

            rebuilt = gfx_codec.rebuild_txdt(parsed, repl)
            orig_total_bytes += len(raw)
            new_total_bytes += len(rebuilt)
            with open(os.path.join(PATCHED_DIR, f"TXDT_{fid}.bin"), "wb") as out_f:
                out_f.write(rebuilt)
            txdt_patched_files += 1

        # Process JPFL files
        for fid in sorted(jpfl_jobs.keys()):
            f.seek(pb_base + common.PB_DATA_START + order[fid] * common.SECTOR_SIZE)
            raw = f.read(pb["recs"][fid][6])
            parsed = gfx_codec.parse_jpfl(raw)
            repl = {}
            for sub_idx, style, payload in jpfl_jobs[fid]:
                s = parsed["subs"][sub_idx]
                orig_im, _ = gfx_codec.decode_ps2_tex(s["p_raw"], s["c_raw"], s["w"], s["h"])
                kind = payload.get("kind", "transparent_text")
                # Preserve metallic frame on J448[3] (gray angled bar with left Square icon!)
                if payload["fid"] == 448 and payload["sub"] == 3 and orig_im.size == (256, 32):
                    arr_b = np.asarray(orig_im).copy()
                    # x=32 is clean metallic bar scanline; x<34 holds the Square button icon; orange JP spans x=34..189
                    clean_col = arr_b[5:29, 32, :3]
                    roi = arr_b[5:29, 34:188]
                    op = roi[:, :, 3] > 100
                    roi[op, :3] = np.broadcast_to(clean_col[:, None, :], roi.shape[:2] + (3,))[op]
                    arr_b[5:29, 34:188] = roi
                    # Also clear any stray orange/dark-red pixels right at x=188..191
                    edge = arr_b[5:29, 188:192]
                    er, eb = edge[:, :, 0].astype(int), edge[:, :, 2].astype(int)
                    bad_e = (edge[:, :, 3] > 100) & (er > eb + 25)
                    edge[bad_e, :3] = np.broadcast_to(clean_col[:, None, :], edge.shape[:2] + (3,))[bad_e]
                    arr_b[5:29, 188:192] = edge
                    new_im = Image.fromarray(arr_b, mode="RGBA")
                    d_b = ImageDraw.Draw(new_im)
                    f_b, bb_b = fit_font(payload["en"], FONT_BOLD, 148, 18, start_size=15, min_size=9, stroke_w=1)
                    d_b.text((36 + (148 - (bb_b[2] - bb_b[0])) // 2 - bb_b[0], 15 - (bb_b[3] - bb_b[1]) // 2 - bb_b[1]), payload["en"], font=f_b, fill=(255, 220, 75, 255), stroke_width=1, stroke_fill=(45, 18, 0, 255))
                elif payload["fid"] == 456 and payload["sub"] in (11, 12, 13, 14):
                    # Preserve full vertical card frames + lower English glowing vertical labels!
                    # Only replace the two top header bands: y=4..31 (blue-outlined title) and y=36..54 (scanline subheader)
                    arr_b = np.asarray(orig_im).copy()
                    right_x = 234 if payload["sub"] == 11 else 110
                    arr_b[4:32, 4:right_x, :3] = (51, 51, 51)
                    arr_b[4:32, 4:right_x, 3] = 255
                    # Restore clean horizontal scanlines from x=4 across y=36..55
                    scan_col = arr_b[36:55, 4, :].copy()
                    arr_b[36:55, 4:right_x, :] = scan_col[:, None, :]
                    new_im = Image.fromarray(arr_b, mode="RGBA")
                    d_b = ImageDraw.Draw(new_im)
                    lines = payload["en"].split("\n")
                    hdr_txt = lines[0]
                    sub_txt = lines[1] if len(lines) > 1 else ""
                    hdr_w = right_x - 8
                    f_h, bb_h = fit_font(hdr_txt, FONT_BOLD, hdr_w, 22, start_size=19, min_size=11, stroke_w=2)
                    hx = 4 + (hdr_w - (bb_h[2] - bb_h[0])) // 2 - bb_h[0]
                    hy = 18 - (bb_h[3] - bb_h[1]) // 2 - bb_h[1]
                    d_b.text((hx, hy), hdr_txt, font=f_h, fill=(255, 255, 255, 255), stroke_width=2, stroke_fill=(35, 115, 225, 255))
                    if sub_txt:
                        f_s, bb_s = fit_font(sub_txt, FONT_BOLD, hdr_w, 14, start_size=12, min_size=8, stroke_w=1)
                        sx = 4 + (hdr_w - (bb_s[2] - bb_s[0])) // 2 - bb_s[0]
                        sy = 45 - (bb_s[3] - bb_s[1]) // 2 - bb_s[1]
                        d_b.text((sx, sy), sub_txt, font=f_s, fill=(242, 246, 255, 255), stroke_width=1, stroke_fill=(0, 0, 0, 220))
                elif (payload["fid"], payload["sub"]) in ((792, 8), (2198, 17), (2283, 13), (2284, 12), (2285, 18), (2290, 10)):
                    # All 6 Team Power % bars: erase white JP '総合チーム力' (x=349..465) and dark outline (x=330..489, y=3..32)
                    arr_b = np.asarray(orig_im).copy()
                    clean_col = arr_b[3:33, 260, :].copy()
                    arr_b[3:33, 330:490, :] = clean_col[:, None, :]
                    new_im = Image.fromarray(arr_b, mode="RGBA")
                    d_b = ImageDraw.Draw(new_im)
                    f_b, bb_b = fit_font("Team Power", FONT_BOLD, 152, 18, start_size=14, min_size=9, stroke_w=1)
                    d_b.text((480 - (bb_b[2] - bb_b[0]) - bb_b[0], 16 - (bb_b[3] - bb_b[1]) // 2 - bb_b[1]), "Team Power", font=f_b, fill=(245, 248, 255, 255), stroke_width=1, stroke_fill=(0, 10, 40, 220))
                elif payload["fid"] == 1614 and payload["sub"] == 8:
                    # Leader Select yellow mode title (256x64): orig vis=(0,0,158,39); 2-line so it never clips!
                    lines = ["Form the", "Strongest Team!"]
                    f_b, bboxes, total_h = fit_multiline_font(lines, FONT_BOLD, 154, 36, start_size=17, min_size=10, line_gap=1, stroke_w=1)
                    new_im = Image.new("RGBA", orig_im.size, (0, 0, 0, 0))
                    d_b = ImageDraw.Draw(new_im)
                    cur_y = max(1, (38 - total_h) // 2)
                    for ln, lbb in zip(lines, bboxes):
                        lh = lbb[3] - lbb[1]
                        d_b.text((1 - lbb[0], cur_y - lbb[1]), ln, font=f_b, fill=(255, 220, 72, 255), stroke_width=1, stroke_fill=(35, 20, 0, 235))
                        cur_y += lh + 1
                elif payload["fid"] == 1614 and payload["sub"] == 12:
                    # Top blue header bar (640x64): erase JP watermark and draw franchise title (avoids duplicating 1614[8])
                    arr_b = np.asarray(orig_im).copy()
                    clean_col = arr_b[4:43, 200, :3].copy()
                    roi = arr_b[4:43, 320:636]
                    r_op = roi[:, :, 3] > 100
                    roi[r_op, :3] = np.broadcast_to(clean_col[:, None, :], roi.shape[:2] + (3,))[r_op]
                    arr_b[4:43, 320:636] = roi
                    # Watermark only erased: 1614[8] logo is drawn over this bar on Leader Select/Team Naming,
                    # so adding text here would overlap it.
                    new_im = Image.fromarray(arr_b, mode="RGBA")
                elif payload["fid"] == 1715 and payload["sub"] == 9:
                    # Leader Skill panel header (640x256): top tab + subheaders (Skill Name / Cost)
                    arr_b = np.asarray(orig_im).copy()
                    tab_col = arr_b[0:24, 200, :].copy()
                    arr_b[0:24, 6:196, :] = tab_col[:, None, :]
                    sub_col = arr_b[33:46, 150, :].copy()
                    arr_b[33:46, 12:120, :] = sub_col[:, None, :]
                    arr_b[33:46, 244:311, :] = sub_col[:, None, :]
                    new_im = Image.fromarray(arr_b, mode="RGBA")
                    d_b = ImageDraw.Draw(new_im)
                    f_t, bb_t = fit_font("Leader Skill", FONT_BOLD, 160, 16, start_size=15, min_size=10, stroke_w=1)
                    d_b.text((12 - bb_t[0], 14 - (bb_t[3] - bb_t[1]) // 2 - bb_t[1]), "Leader Skill", font=f_t, fill=(255, 236, 145, 255), stroke_width=1, stroke_fill=(0, 10, 42, 235))
                    f_s, bb_s = fit_font("Skill Name", FONT_BOLD, 104, 12, start_size=11, min_size=8)
                    d_b.text((16 - bb_s[0], 39 - (bb_s[3] - bb_s[1]) // 2 - bb_s[1]), "Skill Name", font=f_s, fill=(248, 252, 255, 255))
                    f_c, bb_c = fit_font("Cost", FONT_BOLD, 56, 12, start_size=11, min_size=8)
                    d_b.text((279 - (bb_c[2] - bb_c[0]) // 2 - bb_c[0], 39 - (bb_c[3] - bb_c[1]) // 2 - bb_c[1]), "Cost", font=f_c, fill=(248, 252, 255, 255))
                elif payload["fid"] == 2290 and payload["sub"] == 25:
                    # Leader Skills panel header (640x128): preserve entire window!
                    arr_b = np.asarray(orig_im).copy()
                    tab_col = arr_b[2:25, 150, :].copy()
                    arr_b[2:25, 6:142, :] = tab_col[:, None, :]
                    sub_col = arr_b[31:43, 150, :].copy()
                    arr_b[31:43, 12:120, :] = sub_col[:, None, :]
                    arr_b[31:43, 236:298, :] = sub_col[:, None, :]
                    new_im = Image.fromarray(arr_b, mode="RGBA")
                    d_b = ImageDraw.Draw(new_im)
                    f_t, bb_t = fit_font("Leader Skills", FONT_BOLD, 130, 16, start_size=15, min_size=10, stroke_w=1)
                    d_b.text((12 - bb_t[0], 14 - (bb_t[3] - bb_t[1]) // 2 - bb_t[1]), "Leader Skills", font=f_t, fill=(255, 255, 255, 255), stroke_width=1, stroke_fill=(12, 34, 96, 240))
                    f_s, bb_s = fit_font("Skill Name", FONT_BOLD, 104, 12, start_size=11, min_size=8)
                    d_b.text((14 - bb_s[0], 37 - (bb_s[3] - bb_s[1]) // 2 - bb_s[1]), "Skill Name", font=f_s, fill=(248, 252, 255, 255))
                    f_c, bb_c = fit_font("Cost", FONT_BOLD, 54, 12, start_size=11, min_size=8)
                    d_b.text((268 - (bb_c[2] - bb_c[0]) // 2 - bb_c[0], 37 - (bb_c[3] - bb_c[1]) // 2 - bb_c[1]), "Cost", font=f_c, fill=(248, 252, 255, 255))
                elif payload["fid"] == 1715 and payload["sub"] == 10:
                    # Initial Leader Points bar + orange 'pt' + tooltip callout box
                    arr_b = np.asarray(orig_im).copy()
                    # Top blue bar (y=6..23): copy clean gradient from x=280 only where opaque inside bar
                    hdr_col = arr_b[6:23, 280, :3].copy()
                    roi_h = arr_b[6:23, 22:268]
                    op_h = roi_h[:, :, 3] > 180
                    roi_h[op_h, :3] = np.broadcast_to(hdr_col[:, None, :], roi_h.shape[:2] + (3,))[op_h]
                    arr_b[6:23, 22:268] = roi_h
                    # Clear stray dark/white JP stroke above bar edge (y=0..5)
                    arr_b[0:6, 22:268, :] = 0
                    # Bottom tooltip box (y=34..53, x=14..289; cyan right border starts at x=290!)
                    tip_col = arr_b[34:53, 286, :].copy()
                    arr_b[34:53, 14:289, :] = tip_col[:, None, :]
                    new_im = Image.fromarray(arr_b, mode="RGBA")
                    d_b = ImageDraw.Draw(new_im)
                    f_h, bb_h = fit_font("Initial Leader Points", FONT_BOLD, 198, 16, start_size=14, min_size=10, stroke_w=1)
                    d_b.text((28 - bb_h[0], 14 - (bb_h[3] - bb_h[1]) // 2 - bb_h[1]), "Initial Leader Points", font=f_h, fill=(245, 250, 255, 255), stroke_width=1, stroke_fill=(0, 12, 48, 235))
                    f_pt, bb_pt = fit_font("pt", FONT_BOLD, 24, 14, start_size=12, min_size=9, stroke_w=1)
                    d_b.text((246 - bb_pt[0], 17 - (bb_pt[3] - bb_pt[1]) // 2 - bb_pt[1]), "pt", font=f_pt, fill=(255, 165, 45, 255), stroke_width=1, stroke_fill=(45, 15, 0, 235))
                    tip_txt = "Affects how often Leader Skills activate."
                    f_tip, bb_tip = fit_font(tip_txt, FONT_BOLD, 266, 16, start_size=13, min_size=9)
                    d_b.text((19 - bb_tip[0], 43 - (bb_tip[3] - bb_tip[1]) // 2 - bb_tip[1]), tip_txt, font=f_tip, fill=(245, 250, 255, 255))
                elif payload["fid"] == 2290 and payload["sub"] == 24:
                    # Leader Points bar + orange 'pt' (512x32)
                    arr_b = np.asarray(orig_im).copy()
                    # Use clean blue row median from x=245..262 (avoiding transparent right edge)
                    hdr_col = np.median(arr_b[7:24, 245:262, :3], axis=1).astype(np.uint8)
                    roi_h = arr_b[7:24, 28:242]
                    op_h = roi_h[:, :, 3] > 180
                    roi_h[op_h, :3] = np.broadcast_to(hdr_col[:, None, :], roi_h.shape[:2] + (3,))[op_h]
                    arr_b[7:24, 28:242] = roi_h
                    # Clear any stray JP anti-alias sticking above bar (y=0..6)
                    arr_b[0:7, 28:242, :] = 0
                    new_im = Image.fromarray(arr_b, mode="RGBA")
                    d_b = ImageDraw.Draw(new_im)
                    f_h, bb_h = fit_font("Leader Points", FONT_BOLD, 174, 16, start_size=14, min_size=10, stroke_w=1)
                    d_b.text((34 - bb_h[0], 15 - (bb_h[3] - bb_h[1]) // 2 - bb_h[1]), "Leader Points", font=f_h, fill=(245, 250, 255, 255), stroke_width=1, stroke_fill=(0, 12, 48, 235))
                    f_pt, bb_pt = fit_font("pt", FONT_BOLD, 24, 14, start_size=12, min_size=9, stroke_w=1)
                    d_b.text((216 - bb_pt[0], 18 - (bb_pt[3] - bb_pt[1]) // 2 - bb_pt[1]), "pt", font=f_pt, fill=(255, 165, 45, 255), stroke_width=1, stroke_fill=(45, 15, 0, 235))
                elif payload["fid"] == 1233 and payload["sub"] == 3:
                    arr_b = np.asarray(orig_im).copy()
                    bg_col = arr_b[4:21, 120, :].copy()
                    arr_b[4:21, 6:112, :] = bg_col[:, None, :]
                    new_im = Image.fromarray(arr_b, mode="RGBA")
                    d_b = ImageDraw.Draw(new_im)
                    f_b, bb_b = fit_font("Move List", FONT_BOLD, 100, 14, start_size=12, min_size=8)
                    d_b.text((10 - bb_b[0], 12 - (bb_b[3] - bb_b[1]) // 2 - bb_b[1]), "Move List", font=f_b, fill=(248, 250, 255, 255))
                elif payload["fid"] == 1233 and payload["sub"] == 26:
                    arr_b = np.asarray(orig_im).copy()
                    bg_col = arr_b[0:20, 260, :].copy()
                    arr_b[0:20, 6:202, :] = bg_col[:, None, :]
                    new_im = Image.fromarray(arr_b, mode="RGBA")
                    d_b = ImageDraw.Draw(new_im)
                    f_b, bb_b = fit_font("Practice Info", FONT_BOLD, 180, 16, start_size=13, min_size=9)
                    d_b.text((12 - bb_b[0], 11 - (bb_b[3] - bb_b[1]) // 2 - bb_b[1]), "Practice Info", font=f_b, fill=(248, 252, 255, 255))
                elif payload["fid"] == 1482 and payload["sub"] == 19:
                    arr_b = np.asarray(orig_im).copy()
                    bg_col = arr_b[4:21, 180, :].copy()
                    arr_b[4:21, 6:112, :] = bg_col[:, None, :]
                    new_im = Image.fromarray(arr_b, mode="RGBA")
                    d_b = ImageDraw.Draw(new_im)
                    f_b, bb_b = fit_font("Details", FONT_BOLD, 100, 14, start_size=12, min_size=8)
                    d_b.text((10 - bb_b[0], 12 - (bb_b[3] - bb_b[1]) // 2 - bb_b[1]), "Details", font=f_b, fill=(248, 250, 255, 255))
                elif payload["fid"] == 1482 and payload["sub"] == 20:
                    arr_b = np.asarray(orig_im).copy()
                    bg_col = arr_b[4:21, 180, :].copy()
                    arr_b[4:21, 6:146, :] = bg_col[:, None, :]
                    new_im = Image.fromarray(arr_b, mode="RGBA")
                    d_b = ImageDraw.Draw(new_im)
                    f_b, bb_b = fit_font("Owned Moves", FONT_BOLD, 134, 14, start_size=12, min_size=8)
                    d_b.text((10 - bb_b[0], 12 - (bb_b[3] - bb_b[1]) // 2 - bb_b[1]), "Owned Moves", font=f_b, fill=(248, 250, 255, 255))
                elif payload["fid"] == 2288 and payload["sub"] == 14:
                    arr_b = np.asarray(orig_im).copy()
                    arr_b[1:23, 28:308, :] = 0
                    new_im = Image.fromarray(arr_b, mode="RGBA")
                    d_b = ImageDraw.Draw(new_im)
                    f_b, bb_b = fit_font("Latest Meeting Comment", FONT_BOLD, 240, 18, start_size=14, min_size=9, stroke_w=1)
                    d_b.text((32 - bb_b[0], 12 - (bb_b[3] - bb_b[1]) // 2 - bb_b[1]), "Latest Meeting Comment", font=f_b, fill=(248, 252, 255, 255), stroke_width=1, stroke_fill=(0, 12, 48, 235))
                elif payload["fid"] == 953 and payload["sub"] == 9:
                    arr_b = np.asarray(orig_im).copy()
                    pill_col = arr_b[8:25, 252, :].copy()
                    arr_b[8:25, 258:354, :] = pill_col[:, None, :]
                    new_im = Image.fromarray(arr_b, mode="RGBA")
                    d_b = ImageDraw.Draw(new_im)
                    f_b, bb_b = fit_font("Match Status", FONT_BOLD, 92, 14, start_size=11, min_size=8)
                    d_b.text((306 - (bb_b[2] - bb_b[0]) // 2 - bb_b[0], 16 - (bb_b[3] - bb_b[1]) // 2 - bb_b[1]), "Match Status", font=f_b, fill=(245, 250, 255, 255))
                elif payload["fid"] == 2158 and payload["sub"] == 7:
                    arr_b = np.asarray(orig_im).copy()
                    x0, x1 = 266, 374
                    c_l = arr_b[4:24, x0, :3].astype(np.float32)
                    c_r = arr_b[4:24, x1, :3].astype(np.float32)
                    t = np.linspace(0.0, 1.0, x1 - x0, dtype=np.float32)[None, :, None]
                    arr_b[4:24, x0:x1, :3] = np.clip(c_l[:, None, :] * (1.0 - t) + c_r[:, None, :] * t, 0, 255).astype(np.uint8)
                    new_im = Image.fromarray(arr_b, mode="RGBA")
                    d_b = ImageDraw.Draw(new_im)
                    f_b, bb_b = fit_font("Tactics", FONT_BOLD, 100, 18, start_size=15, min_size=10)
                    tx = 320 - (bb_b[2] - bb_b[0]) // 2 - bb_b[0]
                    ty = 14 - (bb_b[3] - bb_b[1]) // 2 - bb_b[1]
                    d_b.text((tx + 1, ty + 1), "Tactics", font=f_b, fill=(0, 16, 56, 220))
                    d_b.text((tx, ty), "Tactics", font=f_b, fill=(255, 255, 255, 255))
                elif (payload["fid"], payload["sub"]) in {
                    (2281, 18), (2282, 14), (2286, 14), (2287, 9), (2288, 18), (2289, 18)
                }:
                    # Preserve full vertical Status watermark panels; erase ONLY vertical JP subtitle strip
                    jp_rects = {
                        (2281, 18): (104, 358, 457, 496),  # Ability learning
                        (2282, 14): (216, 358, 456, 496),  # Friendship
                        (2286, 14): (136, 358, 456, 496),  # Parameter
                        (2287, 9):  (138, 358, 457, 496),  # Profile
                        (2288, 18): (176, 358, 456, 496),  # Progress
                        (2289, 18): (218, 358, 456, 496),  # Skill learning
                    }
                    y0, y1, x0, x1 = jp_rects[(payload["fid"], payload["sub"])]
                    arr_b = np.asarray(orig_im).copy()
                    clean_col = arr_b[y0:y1, 504, :].copy()
                    arr_b[y0:y1, x0:x1, :] = clean_col[:, None, :]
                    new_im = Image.fromarray(arr_b, mode="RGBA")
                elif payload["fid"] == 2287 and payload["sub"] == 10:
                    # 11 cyan Profile field labels aligned to exact original Y-rows inside x=0..86
                    arr_o = np.asarray(orig_im)
                    rows = detect_profile_rows(arr_o)
                    if len(rows) != 11:
                        rows = [
                            (0, 15), (23, 38), (46, 61), (70, 85), (93, 108),
                            (117, 132), (140, 155), (164, 179), (187, 202), (210, 225), (233, 249),
                        ]
                    lines = payload["en"].split("\n")
                    new_im = Image.new("RGBA", orig_im.size, (0, 0, 0, 0))
                    d_p = ImageDraw.Draw(new_im)
                    col_cx = 43
                    max_w = 84
                    for (y0, y1), lbl in zip(rows, lines):
                        row_h = max(12, y1 - y0 + 1)
                        f_p, bb_p = fit_font(lbl, FONT_BOLD, max_w, min(14, row_h), start_size=12, min_size=8)
                        tw = bb_p[2] - bb_p[0]
                        th = bb_p[3] - bb_p[1]
                        lx = max(1, min(86 - tw, col_cx - tw // 2)) - bb_p[0]
                        ly = y0 + (row_h - th) // 2 - bb_p[1]
                        d_p.text((lx + 1, ly + 1), lbl, font=f_p, fill=(0, 12, 32, 210))
                        d_p.text((lx, ly), lbl, font=f_p, fill=(86, 220, 243, 255))
                elif (payload["fid"], payload["sub"]) in {(2281, 19), (2286, 21), (2289, 19)}:
                    # Vertical Status side-tab labels rotated 90 deg CW to match original span
                    w_t, h_t = orig_im.size
                    arr_o = np.asarray(orig_im)
                    bb_o = vis_bbox(arr_o)
                    y0, y1 = (bb_o[1], bb_o[3]) if bb_o else (2, h_t - 4)
                    x0, x1 = (bb_o[0], bb_o[2]) if bb_o else (0, 22)
                    span_h = max(32, y1 - y0 + 1)
                    span_w = max(16, min(w_t, x1 - x0 + 2))
                    tmp = Image.new("RGBA", (span_h, span_w), (0, 0, 0, 0))
                    d_t = ImageDraw.Draw(tmp)
                    f_t, bb_t = fit_font(payload["en"], FONT_BOLD, span_h - 4, span_w - 2, start_size=16, min_size=9)
                    tw = bb_t[2] - bb_t[0]
                    th = bb_t[3] - bb_t[1]
                    tx = (span_h - tw) // 2 - bb_t[0]
                    ty = (span_w - th) // 2 - bb_t[1]
                    d_t.text((tx + 1, ty + 1), payload["en"], font=f_t, fill=(10, 16, 36, 190))
                    d_t.text((tx, ty), payload["en"], font=f_t, fill=(198, 202, 210, 255))
                    rot = tmp.transpose(Image.ROTATE_270)
                    new_im = Image.new("RGBA", (w_t, h_t), (0, 0, 0, 0))
                    px = max(0, min(w_t - rot.width, (x0 + x1 - rot.width) // 2))
                    new_im.paste(rot, (px, y0), rot)
                elif kind in ("button", "tab", "badge", "bar_overlay"):
                    new_im = render_button_ui(orig_im, payload)
                else:
                    new_im = render_transparent_ui(orig_im, payload)
                if len(rev_ui_jpfl) < 28:
                    rev_ui_jpfl.append((f"J{fid}[{sub_idx}] {kind}", orig_im, new_im))
                if (fid == 448 and sub_idx == 3) or (fid == 792 and sub_idx == 8) or (fid == 456 and sub_idx in (11, 12, 13, 14)):
                    o_fx = orig_im.crop((0, 0, orig_im.width, 300)) if fid == 456 else orig_im
                    n_fx = new_im.crop((0, 0, new_im.width, 300)) if fid == 456 else new_im
                    rev_fixes.append((f"J{fid}[{sub_idx}]", o_fx, n_fx))
                repl[sub_idx] = new_im
                total_rendered += 1

            # Fix Konami's off-by-one 0x7F -> 0x80 CLUT alpha bug on title '最強' flame mask (DATE bit 7)
            raw_clut_overrides = None
            if fid in (459, 728):
                s19 = parsed["subs"][19]
                c_raw = bytearray(s19["c_raw"])
                n_cols = 256 if s19["psm"] == 19 else 16
                fixed = 0
                for ci in range(n_cols):
                    a_off = 0x30 + ci * 4 + 3
                    if c_raw[a_off] == 0x7F:
                        c_raw[a_off] = 0x80
                        fixed += 1
                common.check(fixed == 2, f"Expected 2 CLUT 0x7F entries in J{fid}[19], got {fixed}")
                raw_clut_overrides = {19: bytes(c_raw)}
            rebuilt = gfx_codec.rebuild_jpfl(parsed, repl, raw_clut_overrides=raw_clut_overrides)
            orig_total_bytes += len(raw)
            new_total_bytes += len(rebuilt)
            with open(os.path.join(PATCHED_DIR, f"JPFL_{fid}.bin"), "wb") as out_f:
                out_f.write(rebuilt)
            jpfl_patched_files += 1

    # Save before/after visual review sheets!
    save_ba_sheet(rev_moves, os.path.join(REVIEW_DIR, "review_moves.png"), cols=1, max_cell_w=256, max_cell_h=34)
    save_ba_sheet(rev_chars, os.path.join(REVIEW_DIR, "review_chars.png"), cols=1, max_cell_w=260, max_cell_h=66)
    save_ba_sheet(rev_profiles, os.path.join(REVIEW_DIR, "review_profiles.png"), cols=1, max_cell_w=256, max_cell_h=256)
    save_ba_sheet(rev_ui_txdt, os.path.join(REVIEW_DIR, "review_ui_txdt.png"), cols=1, max_cell_w=300, max_cell_h=72)
    save_ba_sheet(rev_ui_jpfl, os.path.join(REVIEW_DIR, "review_ui_jpfl.png"), cols=1, max_cell_w=300, max_cell_h=68)
    save_ba_sheet(rev_fixes, os.path.join(REVIEW_DIR, "review_fixes.png"), cols=1, max_cell_w=480, max_cell_h=120)

    delta_mb = (new_total_bytes - orig_total_bytes) / (1024 * 1024)
    print(f"[GFX-RENDER] Rendered {total_rendered} textures across {txdt_patched_files} TXDT + {jpfl_patched_files} JPFL files!")
    print(f"  Size: {orig_total_bytes / 1024 / 1024:.2f} MB -> {new_total_bytes / 1024 / 1024:.2f} MB (delta {delta_mb:+.2f} MB)")
    print(f"  Review sheets saved to {REVIEW_DIR}")


if __name__ == "__main__":
    main()
