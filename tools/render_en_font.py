"""Render all 94 printable ASCII glyphs (0x21..0x7E) into SLPM_656.80 20x20 4bpp format.

Outputs:
  - translation/en_font_glyphs.json (deterministic compressed glyph data + metadata)
  - Optional zoomed contact sheet PNG (--sheet) for visual QA
"""
import argparse
import json
import os
import struct
import sys
from typing import Tuple

from PIL import Image, ImageDraw, ImageFont

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import common

DEFAULT_FONT_CANDIDATES = ["seguisb.ttf", "arial.ttf", "DejaVuSans.ttf"]
CELL = 20
BASELINE_Y = 16
MAX_GLYPH_W = 18
BASE_SIZE = 18
MIN_SIZE = 12
GAMMA = 0.85


def _render_char_20x20(ch: str, font_path: str, base_size: int = BASE_SIZE) -> Tuple[bytes, Tuple[int, int], int]:
    """Render a single ASCII character centered in a 20x20 cell, baseline aligned to BASELINE_Y."""
    size = base_size
    while size >= MIN_SIZE:
        font = ImageFont.truetype(font_path, size)
        h_bbox = font.getbbox("H")
        baseline_offset = h_bbox[3]  # distance from draw origin y=0 to bottom of 'H'
        bbox = font.getbbox(ch)
        if bbox is None:
            raise ValueError(f"Empty bbox for {ch!r}")
        gw = bbox[2] - bbox[0]
        if gw <= MAX_GLYPH_W or size == MIN_SIZE:
            # Render onto a slightly taller canvas first so we can verify descender/ascender bounds
            img = Image.new("L", (CELL, CELL), 0)
            draw = ImageDraw.Draw(img)
            # Horizontally center glyph ink box inside 20px cell
            draw_x = (CELL - gw) // 2 - bbox[0]
            # Align font's 'H' bottom to BASELINE_Y
            draw_y = BASELINE_Y - baseline_offset
            # Shift vertically only if glyph ink clips top (<0) or bottom (>CELL)
            ink_top = draw_y + bbox[1]
            ink_bot = draw_y + bbox[3]
            if ink_bot > CELL:
                draw_y -= ink_bot - CELL
            if ink_top < 0:
                draw_y -= ink_top
            draw.text((draw_x, draw_y), ch, fill=255, font=font)
            break
        size -= 1

    # Convert grayscale alpha 0..255 -> 4bpp 0..15 with mild gamma boost for crisp PS2 CLUT edges
    bmp = bytearray(200)
    min_x, max_x = CELL, -1
    for y in range(CELL):
        for x in range(CELL):
            a = img.getpixel((x, y))
            if a > 0:
                v = min(15, round(((a / 255.0) ** GAMMA) * 15))
                if v > 0:
                    if x < min_x:
                        min_x = x
                    if x > max_x:
                        max_x = x
                    byte_i = y * 10 + (x >> 1)
                    if x & 1:
                        bmp[byte_i] |= v << 4
                    else:
                        bmp[byte_i] |= v

    common.check(max_x >= min_x, f"Rendered empty glyph for {ch!r}!", ValueError)
    lb = min_x
    w = max(1, max_x - min_x + 1)
    return bytes(bmp), (lb, w), size


