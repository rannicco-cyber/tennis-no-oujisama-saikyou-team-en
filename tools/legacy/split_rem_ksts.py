import json
import os
import sys

_HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, _HERE)
sys.path.insert(0, os.path.dirname(_HERE))
import common
from translate_ksts import KSTS_OUT_PATH, KSTS_UNIQUE_PATH, preprocess_jp

NUM_CHUNKS = 11


def main():
    with open(KSTS_UNIQUE_PATH, encoding="utf-8") as f:
        uniques = json.load(f)
    with open(KSTS_OUT_PATH, encoding="utf-8") as f:
        translations = json.load(f)

    missing = [u for u in uniques if u["id"] not in translations]
    print(f"[SPLIT] Found {len(missing)} missing KSTS unique lines (out of {len(uniques)}).")
    if not missing:
        return

    # Preprocess each line once; verify whether any contain ZXQ tokens
    items = []
    tok_count = 0
    for u in missing:
        p, tm = preprocess_jp(u["orig_jp"])
        if tm:
            tok_count += 1
        items.append((u["id"], p))
    print(f"[SPLIT] Preprocessed {len(items)} lines ({tok_count} contain protected tokens).")

    # Evenly split into NUM_CHUNKS files
    base_size, rem = divmod(len(items), NUM_CHUNKS)
    idx = 0
    for c in range(NUM_CHUNKS):
        sz = base_size + (1 if c < rem else 0)
        chunk = dict(items[idx:idx + sz])
        idx += sz
        out_path = os.path.join(common.TRANS_DIR, f"rem_in_{c:02d}.json")
        with open(out_path, "w", encoding="utf-8") as f:
            json.dump(chunk, f, ensure_ascii=False, indent=2)
        print(f"  Wrote {out_path} ({len(chunk)} entries)")


if __name__ == "__main__":
    main()
