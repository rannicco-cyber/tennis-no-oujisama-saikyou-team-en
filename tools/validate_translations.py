"""Standalone validator for repository translation JSON files (requires no ISO).

Checks coverage, non-empty values, non-allowlisted Japanese leftovers, printf format-specifier
parity on ELF SJIS strings, explicit KSTS newline-delimited line counts (<= 4), per-line VWF
advance widths from en_font_glyphs.json (<= 390 px; does not emulate full in-game auto-wrapping),
cross-source move-name consistency, and graphics JSON schemas. Writes build/translation_report.json
and exits with code 1 if any required check fails.
"""
import argparse
from collections import defaultdict
import datetime
import json
import os
import re
import sys
import unicodedata

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import common

JP_RE = re.compile(r"[\u3040-\u309F\u30A0-\u30FF\u4E00-\u9FFF]")
FMT_RE = re.compile(r"%[-+0-9.*]*[sdxXufc%]")
MOVE_FURI_RE = re.compile(r"（(?!未完成）)[^）]+）")


def _norm_move_jp(s: str) -> str:
    return unicodedata.normalize("NFKC", MOVE_FURI_RE.sub("", s)).replace(" ", "").replace("\u3000", "").strip()
# Intentional Japanese particle-space / suffix-omission entries verified against ELF assembly
INTENTIONAL_EMPTY_ELF = {"ELF_0511", "ELF_0512", "ELF_0520", "ELF_1109"}
# Concise leader-skill overrides originally applied during u16 merge (tracked for transparency)
LEADER_SKILL_CONCISE_OVERRIDE_IDS = (
    "U16_0399", "U16_0400", "U16_0402", "U16_0413", "U16_0463", "U16_0467", "U16_0493",
    "U16_0496", "U16_0516", "U16_0523", "U16_0550", "U16_0568", "U16_0580", "U16_0585",
)
# Explicit newline-delimited line limit and per-line VWF advance budget (not full auto-wrap simulation)
KSTS_MAX_EXPLICIT_LINES = 4
KSTS_MAX_LINE_PX = 390


def _load_en_vwf_widths() -> dict:
    with open(os.path.join(common.TRANS_DIR, "en_font_glyphs.json"), "r", encoding="utf-8") as f:
        data = json.load(f)
    return {g["char"]: int(g["new_vwf"][1]) for g in data["glyphs"]}


def _measure_en_line_px(line: str, vwf_widths: dict) -> int:
    total = 0
    for ch in line:
        if ch == " ":
            total += common.EN_SPACE_ADVANCE_PX
        else:
            total += vwf_widths.get(ch, 20) + common.VWF_TRACK_PX
    return total


