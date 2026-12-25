import json
import os
import sys

_HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, _HERE)
sys.path.insert(0, os.path.dirname(_HERE))
import common
from translate_ksts import (
    JP_CHAR_RE,
    KSTS_LONG_PATH,
    KSTS_OUT_PATH,
    KSTS_UNIQUE_PATH,
    postprocess_en,
    preprocess_jp,
    save_atomic,
)

NUM_CHUNKS = 11


def main():
    elf_bin = common.read_iso_file(common.ORIG_ISO, "/SLPM_656.80;1")
    tables = common.load_glyph_tables(elf_bin)

    with open(KSTS_UNIQUE_PATH, encoding="utf-8") as f:
        uniques = json.load(f)
    uniq_by_id = {u["id"]: u for u in uniques}

    with open(KSTS_OUT_PATH, encoding="utf-8") as f:
        translations = json.load(f)

    merged_new = 0
    for c in range(NUM_CHUNKS):
        out_path = os.path.join(common.TRANS_DIR, f"rem_out_{c:02d}.json")
        if not os.path.exists(out_path):
            raise FileNotFoundError(f"Missing chunk output: {out_path}")
        with open(out_path, encoding="utf-8") as f:
            chunk = json.load(f)
        for uid, raw_en in chunk.items():
            if uid not in uniq_by_id:
                raise ValueError(f"Unknown UID {uid} in {out_path}")
            _, tm = preprocess_jp(uniq_by_id[uid]["orig_jp"])
            en = postprocess_en(str(raw_en), tm, tables)
            translations[uid] = en
            merged_new += 1

    print(f"[MERGE] Merged {merged_new} translated lines from {NUM_CHUNKS} chunk files.")

    # Strict audit across all 24,917 unique entries
    missing = [u["id"] for u in uniques if u["id"] not in translations]
    empty = [k for k, v in translations.items() if not v.strip()]
    delim = [k for k, v in translations.items() if "[[" in v or "]]" in v or "ZXQ" in v.upper()]
    leftover_jp = [
        (u["id"], u["orig_jp"], translations[u["id"]])
        for u in uniques
        if u["id"] in translations and JP_CHAR_RE.search(translations[u["id"]])
    ]
    long_lines = []
    for u in uniques:
        if u["id"] in translations:
            en = translations[u["id"]]
            nl = en.count("\n") + 1
            if nl > 4:
                long_lines.append({
                    "id": u["id"],
                    "lines": nl,
                    "orig_lines": u["orig_line_count"],
                    "en": en,
                    "orig_jp": u["orig_jp"],
                })

    print(f"  Total: {len(translations)}/{len(uniques)}")
    print(f"  Missing: {len(missing)} {missing[:10] if missing else ''}")
    print(f"  Empty: {len(empty)} {empty[:10] if empty else ''}")
    print(f"  Delim/sentinel leaks: {len(delim)} {delim[:10] if delim else ''}")
    print(f"  Leftover JP: {len(leftover_jp)}")
    for row in leftover_jp[:10]:
        print("   LEFTOVER:", row)
    print(f"  Lines wrapping >4 lines: {len(long_lines)}")

    assert not missing, f"Missing {len(missing)} lines!"
    assert not empty, f"Found {len(empty)} empty lines!"
    assert not delim, f"Found {len(delim)} delimiter leaks!"
    assert not leftover_jp, f"Found {len(leftover_jp)} leftover JP lines!"

    save_atomic(KSTS_OUT_PATH, translations)
    with open(KSTS_LONG_PATH, "w", encoding="utf-8") as f:
        json.dump(long_lines, f, ensure_ascii=False, indent=2)
    print(f"[MERGE] Saved verified {KSTS_OUT_PATH} ({len(translations)}/{len(uniques)}).")

    # Cleanup temporary chunk files
    removed = 0
    for c in range(NUM_CHUNKS):
        for prefix in ("rem_in_", "rem_out_"):
            p = os.path.join(common.TRANS_DIR, f"{prefix}{c:02d}.json")
            if os.path.exists(p):
                os.remove(p)
                removed += 1
    print(f"[MERGE] Removed {removed} temporary chunk files.")


if __name__ == "__main__":
    main()