def _save_contact_sheet(entries_data, out_path: str) -> None:
    cols = 16
    rows = (len(entries_data) + cols - 1) // cols
    scale = 3
    cell_px = CELL * scale
    pad = 10
    lbl_h = 16
    sheet_w = cols * (cell_px + pad) + pad
    sheet_h = rows * (cell_px + lbl_h + pad) + pad
    sheet = Image.new("RGB", (sheet_w, sheet_h), (28, 32, 48))
    draw = ImageDraw.Draw(sheet)

    for idx, rec in enumerate(entries_data):
        cx = idx % cols
        cy = idx // cols
        x0 = pad + cx * (cell_px + pad)
        y0 = pad + cy * (cell_px + lbl_h + pad)
        bmp = common.decode_font_glyph(bytes.fromhex(rec["enc_hex"]))
        lb, w = rec["new_vwf"]

        # Cell background + baseline guide (row 16) + VWF bounds
        draw.rectangle([x0, y0, x0 + cell_px - 1, y0 + cell_px - 1], fill=(38, 48, 92))
        by = y0 + BASELINE_Y * scale
        draw.line([(x0, by), (x0 + cell_px - 1, by)], fill=(70, 95, 160))
        draw.line([(x0 + lb * scale, y0), (x0 + lb * scale, y0 + cell_px - 1)], fill=(90, 180, 90))
        draw.line([(x0 + (lb + w) * scale, y0), (x0 + (lb + w) * scale, y0 + cell_px - 1)], fill=(200, 100, 90))

        for py in range(CELL):
            for px in range(CELL):
                b = bmp[py * 10 + (px >> 1)]
                v = (b >> 4) if (px & 1) else (b & 0xF)
                if v > 0:
                    c = int(round((v / 15.0) * 255))
                    draw.rectangle(
                        [x0 + px * scale, y0 + py * scale, x0 + (px + 1) * scale - 1, y0 + (py + 1) * scale - 1],
                        fill=(c, c, c),
                    )
        draw.text((x0, y0 + cell_px + 2), f"{rec['char']} {lb},{w}", fill=(220, 225, 240))

    os.makedirs(os.path.dirname(os.path.abspath(out_path)), exist_ok=True)
    sheet.save(out_path)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--font", default=None, help="Explicit TTF font path")
    ap.add_argument("--out", default=os.path.join(common.TRANS_DIR, "en_font_glyphs.json"))
    ap.add_argument("--sheet", default=None, help="Optional contact sheet PNG path")
    args = ap.parse_args()

    font_path = args.font if args.font else common.resolve_font_path(DEFAULT_FONT_CANDIDATES)
    entries = common.get_iso_entries(common.ORIG_ISO)
    elf_key = [k for k in entries if "SLPM" in k][0]
    elf = common.read_iso_file(common.ORIG_ISO, elf_key)
    tables = common.load_glyph_tables(elf)
    a2g = tables["ascii_to_glyph"]

    out_records = []
    total_aligned = 0
    shrunk = []
    for code in range(0x21, 0x7F):
        ch = chr(code)
        gid = a2g[ch]
        orig_tbl_off = struct.unpack_from("<I", elf, common.v2f(common.FONT_GLYPH_TBL_VADDR + gid * 4))[0]
        vwf_foff = common.v2f(common.VWF_TABLE_VADDR + gid * 2)
        orig_vwf = [elf[vwf_foff], elf[vwf_foff + 1]]

        bmp, (lb, w), used_sz = _render_char_20x20(ch, font_path)
        if used_sz != BASE_SIZE:
            shrunk.append((ch, used_sz))
        enc = common.encode_font_glyph(bmp)
        aligned_len = (len(enc) + 3) & ~3
        total_aligned += aligned_len

        out_records.append({
            "char": ch,
            "glyph_id": gid,
            "orig_tbl_off": orig_tbl_off,
            "orig_vwf": orig_vwf,
            "new_vwf": [lb, w],
            "enc_hex": enc.hex(),
        })

    out_obj = {
        "font": os.path.basename(font_path),
        "base_size": BASE_SIZE,
        "baseline_y": BASELINE_Y,
        "gamma": GAMMA,
        "glyphs": out_records,
    }
    with open(args.out, "w", encoding="utf-8", newline="\n") as f:
        json.dump(out_obj, f, ensure_ascii=False, indent=2)
        f.write("\n")

    print(
        f"[EN-FONT] Rendered {len(out_records)} ASCII glyphs from {os.path.basename(font_path)}: "
        f"packed={total_aligned} B (budget={0x2000} B), shrunk={shrunk}"
    )
    if args.sheet:
        _save_contact_sheet(out_records, args.sheet)
        print(f"[EN-FONT] Saved contact sheet -> {args.sheet}")

    # Show key punctuation & sample metrics
    by_ch = {r["char"]: r for r in out_records}
    for ch in (",", ".", "-", "'", '"', ":", ";", "i", "l", "W", "M", "@", "%", "g", "y"):
        r = by_ch[ch]
        print(f"  {ch!r}: gid={r['glyph_id']:3d} orig_vwf={r['orig_vwf']} -> new_vwf={r['new_vwf']} ({len(r['enc_hex'])//2} B)")

    common.check(total_aligned <= 0x2000, f"Font glyph block {total_aligned} B exceeds 8 KB budget (0x2000 B)!")


if __name__ == "__main__":
    main()