def validate_translations(report_path: str = None) -> dict:
    report_path = report_path or os.path.join(common.WORK_DIR, "translation_report.json")
    allow = common.load_jp_allowlist()
    errors = []

    # 1. ELF SJIS strings
    with open(os.path.join(common.TRANS_DIR, "elf_strings.json"), "r", encoding="utf-8") as f:
        elf_strs = json.load(f)
    with open(os.path.join(common.TRANS_DIR, "elf_translations.json"), "r", encoding="utf-8") as f:
        elf_tr = json.load(f)

    elf_missing = []
    elf_empty = []
    elf_jp = []
    elf_jp_allowed = []
    elf_fmt_bad = []
    for rec in elf_strs:
        eid = rec["id"]
        orig_jp = rec.get("orig_jp", "")
        if eid not in elf_tr:
            elf_missing.append(eid)
            continue
        en = elf_tr[eid]["en"]
        if orig_jp.strip() and not en.strip() and eid not in INTENTIONAL_EMPTY_ELF:
            elf_empty.append(eid)
        if JP_RE.search(en):
            if eid in allow["elf_sjis"]:
                elf_jp_allowed.append(eid)
            else:
                elf_jp.append({"id": eid, "en": en})
        orig_fmt = FMT_RE.findall(orig_jp)
        en_fmt = FMT_RE.findall(en)
        if orig_fmt != en_fmt and not (orig_jp == "%d％" and en_fmt == ["%d", "%%"]):
            elf_fmt_bad.append({"id": eid, "orig_fmt": orig_fmt, "en_fmt": en_fmt})

    if elf_missing:
        errors.append(f"ELF SJIS missing translations: {len(elf_missing)}")
    if elf_empty:
        errors.append(f"ELF SJIS empty translations: {len(elf_empty)}")
    if elf_jp:
        errors.append(f"ELF SJIS non-allowlisted Japanese leftovers: {len(elf_jp)}")
    if elf_fmt_bad:
        errors.append(f"ELF SJIS format specifier mismatches: {len(elf_fmt_bad)}")

    # 2. ELF u16 strings
    with open(os.path.join(common.TRANS_DIR, "elf_u16_strings.json"), "r", encoding="utf-8") as f:
        u16_strs = json.load(f)
    with open(os.path.join(common.TRANS_DIR, "elf_u16_translations.json"), "r", encoding="utf-8") as f:
        u16_tr = json.load(f)

    u16_missing = []
    u16_empty = []
    u16_jp = []
    u16_jp_allowed = []
    for rec in u16_strs:
        uid = rec["id"]
        orig_jp = rec.get("jp", "")
        if uid not in u16_tr:
            u16_missing.append(uid)
            continue
        en = u16_tr[uid]["en"]
        if orig_jp.strip() and not en.strip():
            u16_empty.append(uid)
        if JP_RE.search(en):
            if uid in allow["elf_u16"]:
                u16_jp_allowed.append(uid)
            else:
                u16_jp.append({"id": uid, "en": en})

    if u16_missing:
        errors.append(f"ELF u16 missing translations: {len(u16_missing)}")
    if u16_empty:
        errors.append(f"ELF u16 empty translations: {len(u16_empty)}")
    if u16_jp:
        errors.append(f"ELF u16 non-allowlisted Japanese leftovers: {len(u16_jp)}")

    # 3. KSTS unique dialogue lines
    with open(os.path.join(common.TRANS_DIR, "ksts_unique.json"), "r", encoding="utf-8") as f:
        ksts_uniq = json.load(f)
    with open(os.path.join(common.TRANS_DIR, "ksts_translations.json"), "r", encoding="utf-8") as f:
        ksts_tr = json.load(f)

    vwf_widths = _load_en_vwf_widths()
    ksts_missing = []
    ksts_empty = []
    ksts_jp = []
    ksts_jp_allowed = []
    ksts_explicit_over4 = []
    ksts_vwf_over_budget = []
    ksts_max_px = 0
    for rec in ksts_uniq:
        kid = rec["id"]
        orig_jp = rec.get("orig_jp", "")
        if kid not in ksts_tr:
            ksts_missing.append(kid)
            continue
        en = ksts_tr[kid]
        en_s = str(en)
        if orig_jp.strip() and not en_s.strip():
            ksts_empty.append(kid)
        # Check explicit '\n'-delimited line count and per-line VWF advance width (not full in-game auto-wrapping)
        en_lines = en_s.split("\n")
        if len(en_lines) > KSTS_MAX_EXPLICIT_LINES:
            ksts_explicit_over4.append({"id": kid, "explicit_lines": len(en_lines), "en": en_s})
        for li, ln in enumerate(en_lines):
            px = _measure_en_line_px(ln, vwf_widths)
            if px > ksts_max_px:
                ksts_max_px = px
            if px > KSTS_MAX_LINE_PX:
                ksts_vwf_over_budget.append({"id": kid, "line": li, "px": px, "text": ln})
        if JP_RE.search(en_s):
            if kid in allow["ksts"]:
                ksts_jp_allowed.append(kid)
            else:
                ksts_jp.append({"id": kid, "en": en})

    if ksts_missing:
        errors.append(f"KSTS missing translations: {len(ksts_missing)}")
    if ksts_empty:
        errors.append(f"KSTS empty translations: {len(ksts_empty)}")
    if ksts_explicit_over4:
        errors.append(
            f"KSTS entries exceeding {KSTS_MAX_EXPLICIT_LINES} explicit lines: "
            f"{len(ksts_explicit_over4)} (e.g. {[x['id'] for x in ksts_explicit_over4[:5]]})"
        )
    if ksts_vwf_over_budget:
        errors.append(
            f"KSTS lines exceeding {KSTS_MAX_LINE_PX} px VWF advance width: "
            f"{len(ksts_vwf_over_budget)} (e.g. {ksts_vwf_over_budget[:5]})"
        )
    if ksts_jp:
        errors.append(f"KSTS non-allowlisted Japanese leftovers: {len(ksts_jp)}")

    # 3b. KSTS Section 1 choice strings
    choices_path = os.path.join(common.TRANS_DIR, "ksts_choices.json")
    choices_errors = []
    choices_empty = []
    choices_nl = []
    choices_jp = []
    choices_jp_allowed = []
    choices_total = 0
    if not os.path.isfile(choices_path):
        choices_errors.append(f"Missing {choices_path}")
    else:
        with open(choices_path, "r", encoding="utf-8") as f:
            ksts_choices = json.load(f)
        if not isinstance(ksts_choices, list) or not ksts_choices:
            choices_errors.append("ksts_choices.json must be a non-empty list")
        else:
            choices_total = len(ksts_choices)
            seen_ids = set()
            seen_locs = set()
            allow_choices = allow.get("ksts_choices", set())
            for idx, rec in enumerate(ksts_choices):
                cid = rec.get("id")
                fid = rec.get("fid")
                sec1_off = rec.get("sec1_off")
                en = str(rec.get("en", ""))
                if not cid or cid in seen_ids:
                    choices_errors.append(f"ksts_choices[{idx}]: missing/duplicate id {cid!r}")
                else:
                    seen_ids.add(cid)
                loc = (fid, sec1_off)
                if fid is None or sec1_off is None or loc in seen_locs:
                    choices_errors.append(f"ksts_choices[{idx}]: missing/duplicate (fid, sec1_off) {loc!r}")
                else:
                    seen_locs.add(loc)
                if not en.strip():
                    choices_empty.append(cid or f"[{idx}]")
                if "\n" in en:
                    choices_nl.append(cid or f"[{idx}]")
                if JP_RE.search(en):
                    if cid in allow_choices:
                        choices_jp_allowed.append(cid)
                    else:
                        choices_jp.append({"id": cid, "fid": fid, "en": en})

    if choices_errors:
        errors.append(f"KSTS choices schema errors: {len(choices_errors)} (e.g. {choices_errors[:5]})")
    if choices_empty:
        errors.append(f"KSTS choices empty translations: {len(choices_empty)}")
    if choices_nl:
        errors.append(f"KSTS choices contain newlines: {len(choices_nl)}")
    if choices_jp:
        errors.append(f"KSTS choices non-allowlisted Japanese leftovers: {len(choices_jp)}")

    # 4. Graphics JSON files
    gfx_dir = os.path.join(common.TRANS_DIR, "gfx")
    gfx_bad = []
    gfx_counts = {}

    with open(os.path.join(gfx_dir, "characters.json"), "r", encoding="utf-8") as f:
        chars = json.load(f)
    char_total = 0
    for grp, mapping in chars.items():
        if not isinstance(mapping, dict):
            gfx_bad.append(f"characters.json:{grp}: expected dict")
            continue
        for k, v in mapping.items():
            char_total += 1
            if isinstance(v, dict):
                if not str(v.get("top", "")).strip() or not str(v.get("bottom", "")).strip():
                    gfx_bad.append(f"characters.json:{grp}:{k}: empty top/bottom")
            elif not isinstance(v, str) or not v.strip():
                gfx_bad.append(f"characters.json:{grp}:{k}: empty")
    gfx_counts["characters"] = char_total

    with open(os.path.join(gfx_dir, "moves.json"), "r", encoding="utf-8") as f:
        moves = json.load(f)
    for k, v in moves.items():
        if not isinstance(v, dict) or not str(v.get("en", "")).strip():
            gfx_bad.append(f"moves.json:{k}: empty en")
    gfx_counts["moves"] = len(moves)

    with open(os.path.join(gfx_dir, "profiles.json"), "r", encoding="utf-8") as f:
        profiles = json.load(f)
    for k, v in profiles.items():
        lines = v.get("lines") if isinstance(v, dict) else None
        if not isinstance(lines, list) or len(lines) != 11 or any(not str(ln).strip() for ln in lines):
            gfx_bad.append(f"profiles.json:{k}: expected 11 non-empty lines")
    gfx_counts["profiles"] = len(profiles)

    ui_jpfl_items = []
    for fname in ("ui_txdt.json", "ui_jpfl.json"):
        with open(os.path.join(gfx_dir, fname), "r", encoding="utf-8") as f:
            items = json.load(f)
        if not isinstance(items, list):
            gfx_bad.append(f"{fname}: expected list")
            continue
        if fname == "ui_jpfl.json":
            ui_jpfl_items = items
        for idx, it in enumerate(items):
            if not isinstance(it, dict) or "fid" not in it or "sub" not in it:
                gfx_bad.append(f"{fname}[{idx}]: missing fid/sub")
            elif not it.get("skip") and not str(it.get("en", "")).strip():
                gfx_bad.append(f"{fname}[{idx}] (fid={it['fid']}, sub={it['sub']}): empty en")
        gfx_counts[fname] = len(items)

    if gfx_bad:
        errors.append(f"Graphics JSON validation errors: {len(gfx_bad)} (e.g. {gfx_bad[:5]})")

    # 5. Cross-source move-name consistency (moves.json vs U16, ELF SJIS, and ui_jpfl transparent_text)
    u16_by_norm = defaultdict(list)
    for rec in u16_strs:
        uid = rec["id"]
        if uid in u16_tr:
            u16_by_norm[_norm_move_jp(rec.get("jp", ""))].append((uid, u16_tr[uid]["en"]))
    elf_by_norm = defaultdict(list)
    for rec in elf_strs:
        eid = rec["id"]
        if eid in elf_tr:
            elf_by_norm[_norm_move_jp(rec.get("orig_jp", ""))].append((eid, elf_tr[eid]["en"]))
    jpfl_by_norm = defaultdict(list)
    for it in ui_jpfl_items:
        if isinstance(it, dict) and it.get("kind") == "transparent_text" and not it.get("skip") and "jp" in it:
            jpfl_by_norm[_norm_move_jp(it["jp"])].append((f"JPFL[{it['fid']}:{it['sub']}]", str(it.get("en", ""))))

    move_name_mismatches = []
    for fid, info in moves.items():
        if not isinstance(info, dict) or info.get("skip") or "jp" not in info:
            continue
        n = _norm_move_jp(info["jp"])
        en = str(info.get("en", ""))
        vals = {en}
        sources = {f"MOVES[{fid}]": en}
        for sid, sen in u16_by_norm.get(n, []) + elf_by_norm.get(n, []) + jpfl_by_norm.get(n, []):
            vals.add(sen)
            sources[sid] = sen
        if len(vals) > 1:
            move_name_mismatches.append({"fid": fid, "jp": info["jp"], "sources": sources})

    if move_name_mismatches:
        errors.append(
            f"Move name mismatches across menu/match sources: {len(move_name_mismatches)} "
            f"(e.g. {move_name_mismatches[:5]})"
        )

    manual_overrides = {
        "leader_skill_concise_overrides": list(LEADER_SKILL_CONCISE_OVERRIDE_IDS),
        "intentional_blank_or_space_elf": sorted(INTENTIONAL_EMPTY_ELF),
    }

    report = {
        "generated_at_utc": datetime.datetime.now(datetime.timezone.utc).isoformat(),
        "status": "PASS" if not errors else "FAIL",
        "errors": errors,
        "allowlist": {k: sorted(v) for k, v in allow.items()},
        "manual_overrides": manual_overrides,
        "elf_sjis": {
            "total": len(elf_strs),
            "missing": elf_missing,
            "empty": elf_empty,
            "jp_leftover": elf_jp,
            "jp_allowed": elf_jp_allowed,
            "fmt_mismatches": elf_fmt_bad,
        },
        "elf_u16": {
            "total": len(u16_strs),
            "missing": u16_missing,
            "empty": u16_empty,
            "jp_leftover": u16_jp,
            "jp_allowed": u16_jp_allowed,
        },
        "ksts": {
            "total": len(ksts_uniq),
            "missing": ksts_missing,
            "empty": ksts_empty,
            "explicit_lines_over_4": ksts_explicit_over4,
            "max_line_px": ksts_max_px,
            "max_line_px_budget": KSTS_MAX_LINE_PX,
            "vwf_over_budget": ksts_vwf_over_budget,
            "jp_leftover": ksts_jp,
            "jp_allowed": ksts_jp_allowed,
        },
        "ksts_choices": {
            "total": choices_total,
            "empty": choices_empty,
            "newlines": choices_nl,
            "jp_leftover": choices_jp,
            "jp_allowed": choices_jp_allowed,
            "schema_errors": choices_errors,
        },
        "gfx": {
            "counts": gfx_counts,
            "errors": gfx_bad,
        },
        "move_name_mismatches": move_name_mismatches,
    }

    os.makedirs(os.path.dirname(os.path.abspath(report_path)), exist_ok=True)
    with open(report_path, "w", encoding="utf-8") as f:
        json.dump(report, f, ensure_ascii=False, indent=2)

    print(
        f"[TR-VALIDATE] {report['status']} | "
        f"ELF_SJIS={len(elf_strs)} (miss={len(elf_missing)}, empty={len(elf_empty)}, jp={len(elf_jp)}, fmt_bad={len(elf_fmt_bad)}) | "
        f"ELF_U16={len(u16_strs)} (miss={len(u16_missing)}, empty={len(u16_empty)}, jp={len(u16_jp)}) | "
        f"KSTS={len(ksts_uniq)} (miss={len(ksts_missing)}, empty={len(ksts_empty)}, explicit_over4={len(ksts_explicit_over4)}, max_px={ksts_max_px}/{KSTS_MAX_LINE_PX}, px_over={len(ksts_vwf_over_budget)}, jp={len(ksts_jp)}) | "
        f"KSTS_CHOICES={choices_total} (empty={len(choices_empty)}, jp={len(choices_jp)}) | "
        f"GFX={gfx_counts} (bad={len(gfx_bad)}, move_mismatch={len(move_name_mismatches)}) | "
        f"overrides={len(manual_overrides['leader_skill_concise_overrides'])}"
    )
    print(f"[TR-VALIDATE] Report written -> {report_path}")
    if errors:
        for err in errors:
            print(f"  [FAIL] {err}")
    return report


def main():
    ap = argparse.ArgumentParser(description="Validate repository translation JSON files without requiring an ISO.")
    ap.add_argument("--report", default=os.path.join(common.WORK_DIR, "translation_report.json"), help="Output path for JSON report")
    args = ap.parse_args()
    rep = validate_translations(report_path=args.report)
    if rep["status"] != "PASS":
        sys.exit(1)


if __name__ == "__main__":
    main()
