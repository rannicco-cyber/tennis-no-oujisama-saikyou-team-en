import json
import os
import re
import sys

_HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, _HERE)
sys.path.insert(0, os.path.dirname(_HERE))
import common

KSTS_TR_PATH = os.path.join(common.TRANS_DIR, "ksts_translations.json")
LONG_PATH = os.path.join(common.TRANS_DIR, "ksts_long_lines.json")
JP_RE = re.compile(r"[\u3040-\u309F\u30A0-\u30FF\u4E00-\u9FFF]")


def main():
    entries = common.get_iso_entries(common.ORIG_ISO)
    orig_elf = common.read_iso_file(common.ORIG_ISO, "/SLPM_656.80;1", entries)
    tables = common.load_glyph_tables(orig_elf)

    with open(KSTS_TR_PATH, encoding="utf-8") as f:
        tr = json.load(f)

    new_tr = {}
    long_lines = []
    dist = {}
    changed = 0
    for uid, val in tr.items():
        # Flatten existing wrap newlines into spaces and re-wrap using exact PS2 VWF net advance
        flat = " ".join(ln.strip() for ln in val.split("\n") if ln.strip())
        assert flat, f"Empty translation for {uid}!"
        wrapped = common.wrap_vwf(
            flat,
            tables,
            max_px=375,
            space_w=common.EN_SPACE_ADVANCE_PX,
            track=common.VWF_TRACK_PX,
        )
        assert not JP_RE.search(wrapped), f"JP leftover in {uid}: {wrapped!r}"
        # Verify exact word sequence preserved
        assert wrapped.split() == flat.split(), f"Word mismatch for {uid}"
        new_tr[uid] = wrapped
        if wrapped != val:
            changed += 1
        nl = wrapped.count("\n") + 1
        dist[nl] = dist.get(nl, 0) + 1
        if nl > 4:
            long_lines.append({"uid": uid, "lines": nl, "text": wrapped})

    assert len(new_tr) == len(tr)
    with open(KSTS_TR_PATH, "w", encoding="utf-8") as f:
        json.dump(new_tr, f, ensure_ascii=False, indent=2)
    with open(LONG_PATH, "w", encoding="utf-8") as f:
        json.dump(long_lines, f, ensure_ascii=False, indent=2)

    print(
        f"[REWRAP] Re-wrapped {len(new_tr)} unique KSTS lines ({changed} changed) "
        f"at max_px=375, track={common.VWF_TRACK_PX}, space_adv={common.EN_SPACE_ADVANCE_PX}."
    )
    print(f"  Line-count dist: {sorted(dist.items())}")
    print(f"  Lines > 4 rows : {len(long_lines)} -> {LONG_PATH}")


if __name__ == "__main__":
    main()
