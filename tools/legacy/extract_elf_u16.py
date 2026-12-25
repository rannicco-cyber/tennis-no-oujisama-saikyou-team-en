import json
import os
import re
import struct
import sys
from collections import defaultdict

_HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, _HERE)
sys.path.insert(0, os.path.dirname(_HERE))
import common

JP_RE = re.compile(r"[\u3040-\u309F\u30A0-\u30FF\u4E00-\u9FFF]")
OUT_PATH = os.path.join(common.TRANS_DIR, "elf_u16_strings.json")
SHARD_DIR = os.path.join(common.WORK_DIR, "elf_u16_shards")
NUM_SHARDS = 10

RANGE_VSTART = 0x00490000
RANGE_VEND = 0x004D0000
POOL_FSTART = 0x395000
POOL_FEND = 0x3C2000


def parse_u16_at(elf: bytes, foff: int, tables: dict, max_glyphs: int = 512):
    """Parse a 0x7FFF-terminated u16 glyph string starting at foff.

    Returns (text, byte_len, glyph_count) or None if invalid.
    """
    if foff < common.ELF_LOAD_FILE_OFF or (foff & 1) != 0:
        return None
    end_lim = common.ELF_LOAD_FILE_OFF + common.ELF_LOAD_FILESZ
    if foff + 2 > end_lim:
        return None

    g2s = tables["glyph_to_sjis"]
    g2a = tables["glyph_to_ascii"]
    out = []
    pos = foff
    n_glyphs = 0
    while pos + 2 <= end_lim and n_glyphs < max_glyphs:
        g = struct.unpack_from("<H", elf, pos)[0]
        pos += 2
        if g == 0x7FFF:
            if n_glyphs == 0:
                return None
            return "".join(out), pos - foff, n_glyphs
        elif g == 0x8000:
            out.append("\n")
        elif g == 0x8001:
            if pos + 2 > end_lim:
                return None
            col = struct.unpack_from("<H", elf, pos)[0]
            pos += 2
            out.append(f"$C:{col:04X}")
        elif g == 0x8003:
            out.append("$H")
        elif g == 0x8004:
            out.append("$h")
        elif g == 0x8005:
            out.append("<G:8005>")
        elif g == 0xFFFF:
            out.append("<G:FFFF>")
        elif g in g2s:
            ch = g2s[g]
            out.append("$$" if ch == "$" else ch)
        elif g in g2a:
            ch = g2a[g]
            out.append("$$" if ch == "$" else ch)
        else:
            return None
        n_glyphs += 1
    return None


