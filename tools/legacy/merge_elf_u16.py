import json
import os
import re
import sys

_HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, _HERE)
sys.path.insert(0, os.path.dirname(_HERE))
import common

SRC_PATH = os.path.join(common.TRANS_DIR, "elf_u16_strings.json")
OUT_PATH = os.path.join(common.TRANS_DIR, "elf_u16_translations.json")
SHARD_DIR = os.path.join(common.WORK_DIR, "elf_u16_shards")
NUM_SHARDS = 10

JP_RE = re.compile(r"[\u3040-\u309F\u30A0-\u30FF\u4E00-\u9FFF]")
COLOR_RE = re.compile(r"\$C:[0-9A-Fa-f]{4}")
G_TAG_RE = re.compile(r"<G:[0-9A-Fa-f]{4}>")
HALF_RE = re.compile(r"\$[Hh]")

LEADER_SKILL_CONCISE_OVERRIDES = {
    "U16_0467": "Matches your player's stat boosts to the active opponent's current boosts.",
    "U16_0400": "Exploits the opponent's weak point to put them at a stamina handicap.",
    "U16_0585": "All normal shots automatically land far away from the opponent.",
    "U16_0523": "Uses match data to raise your player's Technique and Power by 2 stages.",
    "U16_0463": "Firmly yet gently encourages your player, raising stats by 1 stage.",
    "U16_0402": "Special Juice randomly grants Stamina recovery, Spirit Lv. up, or Move Seal.",
    "U16_0550": "Restores Stamina and raises Footwork by 1 stage until match end.",
    "U16_0496": "A rousing slap restores Spirit & Stamina and raises Spirit Lv. by 2.",
    "U16_0568": "In a pinch, raises your team's Spirit Level and lowers the opponent's.",
    "U16_0399": "The leader's grumbling empties opponent Spirit and sets Spirit Lv. to 1.",
    "U16_0413": "Counter-training fully restores Spirit whenever the foe uses a special shot.",
    "U16_0493": "Provocative coaching raises Footwork and Power by 2 stages.",
    "U16_0580": 'Makes all players go "Acrobatic," draining the foe\'s Stamina much faster.',
    "U16_0516": "The Leader's coaching makes the opponent's shots visibly slower.",
}


def main():
    with open(SRC_PATH, encoding="utf-8") as f:
        src = json.load(f)

    merged = {}
    for si in range(NUM_SHARDS):
        op = os.path.join(SHARD_DIR, f"out_{si:02d}.json")
        if not os.path.exists(op):
            raise FileNotFoundError(f"Missing shard output: {op}")
        with open(op, encoding="utf-8") as f:
            chunk = json.load(f)
        for k, v in chunk.items():
            assert k not in merged, f"Duplicate key {k} in out_{si:02d}.json"
            merged[k] = v

    entries = common.get_iso_entries(common.ORIG_ISO)
    orig_elf = common.read_iso_file(common.ORIG_ISO, "/SLPM_656.80;1", entries)
    tables = common.load_glyph_tables(orig_elf)

    missing = []
    empty = []
    jp_left = []
    ctrl_mismatch = []
    enc_err = []
    out_tr = {}
    wrapped_count = 0
    total_pool_bytes = 0

    for rec in src:
        eid = rec["id"]
        jp = rec["jp"]
        if eid not in merged:
            missing.append(eid)
            continue
        raw_en = str(merged[eid])
        if eid in LEADER_SKILL_CONCISE_OVERRIDES:
            raw_en = LEADER_SKILL_CONCISE_OVERRIDES[eid]
        if not raw_en.strip():
            empty.append(eid)
            continue

        # Normalize any accidental raw unicode while preserving $C:XXXX, $H, $h, $$, <G:XXXX>, \n
        en = common.sanitize_text(raw_en, tables)

        # Normalize color token hex uppercase to match source check
        jp_cols = [m.upper() for m in COLOR_RE.findall(jp)]
        en_cols = [m.upper() for m in COLOR_RE.findall(en)]
        if jp_cols != en_cols:
            ctrl_mismatch.append((eid, "color", jp_cols, en_cols, jp[:40], en[:40]))

        jp_gt = [m.upper() for m in G_TAG_RE.findall(jp)]
        en_gt = [m.upper() for m in G_TAG_RE.findall(en)]
        if jp_gt != en_gt:
            ctrl_mismatch.append((eid, "gtag", jp_gt, en_gt, jp[:40], en[:40]))

        jp_hh = HALF_RE.findall(jp)
        en_hh = HALF_RE.findall(en)
        if jp_hh != en_hh:
            ctrl_mismatch.append((eid, "half", jp_hh, en_hh, jp[:40], en[:40]))

        if JP_RE.search(en):
            jp_left.append((eid, jp[:30], en[:40]))

        # Word-wrap descriptions (len(jp) >= 18 without \n, or any line > 262px) at max_px = 262
        try:
            max_line = common.measure_max_line_px(en, tables)
            if (len(jp) >= 18 and "\n" not in jp) or max_line > 262:
                wrapped = common.wrap_vwf(en, tables, max_px=262)
                if wrapped != en:
                    wrapped_count += 1
                    en = wrapped
            gs = common.encode_text_to_glyphs(en, tables, prefer_ascii=True, add_term=True)
            total_pool_bytes += len(gs) * 2
            # Align to 4 bytes just like data pointers prefer
            if (len(gs) * 2) % 4 != 0:
                total_pool_bytes += 2
        except Exception as e:
            enc_err.append((eid, str(e), en[:60]))
            continue

        out_tr[eid] = {"jp": jp, "en": en}

    print(f"[MERGE] src={len(src)}, merged={len(merged)}, wrapped={wrapped_count}, est_pool_bytes={total_pool_bytes} ({total_pool_bytes/1024:.1f} KB)")
    if missing:
        print(f"  MISSING ({len(missing)}): {missing[:20]}")
    if empty:
        print(f"  EMPTY ({len(empty)}): {empty[:20]}")
    if jp_left:
        print(f"  JP_LEFTOVER ({len(jp_left)}): {jp_left[:20]}")
    if ctrl_mismatch:
        print(f"  CTRL_MISMATCH ({len(ctrl_mismatch)}):")
        for cm in ctrl_mismatch[:20]:
            print("   ", cm)
    if enc_err:
        print(f"  ENC_ERR ({len(enc_err)}): {enc_err[:20]}")

    assert not missing and not empty and not jp_left and not enc_err, "Validation failed!"
    assert not ctrl_mismatch, f"Found {len(ctrl_mismatch)} control token mismatches!"
    assert total_pool_bytes <= common.ELF_U16_SEG_MAX_SIZE, f"Pool too large: {total_pool_bytes} > {common.ELF_U16_SEG_MAX_SIZE}"

    with open(OUT_PATH, "w", encoding="utf-8") as f:
        json.dump(out_tr, f, ensure_ascii=False, indent=2)
    print(f"[WRITE] {OUT_PATH}")
    # Print sample Leader Skill check
    for eid in ("U16_0558", "U16_0564"):
        if eid in out_tr:
            print(f"  SAMPLE {eid}: {out_tr[eid]['jp']!r} -> {out_tr[eid]['en']!r}")


if __name__ == "__main__":
    main()
