import json
import os
import struct
import sys

from PIL import Image, ImageDraw

_HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, _HERE)
sys.path.insert(0, os.path.dirname(_HERE))
import common
import gfx_codec

SHEETS_DIR = os.path.join(common.WORK_DIR, "gfx_sheets")
os.makedirs(SHEETS_DIR, exist_ok=True)

UI_TXDT_FIDS = [
    733, 793, 851, 854, 855, 951, 952, 954, 1134, 1359,
    1480, 1481, 1536, 1556, 1696, 1714, 2061, 2072, 2145, 2159,
    2168, 2169, 2278, 2350, 2383, 2385, 2388, 2679, 2691, 2707,
    2712, 2715,
]


def save_grid(items, path, cols, cell_w, cell_h, bg=(26, 30, 38, 255), scale_up=False):
    if not items:
        return
    rows = (len(items) + cols - 1) // cols
    sheet = Image.new("RGBA", (cols * cell_w, rows * cell_h), bg)
    draw = ImageDraw.Draw(sheet)
    lbl_h = 16
    max_w = cell_w - 8
    max_h = cell_h - lbl_h - 4
    for i, (label, im) in enumerate(items):
        cx = (i % cols) * cell_w
        cy = (i // cols) * cell_h
        # Draw subtle cell border
        draw.rectangle([cx + 1, cy + 1, cx + cell_w - 2, cy + cell_h - 2], outline=(55, 62, 76, 255))
        disp = im.copy()
        if disp.width > max_w or disp.height > max_h:
            disp.thumbnail((max_w, max_h), Image.LANCZOS)
        elif scale_up and disp.width * 2 <= max_w and disp.height * 2 <= max_h:
            disp = disp.resize((disp.width * 2, disp.height * 2), Image.NEAREST)
        sheet.paste(disp, (cx + 4, cy + lbl_h), disp)
        draw.text((cx + 4, cy + 2), label, fill=(255, 235, 110, 255))
    sheet.save(path)


def main():
    entries = common.get_iso_entries(common.ORIG_ISO)
    pb_base = entries["/PROJECT.BIN;1"]["lba"] * common.SECTOR_SIZE

    with open(common.ORIG_ISO, "rb") as f:
        f.seek(pb_base)
        pb = common.parse_project_bin(f.read(common.PB_DATA_START))
        order = dict(pb["order_pairs"])

        def read_fid(fid):
            f.seek(pb_base + common.PB_DATA_START + order[fid] * common.SECTOR_SIZE)
            return f.read(pb["recs"][fid][6])

        def decode_txdt_all(fid):
            d = read_fid(fid)
            p = gfx_codec.parse_txdt(d)
            out = []
            for s in p["subs"]:
                im, _ = gfx_codec.decode_ps2_tex(s["p_raw"], s["c_raw"], s["w"], s["h"])
                out.append((s["index"], s["w"], s["h"], im))
            return out

        def decode_jpfl_all(fid):
            d = read_fid(fid)
            p = gfx_codec.parse_jpfl(d)
            out = []
            for s in p["subs"]:
                im, _ = gfx_codec.decode_ps2_tex(s["p_raw"], s["c_raw"], s["w"], s["h"])
                out.append((s["index"], s["w"], s["h"], im))
            return out

        # 1. Moves & Abilities (331 files) at full 256x32 native res
        move_fids = sorted(
            [fid for fid in range(1615, 1695) if fid in order]
            + [fid for fid in range(1825, 2060) if fid in order]
            + [fid for fid in range(2725, 2741) if fid in order]
            + ([2706] if 2706 in order else [])
        )
        # Verify all are TXDT
        move_items = []
        for fid in move_fids:
            d = read_fid(fid)
            if d[:4] == b"TXDT":
                p = gfx_codec.parse_txdt(d)
                s = p["subs"][0]
                im, _ = gfx_codec.decode_ps2_tex(s["p_raw"], s["c_raw"], s["w"], s["h"])
                move_items.append((f"fid={fid} ({s['w']}x{s['h']})", im))
        print(f"[CAT] Moves/Abilities: {len(move_items)} textures")
        per = 40
        for i in range(0, len(move_items), per):
            save_grid(move_items[i:i + per], os.path.join(SHEETS_DIR, f"moves_{i // per:02d}.png"), 2, 268, 54)

        # 2. Character Profile Cards (57 files, 256x256 full res)
        prof_fids = [fid for fid in range(2292, 2349) if fid in order]
        prof_items = []
        for fid in prof_fids:
            _, w, h, im = decode_txdt_all(fid)[0]
            prof_items.append((f"fid={fid}", im))
        print(f"[CAT] Profiles: {len(prof_items)} textures")
        per = 8
        for i in range(0, len(prof_items), per):
            save_grid(prof_items[i:i + per], os.path.join(SHEETS_DIR, f"profiles_{i // per:02d}.png"), 2, 268, 280)

        # 3. Character Identity Verification Sheets (57 chars across all groups)
        f856 = list(range(856, 909)) + list(range(2237, 2241))
        items_856 = [(f"{fid}", decode_txdt_all(fid)[0][3]) for fid in f856 if fid in order]
        save_grid(items_856, os.path.join(SHEETS_DIR, "char_names_856.png"), 4, 140, 54)

        # 949 (53 subs) + 2274 (53 subs) — verify exact 53 indices
        subs_949 = decode_txdt_all(949)
        save_grid([(f"949[{si}]", im) for si, w, h, im in subs_949], os.path.join(SHEETS_DIR, "char_names_949.png"), 4, 140, 54)
        subs_2274 = decode_txdt_all(2274)
        save_grid([(f"2274[{si}]", im) for si, w, h, im in subs_2274], os.path.join(SHEETS_DIR, "char_names_2274.png"), 4, 140, 54)

        f975 = list(range(975, 1028)) + list(range(2241, 2245))
        items_975 = [(f"{fid}", decode_txdt_all(fid)[0][3]) for fid in f975 if fid in order]
        save_grid(items_975, os.path.join(SHEETS_DIR, "char_school_975.png"), 4, 264, 84)

        f1557 = list(range(1557, 1610)) + list(range(2245, 2249))
        items_1557 = [(f"{fid}", decode_txdt_all(fid)[0][3]) for fid in f1557 if fid in order]
        save_grid(items_1557, os.path.join(SHEETS_DIR, "char_gold_1557.png"), 4, 140, 84)

        f1234 = list(range(1234, 1287)) + list(range(2249, 2253))
        items_1234 = [(f"{fid}", decode_txdt_all(fid)[0][3].crop((0, 0, 256, 32))) for fid in f1234 if fid in order]
        save_grid(items_1234, os.path.join(SHEETS_DIR, "char_eyebar_1234.png"), 3, 264, 54)
        print(f"[CAT] Char sheets saved: 856={len(items_856)}, 949={len(subs_949)}, 2274={len(subs_2274)}, 975={len(items_975)}, 1557={len(items_1557)}, 1234={len(items_1234)}")

        # 4. UI TXDT packs (all sub-textures)
        ui_items = []
        for fid in UI_TXDT_FIDS:
            if fid not in order:
                continue
            for si, w, h, im in decode_txdt_all(fid):
                ui_items.append((f"{fid}[{si}] {w}x{h}", im))
        print(f"[CAT] UI TXDT sub-textures: {len(ui_items)}")
        per = 32
        for i in range(0, len(ui_items), per):
            save_grid(ui_items[i:i + per], os.path.join(SHEETS_DIR, f"ui_txdt_{i // per:02d}.png"), 4, 280, 100)

        # 5. ALL 76 JPFL files (all 757 sub-textures — zero missed!)
        jpfl_fids = []
        for fid, sec in pb["order_pairs"]:
            f.seek(pb_base + common.PB_DATA_START + sec * common.SECTOR_SIZE)
            if f.read(4) == b"JPFL":
                jpfl_fids.append(fid)
        jpfl_fids.sort()
        jpfl_items = []
        for fid in jpfl_fids:
            for si, w, h, im in decode_jpfl_all(fid):
                jpfl_items.append((f"J{fid}[{si}] {w}x{h}", im))
        print(f"[CAT] JPFL sub-textures: {len(jpfl_items)} across {len(jpfl_fids)} files")
        per = 48
        for i in range(0, len(jpfl_items), per):
            save_grid(jpfl_items[i:i + per], os.path.join(SHEETS_DIR, f"jpfl_{i // per:02d}.png"), 4, 300, 92)

    # List all generated sheets
    sheets = sorted(os.listdir(SHEETS_DIR))
    print(f"[CAT] Generated {len(sheets)} sheets in {SHEETS_DIR}")
    meta = {
        "move_fids": move_fids,
        "prof_fids": prof_fids,
        "char_856": f856,
        "char_975": f975,
        "char_1557": f1557,
        "char_1234": f1234,
        "ui_txdt_fids": UI_TXDT_FIDS,
        "jpfl_fids": jpfl_fids,
        "sheets": sheets,
    }
    os.makedirs(os.path.join(common.TRANS_DIR, "gfx"), exist_ok=True)
    with open(os.path.join(common.TRANS_DIR, "gfx", "_catalog_meta.json"), "w", encoding="utf-8") as f:
        json.dump(meta, f, indent=2)


if __name__ == "__main__":
    main()
