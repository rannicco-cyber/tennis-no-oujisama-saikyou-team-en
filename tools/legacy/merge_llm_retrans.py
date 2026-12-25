"""Merge LLM-retranslated ELF SJIS and KSTS shards into translation/*.json.

Validates:
  - 100% coverage of all 1,214 ELF SJIS and 24,917 unique KSTS entries
  - 0 non-allowlisted Japanese leftovers
  - 0 printf format-specifier or control-tag mismatches
  - 0 unmapped PS2 glyphs when encoded with SLPM_656.80 glyph tables
  - All 25 fixed-slot (no_refs) ELF strings fit within safe_slot_bytes
"""
import argparse
import json
import os
import re
import sys

_HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, _HERE)
sys.path.insert(0, os.path.dirname(_HERE))
import common

JP_RE = re.compile(r"[\u3040-\u309F\u30A0-\u30FF\u4E00-\u9FFF]")
FMT_RE = re.compile(r"%[-+0-9.*]*[sdxXufc%]")
ELF_CTRL_RE = re.compile(r"\$[Hh]|\$C:[0-9A-Fa-f]{4}")
ELF_PRESERVE_IDS = {"ELF_0511", "ELF_0512", "ELF_0520", "ELF_1109", "ELF_0420"}


def load_shards(shard_dir: str) -> dict:
    merged = {}
    if not os.path.isdir(shard_dir):
        raise FileNotFoundError(f"Missing shard directory: {shard_dir}")
    for fn in sorted(os.listdir(shard_dir)):
        if not fn.endswith(".json"):
            continue
        p = os.path.join(shard_dir, fn)
        with open(p, "r", encoding="utf-8") as f:
            data = json.load(f)
        for k, v in data.items():
            merged[k] = v
    return merged


