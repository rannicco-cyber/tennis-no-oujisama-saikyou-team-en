import argparse
import datetime
import json
import os
import re
import shutil
import struct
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
def render_teal_nameplate(orig_im: Image.Image, text: str, cx_override: Optional[int] = None, max_w_override: Optional[int] = None) -> Image.Image:
    w, h = orig_im.size
    arr = np.asarray(orig_im)
    fill_rgb = sample_fill_color(arr, default=(92, 178, 165))
    # Brighten slightly so thin English stems read super crisply on PS2 CRTs/emulators
    fill = (min(255, fill_rgb[0] + 22), min(255, fill_rgb[1] + 22), min(255, fill_rgb[2] + 20), 255)
    bb = vis_bbox(arr)
    # Match vertical center & left/center placement within safe margins
    cy = ((bb[1] + bb[3]) // 2) if bb else (h // 2 - 2)
    max_w = max_w_override if max_w_override is not None else (w - 6)
    max_h = max(14, h - 8)
    font, tbb = fit_font(text, FONT_ARIAL_B, max_w, max_h, start_size=15, min_size=8, stroke_w=2)
    tw = tbb[2] - tbb[0]
    th = tbb[3] - tbb[1]
    if cx_override is not None:
        x = max(0, min(w - tw, cx_override - tw // 2)) - tbb[0]
    else:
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


def render_t2278_option_value(orig_im: Image.Image, entry: dict) -> Image.Image:
    """TXDT 2278 Option menu values (shared baseline, exact bright/dim alignment)."""
    w, h = orig_im.size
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


def render_t2679_block_badge(orig_im: Image.Image, entry: dict) -> Image.Image:
    """TXDT 2679 vertical tournament bracket badges (Block A..E)."""
    w, h = orig_im.size
    m = re.search(r"\b([A-E])\b", entry["en"])
    letter = m.group(1) if m else "A"
    out = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    d = ImageDraw.Draw(out)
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


def render_t2388_bonus_banner(orig_im: Image.Image, entry: dict) -> Image.Image:
    """TXDT 2388 fiery orange/gold Bonus menu banners (inactive gray for sub >= 4)."""
    w, h = orig_im.size
    arr = np.asarray(orig_im)
    solid_black = _is_solid_black_bg(arr)
    if solid_black:
        lum_all = 0.299 * arr[:, :, 0] + 0.587 * arr[:, :, 1] + 0.114 * arr[:, :, 2]
        ys, xs = np.where(lum_all > 25)
        bb = (int(xs.min()), int(ys.min()), int(xs.max()), int(ys.max())) if len(xs) else None
    else:
        bb = vis_bbox(arr)
    words = entry["en"].split(" ")
    if "\n" not in entry["en"] and len(words) == 2 and w <= 256 and h >= 96:
        text_use = words[0] + "\n" + words[1]
    else:
        text_use = entry["en"]
    lines = text_use.split("\n")
    font, bboxes, total_h = fit_multiline_font(lines, FONT_IMPACT, w - 8, h - 10, start_size=48, min_size=14, line_gap=2, stroke_w=2)
    out = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    d = ImageDraw.Draw(out)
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


def render_t2061_icon_label(orig_im: Image.Image, entry: dict) -> Image.Image:
    """Preserve PS2 button icon on TXDT 2061 (h=32; L1/R1 subs 13,21 end at x=63, others at x=22)."""
    w, h = orig_im.size
    icon_w = 64 if entry["sub"] in (13, 21) else 22
    out = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    icon_crop = orig_im.crop((0, 0, min(icon_w, w), h))
    out.paste(icon_crop, (0, 0), icon_crop)
    d = ImageDraw.Draw(out)
    avail_w = max(12, w - icon_w - 3)
    font, tbb = fit_font(entry["en"], FONT_BOLD, avail_w, h - 6, start_size=14, min_size=8, stroke_w=1)
    th = tbb[3] - tbb[1]
    d.text((icon_w + 1 - tbb[0], (h - th) // 2 - 1 - tbb[1]), entry["en"], font=font, fill=(255, 240, 245, 255), stroke_width=1, stroke_fill=(0, 0, 0, 255))
    return out


def render_t2145_bowling_bar(orig_im: Image.Image, entry: dict) -> Image.Image:
    """Slanted red/blue bowling condition bars (TXDT 2145[31..36])."""
    arr = np.asarray(orig_im).copy()
    is_red = entry["sub"] in (31, 32, 33)
    clean_col = arr[9:24, 50, :].copy()
    arr[:9, :, :] = 0
    arr[24:, :, :] = 0
    arr[9:24, 54:456, :] = clean_col[:, None, :]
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


def render_naming_curved_tab(orig_im: Image.Image, entry: dict) -> Image.Image:
    """Erase JP text on curved Name Entry sidebar tabs/buttons without touching bevels or borders."""
    arr = np.asarray(orig_im).copy()
    h, w = arr.shape[:2]
    orig_alpha = arr[:, :, 3]
    op_mask = orig_alpha > 128
    ys = np.where(op_mask.any(axis=1))[0]
    if len(ys) == 0:
        return render_transparent_ui(orig_im, entry)
    y0, y1 = int(ys[0]), int(ys[-1])
    rx = {}
    for y in range(y0, y1 + 1):
        xs = np.where(op_mask[y])[0]
        if len(xs):
            rx[y] = int(xs[-1])

    fid = entry["fid"]
    sub = entry["sub"]
    is_back = (fid == 2072 and sub in (6, 13)) or (fid == 2070 and sub == 8)
    is_confirm = (fid == 2072 and sub in (5, 12)) or (fid == 2070 and sub == 9)
    y_er0, y_er1 = (14, 41) if is_confirm else (4, 29)
    x_er0, x_er1 = (15, 88) if is_back else (26, 77)

    y_ref = min(y1, y0 + 3)
    ref_row = arr[y_ref, :, :3].astype(np.float32)
    l_ref = np.median(ref_row[2:12], axis=0)

    for y in range(max(y0, y_er0), min(y1, y_er1) + 1):
        if y not in rx:
            continue
        bevel_limit = rx[y] - 11
        x_r = min(x_er1, bevel_limit)
        if x_r < x_er0:
            continue
        c_l = np.median(arr[y, max(2, x_er0 - 6):max(3, x_er0 - 1), :3].astype(np.float32), axis=0)
        if x_r + 4 <= rx[y] - 10:
            c_r = np.median(arr[y, x_r + 1:min(rx[y] - 10, x_r + 7), :3].astype(np.float32), axis=0)
            t = np.linspace(0.0, 1.0, x_r - x_er0 + 1, dtype=np.float32)[:, None]
            fill = c_l[None, :] * (1.0 - t) + c_r[None, :] * t
        else:
            fill = ref_row[x_er0:x_r + 1] + (c_l - l_ref)[None, :]
        arr[y, x_er0:x_r + 1, :3] = np.clip(np.rint(fill), 0, 255).astype(np.uint8)

    mid_y = (y0 + y1) // 2
    rx_mid = rx[mid_y]
    tx_l, tx_r = 6, rx_mid - 14
    ty_t, ty_b = y0 + 3, y1 - 3
    text = entry["en"]
    font, tbb = fit_font(text, FONT_BOLD, max(16, tx_r - tx_l), max(10, ty_b - ty_t), start_size=15, min_size=10)
    tw, th = tbb[2] - tbb[0], tbb[3] - tbb[1]
    tx = tx_l + (tx_r - tx_l - tw) // 2 - tbb[0]
    ty = ty_t + (ty_b - ty_t - th) // 2 - tbb[1]

    ov = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    d = ImageDraw.Draw(ov)
    is_selected = (fid == 2072 and sub <= 6)
    if is_selected:
        d.text((tx, ty + 1), text, font=font, fill=(235, 250, 255, 220))
        d.text((tx, ty), text, font=font, fill=(12, 26, 70, 255))
    else:
        for dx, dy in ((-1, 0), (1, 0), (0, -1), (0, 1), (1, 1)):
            d.text((tx + dx, ty + dy), text, font=font, fill=(10, 18, 52, 240))
        d.text((tx, ty), text, font=font, fill=(242, 248, 255, 255))

    ov_arr = np.asarray(ov).copy()
    allow = np.zeros((h, w), dtype=bool)
    for y, r_val in rx.items():
        lim = max(0, r_val - 10)
        allow[y, :lim] = True
    allow &= (orig_alpha > 200)
    ov_arr[~allow, 3] = 0

    out = Image.fromarray(arr, mode="RGBA")
    out.alpha_composite(Image.fromarray(ov_arr, mode="RGBA"))
    return out


def render_j2070_name_bar(orig_im: Image.Image) -> Image.Image:
    """Redraw JPFL_2070[19] (512x64) with 14 recessed 20x40 boxes across x=110..417 (pitch 22 px)."""
    arr = np.asarray(orig_im).copy()
    common.check(arr.shape[:2] == (64, 512), f"Unexpected JPFL_2070[19] shape: {arr.shape}")
    box_col = arr[10:52, 127].copy()   # Konami vertical dark-gray box gradient (y=10..51)
    div_col = arr[10:52, 147].copy()   # Konami vertical slate-blue metallic divider
    bevel_r = arr[10:52, 418].copy()   # Clean right bevel transition edge
    black = np.array([0, 0, 0, 255], dtype=np.uint8)

    for i in range(common.NAME14_MAX_CHARS):
        bx = 110 + i * 22
        arr[10:52, bx + 1:bx + 19] = box_col[:, None, :]
        arr[10:52, bx] = box_col
        arr[10:52, bx + 19] = box_col
        arr[11:51, bx] = black
        arr[11:51, bx + 19] = black
        if i < common.NAME14_MAX_CHARS - 1:
            arr[10:52, bx + 20:bx + 22] = div_col[:, None, :]
    arr[10:52, 416:418] = bevel_r[:, None, :]
    return Image.fromarray(arr, mode="RGBA")


def render_j2070_name_cursor(orig_im: Image.Image) -> Image.Image:
    """Resize JPFL_2070[3] (64x64) white selection frame from 35x41 to 20x41."""
    arr = np.asarray(orig_im)
    common.check(arr.shape[:2] == (64, 64), f"Unexpected JPFL_2070[3] shape: {arr.shape}")
    out = np.zeros_like(arr)
    out[:, 0:4] = arr[:, 0:4]
    out[:, 4:16] = arr[:, 10:22]
    out[:, 16:20] = arr[:, 31:35]
    return Image.fromarray(out, mode="RGBA")


def build_t855_clean_templates(parsed_txdt: dict) -> Dict[str, Image.Image]:
    """Build pixel-perfect selected/unselected hub button blanks from T855[12] and T855[25]."""
    tpls: Dict[str, Image.Image] = {}
    for key, sub_idx in (("sel", 12), ("uns", 25)):
        s = parsed_txdt["subs"][sub_idx]
        im, _ = gfx_codec.decode_ps2_tex(s["p_raw"], s["c_raw"], s["w"], s["h"])
        arr = np.asarray(im).copy()
        x0, x1 = 68, 113
        c_l = arr[3:25, x0 - 1, :3].astype(np.float32)
        c_r = arr[3:25, x1, :3].astype(np.float32)
        t = np.linspace(0.0, 1.0, x1 - x0, dtype=np.float32)[None, :, None]
        arr[3:25, x0:x1, :3] = np.clip(np.rint(c_l[:, None, :] * (1.0 - t) + c_r[:, None, :] * t), 0, 255).astype(np.uint8)
        tpls[key] = Image.fromarray(arr, mode="RGBA")
    return tpls


def render_t855_hub_button(templates: Dict[str, Image.Image], entry: dict) -> Image.Image:
    """Render TXDT_855 main hub button over clean OEM gradient template with zero JP ghosting."""
    is_sel = entry["sub"] <= 12
    out = templates["sel" if is_sel else "uns"].copy()
    text = entry["en"]
    sw = 1 if is_sel else 0
    font, tbb = fit_font(text, FONT_BOLD, 122, 17, start_size=15, min_size=10, stroke_w=sw)
    tw = tbb[2] - tbb[0]
    th = tbb[3] - tbb[1]
    tx = 36 + (126 - tw) // 2 - tbb[0]
    ty = 13 - th // 2 - tbb[1]

    ov = Image.new("RGBA", out.size, (0, 0, 0, 0))
    d = ImageDraw.Draw(ov)
    if is_sel:
        d.text((tx + 1, ty + 1), text, font=font, fill=(8, 18, 56, 200), stroke_width=1, stroke_fill=(8, 18, 56, 200))
        d.text((tx, ty), text, font=font, fill=(255, 255, 255, 255), stroke_width=1, stroke_fill=(12, 28, 82, 240))
    else:
        d.text((tx + 1, ty + 1), text, font=font, fill=(8, 14, 44, 235))
        d.text((tx, ty), text, font=font, fill=(212, 224, 246, 255))
    return Image.alpha_composite(out, ov)


def render_week_bar_sprite(orig_im: Image.Image, entry: dict) -> Image.Image:
    """Render consistent, baseline-aligned top-bar week sprites for JPFL_1614 & JPFL_2198."""
    key = (entry["fid"], entry["sub"])
    if key in ((1614, 3), (2198, 4)):
        return Image.new("RGBA", orig_im.size, (0, 0, 0, 0))
    text = entry["en"]
    font = get_font(FONT_BOLD, 16)
    dummy = ImageDraw.Draw(Image.new("RGBA", (8, 8)))
    cap_bb = dummy.textbbox((0, 0), "Wk", font=font, stroke_width=1)
    tbb = dummy.textbbox((0, 0), text, font=font, stroke_width=1)
    tw = tbb[2] - tbb[0]
    if key in ((1614, 7), (2198, 8)):  # "Wk" (64x32)
        tx = 2 - tbb[0]
        ty = 21 - cap_bb[3]
    elif key in ((1614, 6), (2198, 7)):  # "Tourney in" (128x32)
        tx = (orig_im.size[0] - tw) // 2 - tbb[0]
        ty = 17 - cap_bb[3]
    else:  # (1614, 2) / (2198, 3) -> "wks" (64x32)
        tx = 7 - tbb[0]
        ty = 17 - cap_bb[3]
    return draw_glow_text(
        orig_im.size, text, font, (tx, ty),
        fill=(246, 250, 255, 255), glow_rgb=(65, 140, 255),
        radius=1.4, glow_strength=1, stroke_w=1, stroke_fill=(10, 24, 68, 220),
    )


def render_gradient_pill_button(
    orig_im: Image.Image,
    entry: dict,
    inset_l: int,
    inset_r: int,
    inset_t: int,
    inset_b: int,
    start_size: int = 16,
    flatten_alpha: bool = False,
) -> Image.Image:
    """Erase JP text on horizontal-gradient pill/tab buttons via row-wise lerp_rgb."""
    arr = np.asarray(orig_im).copy()
    bb = vis_bbox(arr, alpha_thresh=100)
    if bb is None:
        return render_transparent_ui(orig_im, entry)
    bx0, by0, bx1, by1 = bb
    x0 = max(0, bx0 + inset_l)
    x1 = min(orig_im.width - 1, bx1 - inset_r)
    y0 = max(0, by0 + inset_t)
    y1 = min(orig_im.height - 1, by1 - inset_b)
    if x1 <= x0 + 2 or y1 <= y0 + 1:
        return render_button_ui(orig_im, entry)

    span = x1 - x0 + 1
    t = np.linspace(0.0, 1.0, span, dtype=np.float32)[:, None]
    for y in range(y0, y1 + 1):
        c_l = arr[y, x0, :3].astype(np.float32)
        c_r = arr[y, x1, :3].astype(np.float32)
        interp = np.clip(np.rint(c_l[None, :] * (1.0 - t) + c_r[None, :] * t), 0, 255).astype(np.uint8)
        mask = arr[y, x0:x1 + 1, 3] > 150
        arr[y, x0:x1 + 1, :3][mask] = interp[mask]
        if flatten_alpha:
            arr[y, x0:x1 + 1, 3][mask] = arr[y, x0, 3]

    out = Image.fromarray(arr, mode="RGBA")
    mid_px = arr[(y0 + y1) // 2, (x0 + x1) // 2, :3].astype(float)
    bg_lum = 0.299 * mid_px[0] + 0.587 * mid_px[1] + 0.114 * mid_px[2]

    text = entry["en"]
    avail_w = max(16, (x1 - x0 + 1) - 4)
    avail_h = max(10, (y1 - y0 + 1) - 1)
    sw = 1 if (90 <= bg_lum < 165) else 0
    font, tbb = fit_font(text, FONT_BOLD, avail_w, avail_h, start_size=start_size, min_size=7, stroke_w=sw)
    tw, th = tbb[2] - tbb[0], tbb[3] - tbb[1]
    tx = x0 + ((x1 - x0 + 1) - tw) // 2 - tbb[0]
    ty = y0 + ((y1 - y0 + 1) - th) // 2 - tbb[1]

    d = ImageDraw.Draw(out)
    if bg_lum >= 165:
        d.text((tx, ty + 1), text, font=font, fill=(240, 250, 255, 200))
        d.text((tx, ty), text, font=font, fill=(14, 26, 62, 255))
    elif bg_lum >= 90:
        d.text((tx, ty), text, font=font, fill=(255, 255, 255, 255), stroke_width=1, stroke_fill=(8, 20, 62, 235))
    else:
        d.text((tx + 1, ty + 1), text, font=font, fill=(8, 12, 30, 230))
        d.text((tx, ty), text, font=font, fill=(225, 230, 238, 255))
    return out


def render_t2145_circle_badge(orig_im: Image.Image, entry: dict) -> Image.Image:
    """Reconstruct smooth 3D sphere shading and draw crisp Light/Med/Heavy labels on TXDT_2145[0..2]."""
    arr = np.asarray(orig_im).copy()
    h, w = arr.shape[:2]
    yy, xx = np.mgrid[0:h, 0:w]
    cx, cy = 21.5, 20.0
    r_inner2 = (xx - cx) ** 2 + (yy - cy) ** 2
    ell2 = ((xx - cx) / 21.0) ** 2 + ((yy - cy) / 19.5) ** 2
    bad = (arr[:, :, 3] > 200) & (r_inner2 <= 17.6 ** 2)
    clean = (arr[:, :, 3] >= 250) & (r_inner2 > 17.6 ** 2) & (ell2 < 0.92)
    if clean.sum() >= 10 and bad.any():
        dist = np.hypot(xx - 14.5, yy - 13.5)
        d_clean = dist[clean]
        bins = np.arange(0.0, float(dist.max()) + 2.0, 2.0)
        b_centers = []
        rgb_bins = [[], [], []]
        for b0, b1 in zip(bins[:-1], bins[1:]):
            sel = (d_clean >= b0) & (d_clean < b1)
            if sel.any():
                b_centers.append(float(d_clean[sel].mean()))
                for c in range(3):
                    rgb_bins[c].append(float(np.median(arr[:, :, c][clean][sel])))
        out_rgb = arr[:, :, :3].astype(np.float32)
        for c in range(3):
            init_vals = np.interp(dist[bad], b_centers, rgb_bins[c])
            u = out_rgb[:, :, c].copy()
            u[bad] = init_vals
            for _ in range(24):
                avg = 0.25 * (np.roll(u, 1, 0) + np.roll(u, -1, 0) + np.roll(u, 1, 1) + np.roll(u, -1, 1))
                u[bad] = avg[bad]
            out_rgb[:, :, c] = u
        arr[:, :, :3] = np.clip(np.rint(out_rgb), 0, 255).astype(np.uint8)

    out = Image.fromarray(arr, mode="RGBA")
    d = ImageDraw.Draw(out)
    text = entry["en"]
    font, tbb = fit_font(text, FONT_COND, 32, 16, start_size=12, min_size=9, stroke_w=1)
    tw, th = tbb[2] - tbb[0], tbb[3] - tbb[1]
    tx = int(round(cx)) - tw // 2 - tbb[0]
    ty = int(round(cy)) - th // 2 - tbb[1]
    d.text((tx, ty), text, font=font, fill=(255, 255, 255, 255), stroke_width=1, stroke_fill=(10, 14, 28, 245))
    return out


def render_t951_school_label(orig_im: Image.Image, entry: dict) -> Image.Image:
    """Render Scout Menu school label enlarged across x=0..52, y=0..20 to fill the shifted purple box."""
    w, h = orig_im.size
    text = entry["en"]
    max_w, max_h = 52, 18
    cx, cy = 26, 10
    font, tbb = fit_font(text, FONT_BOLD, max_w=max_w, max_h=max_h, start_size=15, min_size=12, stroke_w=0)
    tw = tbb[2] - tbb[0]
    th = tbb[3] - tbb[1]
    out = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    if tw <= max_w:
        x = max(0, cx - tw // 2) - tbb[0]
        y = max(0, cy - th // 2) - tbb[1]
        d = ImageDraw.Draw(out)
        d.text((x + 1, y + 1), text, font=font, fill=(0, 0, 0, 175))
        d.text((x, y), text, font=font, fill=(255, 255, 255, 255))
    else:
        # Keep crisp full height for long names by gently condensing horizontally to max_w
        f_big = ImageFont.truetype(FONT_BOLD, 13)
        bb = f_big.getbbox(text)
        sw, sh = (bb[2] - bb[0]) + 4, (bb[3] - bb[1]) + 4
        strip = Image.new("RGBA", (sw, sh), (0, 0, 0, 0))
        sd = ImageDraw.Draw(strip)
        sd.text((1 - bb[0] + 1, 1 - bb[1] + 1), text, font=f_big, fill=(0, 0, 0, 175))
        sd.text((1 - bb[0], 1 - bb[1]), text, font=f_big, fill=(255, 255, 255, 255))
        tight = strip.getbbox()
        if tight:
            strip = strip.crop(tight)
        target_h = min(max_h, strip.height)
        cond = strip.resize((max_w, target_h), Image.LANCZOS)
        out.alpha_composite(cond, (max(0, cx - cond.width // 2), max(0, cy - cond.height // 2)))
    return out


def render_txdt_ui_entry(orig_im: Image.Image, entry: dict) -> Image.Image:
    """Dispatch TXDT UI entry to its bespoke helper or generic style renderer."""
    fid = entry["fid"]
    sub = entry["sub"]
    kind = entry.get("kind", "transparent_text")
    if fid == 951:
        return render_t951_school_label(orig_im, entry)
    if fid == 2072 and sub in range(14):
        return render_naming_curved_tab(orig_im, entry)
    if fid == 2278:
        return render_t2278_option_value(orig_im, entry)
    if fid == 2388:
        return render_t2388_bonus_banner(orig_im, entry)
    if fid == 2061 and orig_im.size[1] == 32:
        return render_t2061_icon_label(orig_im, entry)
    if fid == 2679 and not _is_solid_black_bg(np.asarray(orig_im)):
        return render_t2679_block_badge(orig_im, entry)
    if fid == 2145 and sub in (31, 32, 33, 34, 35, 36) and kind in ("button", "tab", "badge", "bar_overlay"):
        return render_t2145_bowling_bar(orig_im, entry)
    if fid == 2145 and sub in (0, 1, 2):
        return render_t2145_circle_badge(orig_im, entry)
    if fid == 1359 and sub in range(4):
        return render_gradient_pill_button(orig_im, entry, 3, 3, 3, 3, start_size=13)
    if fid == 1536 and sub in range(6):
        return render_gradient_pill_button(orig_im, entry, 3, 4, 3, 4, start_size=16)
    if fid in (2168, 2169, 2350) and kind == "tab":
        return render_gradient_pill_button(orig_im, entry, 4, 4, 3, 4, start_size=15)
    if fid == 2712 and sub in range(8):
        return render_gradient_pill_button(orig_im, entry, 5, 5, 4, 4, start_size=20)
    if fid == 793 and kind == "tab":
        return render_gradient_pill_button(orig_im, entry, 3, 3, 2, 1, start_size=14)
    if fid == 851 and kind == "button":
        return render_gradient_pill_button(orig_im, entry, 4, 4, 3, 3, start_size=15)
    if kind in ("button", "tab", "badge", "bar_overlay"):
        return render_button_ui(orig_im, entry)
    return render_transparent_ui(orig_im, entry)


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

    text = entry["en"]
    kind = entry.get("kind", "transparent_text")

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
    tokens = [tuple(pair) for pair in entry.get("bar_hints", [])]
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

    # Check special fid overrides before generic bar/button logic
    kind = entry.get("kind", "button")
    if kind == "bar_overlay":
        return render_bar_overlay(orig_im, entry)

    bb = vis_bbox(arr, alpha_thresh=100)
    if bb is None:
        return render_transparent_ui(orig_im, entry)

    bx0, by0, bx1, by1 = bb
    bw = bx1 - bx0 + 1
    bh = by1 - by0 + 1

    # Use tighter vertical inset on short flat tabs (<= 32px) so top/bottom JP pixels never poke out!
    inner_x0 = bx0 + 6
    inner_x1 = bx1 - 6
    inner_y0 = by0 + (2 if bh <= 28 else 4)
    inner_y1 = by1 - (2 if bh <= 28 else 5)
    if entry["fid"] in (793, 790) or (bh <= 24 and bw >= 48):
        inner_x0 = bx0 + 4
        inner_x1 = bx1 - 4
        inner_y0 = by0 + 2
        inner_y1 = by1 - 2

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


def render_strip_overlay(orig_im: Image.Image, payload: dict) -> Image.Image:
    """Apply declarative erase strips and fitted labels from ui_jpfl.json['strip_overlay']."""
    spec = payload["strip_overlay"]
    arr_b = np.asarray(orig_im).copy()
    for op_spec in spec.get("erases", []):
        x0, y0, x1, y1 = op_spec["rect"]
        mode = op_spec["mode"]
        if mode == "col":
            col = arr_b[y0:y1, op_spec["src_x"], :].copy()
            arr_b[y0:y1, x0:x1, :] = col[:, None, :]
        elif mode == "col_opaque":
            col = arr_b[y0:y1, op_spec["src_x"], :3].copy()
            roi = arr_b[y0:y1, x0:x1]
            op = roi[:, :, 3] > op_spec["alpha_gt"]
            roi[op, :3] = np.broadcast_to(col[:, None, :], roi.shape[:2] + (3,))[op]
            arr_b[y0:y1, x0:x1] = roi
        elif mode == "median_opaque":
            sx0, sx1 = op_spec["src_x_range"]
            col = np.median(arr_b[y0:y1, sx0:sx1, :3], axis=1).astype(np.uint8)
            roi = arr_b[y0:y1, x0:x1]
            op = roi[:, :, 3] > op_spec["alpha_gt"]
            roi[op, :3] = np.broadcast_to(col[:, None, :], roi.shape[:2] + (3,))[op]
            arr_b[y0:y1, x0:x1] = roi
        elif mode == "zero":
            arr_b[y0:y1, x0:x1, :] = 0
        elif mode == "lerp_rgb":
            c_l = arr_b[y0:y1, x0, :3].astype(np.float32)
            c_r = arr_b[y0:y1, x1, :3].astype(np.float32)
            t = np.linspace(0.0, 1.0, x1 - x0, dtype=np.float32)[None, :, None]
            arr_b[y0:y1, x0:x1, :3] = np.clip(c_l[:, None, :] * (1.0 - t) + c_r[:, None, :] * t, 0, 255).astype(np.uint8)
        elif mode == "lerp_rgba":
            c_l = arr_b[y0:y1, x0, :].astype(np.float32)
            c_r = arr_b[y0:y1, x1, :].astype(np.float32)
            t = np.linspace(0.0, 1.0, x1 - x0, dtype=np.float32)[None, :, None]
            arr_b[y0:y1, x0:x1, :] = np.clip(np.rint(c_l[:, None, :] * (1.0 - t) + c_r[:, None, :] * t), 0, 255).astype(np.uint8)
        elif mode == "solid":
            r, g, b, a = op_spec["rgba"]
            arr_b[y0:y1, x0:x1, :3] = (r, g, b)
            arr_b[y0:y1, x0:x1, 3] = a
        else:
            raise ValueError(f"Unknown strip_overlay erase mode: {mode!r}")

    new_im = Image.fromarray(arr_b, mode="RGBA")
    labels = spec.get("labels", [])
    if not labels:
        return new_im

    en_lines = payload["en"].split("\n")
    draw = ImageDraw.Draw(new_im)
    for lbl in labels:
        txt = lbl["text"]
        if txt == "$LINE0":
            txt = en_lines[0]
        elif txt == "$LINE1":
            txt = en_lines[1] if len(en_lines) > 1 else ""
        if not txt:
            continue
        sw = lbl.get("stroke_w", 0)
        font_path = FONT_COND if lbl.get("font") == "condensed" else FONT_BOLD
        f_l, bb_l = fit_font(
            txt, font_path, lbl["max_w"], lbl["max_h"],
            start_size=lbl["start_size"], min_size=lbl["min_size"], stroke_w=sw,
        )
        tw = bb_l[2] - bb_l[0]
        th = bb_l[3] - bb_l[1]
        align = lbl["align"]
        if align == "left":
            lx = lbl["x"] - bb_l[0]
        elif align == "center":
            lx = lbl["x"] - tw // 2 - bb_l[0]
        elif align == "center_box":
            lx = lbl["box_x0"] + (lbl["box_w"] - tw) // 2 - bb_l[0]
        elif align == "right":
            lx = lbl["x"] - tw - bb_l[0]
        else:
            raise ValueError(f"Unknown strip_overlay label align: {align!r}")
        ly = lbl["cy"] - th // 2 - bb_l[1]
        if "shadow_offset" in lbl:
            dx, dy = lbl["shadow_offset"]
            draw.text((lx + dx, ly + dy), txt, font=f_l, fill=tuple(lbl["shadow_fill"]))
        if sw > 0:
            draw.text((lx, ly), txt, font=f_l, fill=tuple(lbl["fill"]), stroke_width=sw, stroke_fill=tuple(lbl["stroke_fill"]))
        else:
            draw.text((lx, ly), txt, font=f_l, fill=tuple(lbl["fill"]))
    return new_im


def render_j448_bar(orig_im: Image.Image, payload: dict) -> Image.Image:
    """Preserve metallic frame & Square button icon on J448[3] while replacing orange JP text."""
    arr_b = np.asarray(orig_im).copy()
    clean_col = arr_b[5:29, 32, :3]
    roi = arr_b[5:29, 34:188]
    op = roi[:, :, 3] > 100
    roi[op, :3] = np.broadcast_to(clean_col[:, None, :], roi.shape[:2] + (3,))[op]
    arr_b[5:29, 34:188] = roi
    edge = arr_b[5:29, 188:192]
    er, eb = edge[:, :, 0].astype(int), edge[:, :, 2].astype(int)
    bad_e = (edge[:, :, 3] > 100) & (er > eb + 25)
    edge[bad_e, :3] = np.broadcast_to(clean_col[:, None, :], edge.shape[:2] + (3,))[bad_e]
    arr_b[5:29, 188:192] = edge
    new_im = Image.fromarray(arr_b, mode="RGBA")
    d_b = ImageDraw.Draw(new_im)
    f_b, bb_b = fit_font(payload["en"], FONT_BOLD, 148, 18, start_size=15, min_size=9, stroke_w=1)
    d_b.text(
        (36 + (148 - (bb_b[2] - bb_b[0])) // 2 - bb_b[0], 15 - (bb_b[3] - bb_b[1]) // 2 - bb_b[1]),
        payload["en"], font=f_b, fill=(255, 220, 75, 255), stroke_width=1, stroke_fill=(45, 18, 0, 255),
    )
    return new_im


def render_j1614_subtitle(orig_im: Image.Image) -> Image.Image:
    """Two-line Leader Select yellow mode title (256x64) inside orig vis=(0,0,158,39)."""
    lines = ["Form the", "Strongest Team!"]
    f_b, bboxes, total_h = fit_multiline_font(lines, FONT_BOLD, 154, 36, start_size=17, min_size=10, line_gap=1, stroke_w=1)
    new_im = Image.new("RGBA", orig_im.size, (0, 0, 0, 0))
    d_b = ImageDraw.Draw(new_im)
    cur_y = max(1, (38 - total_h) // 2)
    for ln, lbb in zip(lines, bboxes):
        lh = lbb[3] - lbb[1]
        d_b.text((1 - lbb[0], cur_y - lbb[1]), ln, font=f_b, fill=(255, 220, 72, 255), stroke_width=1, stroke_fill=(35, 20, 0, 235))
        cur_y += lh + 1
    return new_im


def render_j2287_profile_labels(orig_im: Image.Image, payload: dict) -> Image.Image:
    """Render 11 cyan Profile field labels aligned to detected original Y-rows inside x=0..86."""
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
    return new_im


def render_vertical_tab(orig_im: Image.Image, payload: dict) -> Image.Image:
    """Render vertical Status side-tab label rotated 90 deg CW to match original span."""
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
    return new_im


def render_jpfl_entry(orig_im: Image.Image, payload: dict) -> Image.Image:
    key = (payload["fid"], payload["sub"])
    if key in {(1614, 2), (1614, 3), (1614, 6), (1614, 7), (2198, 3), (2198, 4), (2198, 7), (2198, 8)}:
        return render_week_bar_sprite(orig_im, payload)
    if "strip_overlay" in payload:
        return render_strip_overlay(orig_im, payload)
    if key == (448, 3) and orig_im.size == (256, 32):
        return render_j448_bar(orig_im, payload)
    if key == (1614, 8):
        return render_j1614_subtitle(orig_im)
    if key == (2287, 10):
        return render_j2287_profile_labels(orig_im, payload)
    if key in {(2281, 19), (2286, 21), (2289, 19)}:
        return render_vertical_tab(orig_im, payload)
    if payload["fid"] == 2070 and payload["sub"] in range(8, 15):
        return render_naming_curved_tab(orig_im, payload)
    if payload["fid"] == 790 and payload["sub"] in (12, 13, 14):
        return render_gradient_pill_button(orig_im, payload, 3, 3, 2, 1, start_size=14)
    if key == (791, 8):
        return render_gradient_pill_button(orig_im, payload, 4, 4, 3, 3, start_size=15)
    if key == (1482, 22):
        return render_gradient_pill_button(orig_im, payload, 4, 4, 3, 4, start_size=14, flatten_alpha=True)
    kind = payload.get("kind", "transparent_text")
    if kind in ("button", "tab", "badge", "bar_overlay"):
        return render_button_ui(orig_im, payload)
    return render_transparent_ui(orig_im, payload)


def render_txdt_entry(
    orig_im: Image.Image,
    fid: int,
    sub_idx: int,
    style: str,
    payload: object,
    rev_moves: list,
    rev_chars: list,
    rev_profiles: list,
    rev_ui_txdt: list,
    rev_fixes: list,
    t855_templates: Optional[Dict[str, Image.Image]] = None,
) -> Image.Image:
    if style == "move":
        new_im = render_move_glow(orig_im, payload)
        if len(rev_moves) < 20:
            rev_moves.append((f"fid={fid} {payload}", orig_im, new_im))
    elif style == "profile":
        new_im = render_profile_card(orig_im, payload)
        if len(rev_profiles) < 6:
            rev_profiles.append((f"fid={fid}", orig_im, new_im))
    elif style == "teal":
        if fid == 949:
            new_im = render_teal_nameplate(orig_im, payload, cx_override=55, max_w_override=112)
        else:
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
        if fid == 855 and t855_templates is not None:
            new_im = render_t855_hub_button(t855_templates, payload)
        else:
            new_im = render_txdt_ui_entry(orig_im, payload)
        if len(rev_ui_txdt) < 28 and fid in (
            733, 793, 851, 854, 855, 951, 952, 1134, 1359, 1536, 1696,
            2061, 2145, 2168, 2169, 2278, 2383, 2388, 2679, 2691, 2707, 2712, 2715,
        ):
            o_disp = orig_im.crop((0, 400, 640, 448)) if (fid == 1134 and sub_idx in (0, 2, 3)) else orig_im
            n_disp = new_im.crop((0, 400, 640, 448)) if (fid == 1134 and sub_idx in (0, 2, 3)) else new_im
            if sub_idx == 0 or (fid == 2145 and sub_idx == 33) or (fid == 1134 and sub_idx == 2):
                rev_ui_txdt.append((f"T{fid}[{sub_idx}] {kind}", o_disp, n_disp))
        if (fid == 2145 and sub_idx in (31, 33, 34, 36)) or (fid == 2388 and sub_idx in (0, 4)) or (fid == 2679 and sub_idx in (0, 1, 2)):
            rev_fixes.append((f"T{fid}[{sub_idx}]", orig_im, new_im))
    else:
        raise ValueError(style)
    return new_im


def build_jobs(gfx_dir: str) -> Tuple[Dict[int, List[Tuple[int, str, object]]], Dict[int, List[Tuple[int, str, object]]]]:
    moves = json.load(open(os.path.join(gfx_dir, "moves.json"), encoding="utf-8"))
    profiles = json.load(open(os.path.join(gfx_dir, "profiles.json"), encoding="utf-8"))
    chars = json.load(open(os.path.join(gfx_dir, "characters.json"), encoding="utf-8"))
    ui_txdt = json.load(open(os.path.join(gfx_dir, "ui_txdt.json"), encoding="utf-8"))
    ui_jpfl = json.load(open(os.path.join(gfx_dir, "ui_jpfl.json"), encoding="utf-8"))

    txdt_jobs: Dict[int, List[Tuple[int, str, object]]] = defaultdict(list)
    jpfl_jobs: Dict[int, List[Tuple[int, str, object]]] = defaultdict(list)

    for fid_s, v in moves.items():
        if not v.get("skip"):
            txdt_jobs[int(fid_s)].append((0, "move", v["en"]))
    for fid_s, v in profiles.items():
        txdt_jobs[int(fid_s)].append((0, "profile", v["lines"]))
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
    for e in ui_txdt:
        if e["fid"] == 954 and e["sub"] == 0:
            continue
        txdt_jobs[e["fid"]].append((e["sub"], "ui", e))
    for e in ui_jpfl:
        jpfl_jobs[e["fid"]].append((e["sub"], "ui", e))

    return txdt_jobs, jpfl_jobs


def swap_dir_atomically(tmp_dir: str, dst_dir: str) -> None:
    """Promote rendered tmp_dir into dst_dir, rolling back dst_dir if promotion fails."""
    old_dir = dst_dir + ".old"
    if os.path.exists(old_dir):
        shutil.rmtree(old_dir)
    moved_old = False
    try:
        if os.path.exists(dst_dir):
            os.replace(dst_dir, old_dir)
            moved_old = True
        os.replace(tmp_dir, dst_dir)
    except Exception:
        if moved_old and os.path.exists(old_dir) and not os.path.exists(dst_dir):
            os.replace(old_dir, dst_dir)
        raise
    if moved_old and os.path.exists(old_dir):
        shutil.rmtree(old_dir)


def main():
    ap = argparse.ArgumentParser(description="Render translated TXDT/JPFL graphics atomically into translation/gfx_patched/.")
    ap.add_argument("--orig-iso", default=common.ORIG_ISO, help="Path to original Japanese v2.01 ISO")
    args = ap.parse_args()
    orig_iso = os.path.abspath(args.orig_iso)
    common.check(os.path.isfile(orig_iso), f"Missing original ISO: {orig_iso}", FileNotFoundError)

    tmp_dir = PATCHED_DIR + ".tmp"
    if os.path.exists(tmp_dir):
        shutil.rmtree(tmp_dir)
    os.makedirs(tmp_dir, exist_ok=True)
    os.makedirs(REVIEW_DIR, exist_ok=True)

    txdt_jobs, jpfl_jobs = build_jobs(GFX_DIR)
    fingerprint = common.compute_gfx_inputs_fingerprint(GFX_DIR)

    entries = common.get_iso_entries(orig_iso)
    pb_base = entries["/PROJECT.BIN;1"]["lba"] * common.SECTOR_SIZE

    rev_moves, rev_chars, rev_profiles, rev_ui_txdt, rev_ui_jpfl, rev_fixes = [], [], [], [], [], []
    txdt_patched_files = 0
    jpfl_patched_files = 0
    total_rendered = 0
    orig_total_bytes = 0
    new_total_bytes = 0

    try:
        with open(orig_iso, "rb") as f:
            f.seek(pb_base)
            pb = common.parse_project_bin(f.read(common.PB_DATA_START))
            order = dict(pb["order_pairs"])

            for fid in sorted(txdt_jobs.keys()):
                f.seek(pb_base + common.PB_DATA_START + order[fid] * common.SECTOR_SIZE)
                raw = f.read(pb["recs"][fid][6])
                parsed = gfx_codec.parse_txdt(raw)
                t855_templates = build_t855_clean_templates(parsed) if fid == 855 else None
                repl = {}
                for sub_idx, style, payload in txdt_jobs[fid]:
                    s = parsed["subs"][sub_idx]
                    orig_im, _ = gfx_codec.decode_ps2_tex(s["p_raw"], s["c_raw"], s["w"], s["h"])
                    repl[sub_idx] = render_txdt_entry(
                        orig_im, fid, sub_idx, style, payload,
                        rev_moves, rev_chars, rev_profiles, rev_ui_txdt, rev_fixes,
                        t855_templates=t855_templates,
                    )
                    total_rendered += 1
                rebuilt = gfx_codec.rebuild_txdt(parsed, repl)
                orig_total_bytes += len(raw)
                new_total_bytes += len(rebuilt)
                with open(os.path.join(tmp_dir, f"TXDT_{fid}.bin"), "wb") as out_f:
                    out_f.write(rebuilt)
                txdt_patched_files += 1

            for fid in sorted(jpfl_jobs.keys()):
                f.seek(pb_base + common.PB_DATA_START + order[fid] * common.SECTOR_SIZE)
                raw = f.read(pb["recs"][fid][6])
                parsed = gfx_codec.parse_jpfl(raw)
                repl = {}
                for sub_idx, _, payload in jpfl_jobs[fid]:
                    s = parsed["subs"][sub_idx]
                    orig_im, _ = gfx_codec.decode_ps2_tex(s["p_raw"], s["c_raw"], s["w"], s["h"])
                    new_im = render_jpfl_entry(orig_im, payload)
                    kind = payload.get("kind", "transparent_text")
                    if len(rev_ui_jpfl) < 28:
                        rev_ui_jpfl.append((f"J{fid}[{sub_idx}] {kind}", orig_im, new_im))
                    if (fid == 448 and sub_idx == 3) or (fid == 792 and sub_idx == 8) or (fid == 456 and sub_idx in (11, 12, 13, 14)):
                        o_fx = orig_im.crop((0, 0, orig_im.width, 300)) if fid == 456 else orig_im
                        n_fx = new_im.crop((0, 0, new_im.width, 300)) if fid == 456 else new_im
                        rev_fixes.append((f"J{fid}[{sub_idx}]", o_fx, n_fx))
                    repl[sub_idx] = new_im
                    total_rendered += 1

                # Expand Name Entry input bar (14 boxes @ 22 px pitch) and selection cursor (20x41)
                if fid == 2070:
                    s3 = parsed["subs"][3]
                    im3, _ = gfx_codec.decode_ps2_tex(s3["p_raw"], s3["c_raw"], s3["w"], s3["h"])
                    repl[3] = render_j2070_name_cursor(im3)
                    s19 = parsed["subs"][19]
                    im19, _ = gfx_codec.decode_ps2_tex(s19["p_raw"], s19["c_raw"], s19["w"], s19["h"])
                    repl[19] = render_j2070_name_bar(im19)
                    total_rendered += 2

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
                if fid == 790:
                    rb = bytearray(rebuilt)
                    tx_off = 0x1584C + (len(rb) - len(raw))
                    orig_tx = struct.unpack_from("<f", rb, tx_off)[0]
                    common.check(
                        orig_tx == -47.25,
                        f"Unexpected JPFL_790 School matrix tx @ 0x{tx_off:X}: {orig_tx} != -47.25",
                    )
                    struct.pack_into("<f", rb, tx_off, -54.0)
                    rebuilt = bytes(rb)
                orig_total_bytes += len(raw)
                new_total_bytes += len(rebuilt)
                with open(os.path.join(tmp_dir, f"JPFL_{fid}.bin"), "wb") as out_f:
                    out_f.write(rebuilt)
                jpfl_patched_files += 1

        render_manifest = {
            **fingerprint,
            "rendered_at_utc": datetime.datetime.now(datetime.timezone.utc).isoformat(),
            "txdt_files": txdt_patched_files,
            "jpfl_files": jpfl_patched_files,
            "textures_rendered": total_rendered,
        }
        with open(os.path.join(tmp_dir, common.RENDER_MANIFEST_NAME), "w", encoding="utf-8") as mf:
            json.dump(render_manifest, mf, indent=2)

        swap_dir_atomically(tmp_dir, PATCHED_DIR)
    except Exception:
        if os.path.exists(tmp_dir):
            shutil.rmtree(tmp_dir)
        raise

    # Save before/after visual review sheets
    save_ba_sheet(rev_moves, os.path.join(REVIEW_DIR, "review_moves.png"), cols=1, max_cell_w=256, max_cell_h=34)
    save_ba_sheet(rev_chars, os.path.join(REVIEW_DIR, "review_chars.png"), cols=1, max_cell_w=260, max_cell_h=66)
    save_ba_sheet(rev_profiles, os.path.join(REVIEW_DIR, "review_profiles.png"), cols=1, max_cell_w=256, max_cell_h=256)
    save_ba_sheet(rev_ui_txdt, os.path.join(REVIEW_DIR, "review_ui_txdt.png"), cols=1, max_cell_w=300, max_cell_h=72)
    save_ba_sheet(rev_ui_jpfl, os.path.join(REVIEW_DIR, "review_ui_jpfl.png"), cols=1, max_cell_w=300, max_cell_h=68)
    save_ba_sheet(rev_fixes, os.path.join(REVIEW_DIR, "review_fixes.png"), cols=1, max_cell_w=480, max_cell_h=120)

    delta_mb = (new_total_bytes - orig_total_bytes) / (1024 * 1024)
    print(f"[GFX-RENDER] Rendered {total_rendered} textures across {txdt_patched_files} TXDT + {jpfl_patched_files} JPFL files!")
    print(f"  Size: {orig_total_bytes / 1024 / 1024:.2f} MB -> {new_total_bytes / 1024 / 1024:.2f} MB (delta {delta_mb:+.2f} MB)")
    print(f"  Input fingerprint: {fingerprint['combined_sha256'][:16]}...")
    print(f"  Review sheets saved to {REVIEW_DIR}")


if __name__ == "__main__":
    main()