def main():
    entries = common.get_iso_entries(common.ORIG_ISO)
    elf = common.read_iso_file(common.ORIG_ISO, "/SLPM_656.80;1", entries)
    assert len(elf) == common.ELF_EXPECTED_SIZE
    tables = common.load_glyph_tables(elf)

    # 1. Scan all 32-bit aligned data pointers pointing into RANGE_VSTART..RANGE_VEND
    ptr_map = defaultdict(list)  # target_vaddr -> [ptr_file_off, ...]
    data_end = common.ELF_LOAD_FILE_OFF + common.ELF_LOAD_FILESZ - 4
    # First parse all valid candidate targets referenced by any 4-byte-aligned u32
    parsed_cache = {}
    for off in range(common.ELF_DATA_PTR_MIN_FOFF, data_end + 1, 4):
        val = struct.unpack_from("<I", elf, off)[0]
        if RANGE_VSTART <= val < RANGE_VEND and (val & 1) == 0:
            if val not in parsed_cache:
                foff = common.v2f(val)
                parsed_cache[val] = parse_u16_at(elf, foff, tables)
            if parsed_cache[val] is not None:
                ptr_map[val].append(off)

    # 2. Keep all strings with at least one JP char; track covered byte intervals
    all_valid_ranges = []
    items = []
    dropped_non_jp = 0
    for va in sorted(ptr_map.keys()):
        txt, blen, ng = parsed_cache[va]
        foff = common.v2f(va)
        all_valid_ranges.append((foff, foff + blen))
        if not JP_RE.search(txt):
            dropped_non_jp += 1
            continue
        items.append({
            "vaddr": f"0x{va:08X}",
            "file_off": foff,
            "orig_bytes": blen,
            "data_ptrs": [f"0x{p:X}" for p in ptr_map[va]],
            "jp": txt,
        })

    # Assign sequential IDs
    records = []
    for i, it in enumerate(items):
        rec = {"id": f"U16_{i:04d}"}
        rec.update(it)
        records.append(rec)

    # 3. Sanity check: any data_ptr falling inside a parsed u16 string range?
    inside_ptrs = []
    for rec in records:
        for dp_s in rec["data_ptrs"]:
            dp = int(dp_s, 16)
            for s, e in all_valid_ranges:
                if s <= dp < e:
                    inside_ptrs.append((rec["id"], dp_s, f"0x{s:X}..0x{e:X}"))
                    break

    # 4. Sanity check: any MIPS lui/addiu referencing extracted target vaddrs?
    target_vas = {int(r["vaddr"], 16) for r in records}
    code_ref_hits = []
    # Check code region 0x00100000..0x00395000 (file off 0x80..0x295080)
    code_end = min(common.v2f(0x00395000), len(elf) - 8)
    recent_lui = {}
    for off in range(common.ELF_LOAD_FILE_OFF, code_end, 4):
        w = struct.unpack_from("<I", elf, off)[0]
        op = (w >> 26) & 0x3F
        if op == 0x0F:  # lui rt, imm
            rt = (w >> 16) & 0x1F
            imm = w & 0xFFFF
            if 0x0049 <= imm <= 0x004E:
                recent_lui[rt] = (off, imm)
        elif op == 0x09:  # addiu rt, rs, imm
            rs = (w >> 21) & 0x1F
            if rs in recent_lui:
                lui_off, hi = recent_lui[rs]
                if off - lui_off <= 32:
                    lo = w & 0xFFFF
                    simm = lo - 0x10000 if lo >= 0x8000 else lo
                    va = (hi << 16) + simm
                    if va in target_vas:
                        code_ref_hits.append((hex(lui_off), hex(off), hex(va)))

    # 5. Coverage check in 0x395000..0x3C2000 for uncovered JP u16 strings
    cov = bytearray(POOL_FEND - POOL_FSTART)
    for s, e in all_valid_ranges:
        cs = max(s, POOL_FSTART)
        ce = min(e, POOL_FEND)
        if cs < ce:
            for j in range(cs - POOL_FSTART, ce - POOL_FSTART):
                cov[j] = 1
    uncovered = []
    p = POOL_FSTART
    while p < POOL_FEND:
        if cov[p - POOL_FSTART]:
            p += 2
            continue
        res = parse_u16_at(elf, p, tables)
        if res is not None:
            txt, blen, ng = res
            if JP_RE.search(txt) and blen >= 6:
                uncovered.append((f"0x{common.f2v(p):08X}", f"0x{p:X}", blen, txt[:40]))
                p += blen
                continue
        p += 2

    total_ptrs = sum(len(r["data_ptrs"]) for r in records)
    total_bytes = sum(r["orig_bytes"] for r in records)
    n_color = sum(1 for r in records if "$C:" in r["jp"])
    n_g_tag = sum(1 for r in records if "<G:" in r["jp"])
    min_f = min(r["file_off"] for r in records)
    max_f = max(r["file_off"] + r["orig_bytes"] for r in records)
    print(
        f"[EXTRACT] Extracted {len(records)} unique JP u16 strings "
        f"({total_ptrs} data_ptrs, {total_bytes} bytes, dropped_non_jp={dropped_non_jp})"
    )
    print(
        f"  Pool span: v=0x{common.f2v(min_f):08X}..0x{common.f2v(max_f):08X} "
        f"(f=0x{min_f:X}..0x{max_f:X}), with $C:={n_color}, with <G:>={n_g_tag}"
    )
    print(f"  data_ptrs inside u16 pool ranges: {len(inside_ptrs)}")
    print(f"  code_ref (lui/addiu) hits to extracted targets: {len(code_ref_hits)}")
    if code_ref_hits:
        for h in code_ref_hits[:10]:
            print(f"    CODE_REF: {h}")
    print(f"  Uncovered JP u16 strings in 0x{POOL_FSTART:X}..0x{POOL_FEND:X}: {len(uncovered)}")
    for u in uncovered[:15]:
        print(f"    UNCOVERED: {u}")

    # Verify known Leader Skill examples
    for kw in ("サインプレーの確認", "チームのプレイヤー二人が"):
        matches = [r for r in records if kw in r["jp"]]
        print(f"  Sample check {kw!r}: {len(matches)} hit(s) -> {matches[:1]}")

    with open(OUT_PATH, "w", encoding="utf-8") as f:
        json.dump(records, f, ensure_ascii=False, indent=2)
    print(f"[WRITE] {OUT_PATH}")

    os.makedirs(SHARD_DIR, exist_ok=True)
    # Split evenly into NUM_SHARDS shards
    per = (len(records) + NUM_SHARDS - 1) // NUM_SHARDS
    for si in range(NUM_SHARDS):
        chunk = [{"id": r["id"], "jp": r["jp"]} for r in records[si * per:(si + 1) * per]]
        sp = os.path.join(SHARD_DIR, f"shard_{si:02d}.json")
        with open(sp, "w", encoding="utf-8") as f:
            json.dump(chunk, f, ensure_ascii=False, indent=2)
        print(f"  shard_{si:02d}.json: {len(chunk)} items ({chunk[0]['id']}..{chunk[-1]['id']})")


if __name__ == "__main__":
    main()