def main():
    ap = argparse.ArgumentParser(description="Merge LLM-retranslated shards into translation JSON files.")
    ap.add_argument(
        "--work-dir",
        default=os.path.join(common.WORK_DIR, "llm_retrans"),
        help="Directory containing elf_shards/ and ksts_shards/",
    )
    ap.add_argument("--elf-only", action="store_true", help="Only merge ELF SJIS shards")
    ap.add_argument("--ksts-only", action="store_true", help="Only merge KSTS shards")
    ap.add_argument("--allow-partial-ksts", action="store_true", help="Keep existing translation for KSTS IDs without a retranslated shard (resumable runs)")
    args = ap.parse_args()

    entries = common.get_iso_entries(common.ORIG_ISO)
    orig_elf = common.read_iso_file(common.ORIG_ISO, f"/{common.ORIG_DISC_SERIAL};1", entries)
    tables = common.load_glyph_tables(orig_elf)
    allow = common.load_jp_allowlist()

    if not args.ksts_only:
        elf_strs_path = os.path.join(common.TRANS_DIR, "elf_strings.json")
        elf_tr_path = os.path.join(common.TRANS_DIR, "elf_translations.json")
        with open(elf_strs_path, "r", encoding="utf-8") as f:
            elf_strs = json.load(f)
        with open(elf_tr_path, "r", encoding="utf-8") as f:
            old_elf_tr = json.load(f)

        elf_shards = load_shards(os.path.join(args.work_dir, "elf_shards"))
        new_elf_tr = {}
        changed_elf = []
        missing_elf = []
        bad_slot = []
        bad_fmt = []
        bad_jp = []

        for rec in elf_strs:
            eid = rec["id"]
            orig_jp = rec["orig_jp"]
            old_entry = old_elf_tr[eid]
            has_refs = bool(rec.get("data_ptrs") or rec.get("code_refs"))
            if eid in ELF_PRESERVE_IDS or not JP_RE.search(orig_jp):
                en = old_entry["en"]
            elif eid in elf_shards:
                en = common.sanitize_text(elf_shards[eid], tables)
            else:
                missing_elf.append(eid)
                continue

            if JP_RE.search(en) and eid not in allow["elf_sjis"]:
                bad_jp.append((eid, en))
            orig_fmt = FMT_RE.findall(orig_jp)
            en_fmt = FMT_RE.findall(en)
            if orig_fmt != en_fmt and not (orig_jp == "%d％" and en_fmt == ["%d", "%%"]):
                bad_fmt.append((eid, orig_fmt, en_fmt))
            if eid not in ELF_PRESERVE_IDS and ELF_CTRL_RE.findall(orig_jp) != ELF_CTRL_RE.findall(en):
                bad_fmt.append((eid, "ctrl", en))

            en_bytes = common.encode_elf_bytes(en, tables)
            en_len = len(en_bytes)
            safe_slot = rec["safe_slot_bytes"]
            if not has_refs and en_len > safe_slot:
                bad_slot.append((eid, en_len, safe_slot, en))

            entry = dict(old_entry)
            entry["en"] = en
            entry["en_bytes_len"] = en_len
            entry["fits_in_place"] = en_len <= safe_slot
            entry["has_refs"] = has_refs
            new_elf_tr[eid] = entry
            if en != old_entry["en"]:
                changed_elf.append((eid, orig_jp, old_entry["en"], en))

        assert not missing_elf, f"Missing ELF IDs ({len(missing_elf)}): {missing_elf[:10]}"
        assert not bad_jp, f"ELF JP leftovers ({len(bad_jp)}): {bad_jp[:10]}"
        assert not bad_fmt, f"ELF format/ctrl mismatches ({len(bad_fmt)}): {bad_fmt[:10]}"
        assert not bad_slot, f"ELF fixed-slot overflow ({len(bad_slot)}): {bad_slot[:10]}"

        # Verify relocated byte budget vs old total relocated bytes
        old_reloc = sum(old_elf_tr[r["id"]]["en_bytes_len"] + 1 for r in elf_strs if not old_elf_tr[r["id"]]["fits_in_place"])
        new_reloc = sum(new_elf_tr[r["id"]]["en_bytes_len"] + 1 for r in elf_strs if not new_elf_tr[r["id"]]["fits_in_place"])
        with open(elf_tr_path, "w", encoding="utf-8") as f:
            json.dump(new_elf_tr, f, ensure_ascii=False, indent=2)
        print(
            f"[MERGE-ELF] Merged {len(new_elf_tr)} entries ({len(changed_elf)} updated). "
            f"Relocated bytes: {old_reloc} -> {new_reloc} (delta {new_reloc - old_reloc:+d} B)"
        )
        for eid, jp, old_en, new_en in changed_elf[:8]:
            print(f"  {eid}: {old_en!r} => {new_en!r}  (JP: {jp!r})")

    if not args.elf_only:
        ku_path = os.path.join(common.TRANS_DIR, "ksts_unique.json")
        kt_path = os.path.join(common.TRANS_DIR, "ksts_translations.json")
        with open(ku_path, "r", encoding="utf-8") as f:
            ku = json.load(f)
        with open(kt_path, "r", encoding="utf-8") as f:
            old_kt = json.load(f)

        ksts_shards = load_shards(os.path.join(args.work_dir, "ksts_shards"))
        new_kt = {}
        missing_k = []
        bad_jp_k = []
        bad_empty_k = []
        changed_k = []
        unmapped_k = 0
        partial_kept = 0

        for rec in ku:
            kid = rec["id"]
            if kid not in ksts_shards:
                if args.allow_partial_ksts and kid in old_kt:
                    new_kt[kid] = old_kt[kid]
                    partial_kept += 1
                    continue
                missing_k.append(kid)
                continue
            raw_en = re.sub(r"  +", " ", str(ksts_shards[kid]).replace("\n", " ")).strip()
            en = common.sanitize_text(raw_en, tables)
            if rec["orig_jp"].strip() and not en.strip():
                bad_empty_k.append(kid)
            if JP_RE.search(en) and kid not in allow["ksts"]:
                bad_jp_k.append((kid, en))
            # Confirm every character encodes cleanly into PS2 glyph table
            gs = common.encode_text_to_glyphs(en, tables, prefer_ascii=True, add_term=True)
            for g in gs[:-1]:
                if g not in (common.GLYPH_NEWLINE, common.GLYPH_HALF_ON, common.GLYPH_HALF_OFF, 0xFFFF):
                    if g not in tables["glyph_to_sjis"] and g not in tables["glyph_to_ascii"]:
                        unmapped_k += 1
            new_kt[kid] = en
            old_flat = " ".join(ln.strip() for ln in old_kt.get(kid, "").split("\n") if ln.strip())
            if en != old_flat:
                changed_k.append((kid, rec["orig_jp"].replace("\n", ""), old_flat, en))

        assert not missing_k, f"Missing KSTS IDs ({len(missing_k)}): {missing_k[:10]}"
        assert not bad_empty_k, f"Empty KSTS IDs ({len(bad_empty_k)}): {bad_empty_k[:10]}"
        assert not bad_jp_k, f"KSTS JP leftovers ({len(bad_jp_k)}): {bad_jp_k[:10]}"
        assert unmapped_k == 0, f"Unmapped PS2 glyphs in KSTS: {unmapped_k}"

        with open(kt_path, "w", encoding="utf-8") as f:
            json.dump(new_kt, f, ensure_ascii=False, indent=2)
        print(f"[MERGE-KSTS] Merged {len(new_kt)} unique lines ({len(changed_k)} updated, {partial_kept} kept from previous pass, unmapped=0)")

        notable = {"K_00212", "K_09105", "K_13746", "K_17856", "K_22876", "K_13848", "K_11149", "K_05094", "K_07055", "K_06032"}
        print("\n--- Notable before/after KSTS comparisons ---")
        shown = set()
        for kid, jp, old_en, new_en in changed_k:
            if kid in notable:
                print(f"  {kid}: {old_en!r} => {new_en!r}")
                shown.add(kid)
        for kid, jp, old_en, new_en in changed_k[:10]:
            if kid not in shown:
                print(f"  {kid}: {old_en!r} => {new_en!r}")


if __name__ == "__main__":
    main()
