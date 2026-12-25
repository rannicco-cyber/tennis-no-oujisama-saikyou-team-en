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

# Strictly exclude 0x3D8658..0x3DBBF7 (pointer table + keyboard + JIS L1 kanji picker)
ELF_RANGES = [
    ("A", 0x3CD6F0, 0x3D8658),
    ("B", 0x3DBBF8, 0x3DCBC0),
]

FMT_RE = re.compile(r"%[-+0-9.*]*[sdxXufc%]")
ALLOWED_PUNCT = set(
    "「」『』・ー、。！？（）【】…―～♪★☆●○▲△■□◆◇※→←↑↓"
    "＋－×÷＝％＃＆＠：；／＼℃♂♀°′″￠￡＊§◎〒〓⇒⇔∀∠⊥⌒∂∇≡≒"
    "∵∫∬Å♭ΔΛΨΩαβγδεζηθικλμνξπστυφχψωДдヽヾゝゞ〃仝々〆〇‥∴”’"
    "─│┌┐┘└├┬┤┴┼━┃┏┓┛┗┣┳┫┻╋＜＞"
)


def is_valid_elf_jp_string(chunk: bytes, file_off: int) -> bool:
    # All real string literals emitted by PS2 gcc/mwcc in SLPM_656.80 are 8-byte aligned
    if file_off % 8 != 0:
        return False
    if len(chunk) < 2:
        return False
    # Exclude 3-byte little-endian PS2 code/vtable pointers (0x0020xxxx..0x003Fxxxx)
    if len(chunk) == 3 and 0x20 <= chunk[2] <= 0x3F:
        return False
    if not any(0x81 <= b <= 0x9F or 0xE0 <= b <= 0xEF for b in chunk):
        return False
    # Skip password/input character table at 0x3D1C20..0x3D2020 (must match game password hashes)
    if 0x3D1C20 <= file_off <= 0x3D2020:
        return False
    try:
        s = chunk.decode("cp932")
    except Exception:
        return False
    jp_count = 0
    for ch in s:
        o = ord(ch)
        if 0x20 <= o <= 0x7E or ch in "\n\r\t":
            continue
        if 0xFF61 <= o <= 0xFF9F:
            # halfwidth katakana usually indicates binary/pointer garbage
            return False
        if (0x3000 <= o <= 0x30FF) or (0x4E00 <= o <= 0x9FFF) or (0xFF01 <= o <= 0xFF5E) or ch in ALLOWED_PUNCT:
            jp_count += 1
        else:
            return False
    return jp_count >= 1


def find_all_elf_refs(elf: bytes, target_vaddrs: set):
    """Find all 32-bit aligned data pointers and MIPS lui/addiu pairs pointing to target_vaddrs."""
    data_ptrs = defaultdict(list)
    code_refs = defaultdict(list)

    # 1. Scan entire ELF for 4-byte aligned 32-bit pointers matching any target vaddr
    for off in range(0x80, 0x3E9F80, 4):
        val = struct.unpack_from("<I", elf, off)[0]
        if val in target_vaddrs:
            data_ptrs[val].append(off)

    # 2. Scan code for MIPS addiu referencing low 16 bits, with matching lui nearby
    lo_map = defaultdict(list)
    for va in target_vaddrs:
        lo_map[va & 0xFFFF].append(va)

    for off in range(0x80, 0x3A0000, 4):
        w = struct.unpack_from("<I", elf, off)[0]
        op = w >> 26
        if op == 0x09:  # addiu
            lo = w & 0xFFFF
            if lo in lo_map:
                rs = (w >> 21) & 0x1F
                for va in lo_map[lo]:
                    hi = (va >> 16) + (1 if (va & 0x8000) else 0)
                    # Check preceding 8 instructions for lui rs, hi
                    for d in range(-32, 0, 4):
                        pos = off + d
                        if pos < 0x80:
                            continue
                        w2 = struct.unpack_from("<I", elf, pos)[0]
                        if (w2 >> 26) == 0x0F and ((w2 >> 16) & 0x1F) == rs and (w2 & 0xFFFF) == hi:
                            code_refs[va].append((pos, off))
                            break

    return data_ptrs, code_refs


def extract_elf_strings(elf: bytes) -> list:
    raw_entries = []
    skipped_samples = []
    for cluster_name, s_off, e_off in ELF_RANGES:
        pos = s_off
        while pos < e_off:
            if elf[pos] == 0:
                pos += 1
                continue
            end = elf.find(b"\x00", pos, e_off)
            if end == -1:
                break
            chunk = elf[pos:end]
            if is_valid_elf_jp_string(chunk, pos):
                s = chunk.decode("cp932")
                va = common.f2v(pos)
                raw_entries.append({
                    "cluster": cluster_name,
                    "file_off": pos,
                    "vaddr": va,
                    "orig_bytes_len": len(chunk),
                    "orig_jp": s,
                })
            else:
                if len(chunk) >= 2 and all(0x20 <= b <= 0x7E or b == 0x0A for b in chunk):
                    skipped_samples.append((hex(pos), chunk.decode("ascii")))
            pos = end + 1

    # Also detect ALL referenced vaddrs inside our ranges so we never overwrite anything referenced
    all_vaddrs_in_ranges = {e["vaddr"] for e in raw_entries}
    # Check any 4-byte aligned pointer in ELF pointing anywhere inside Cluster A/B
    extra_ref_foffs = set()
    for off in range(0x80, 0x3E9F80, 4):
        val = struct.unpack_from("<I", elf, off)[0]
        fo = common.v2f(val)
        for _, s_off, e_off in ELF_RANGES:
            if s_off <= fo < e_off:
                extra_ref_foffs.add(fo)

    data_ptrs, code_refs = find_all_elf_refs(elf, all_vaddrs_in_ranges)

    # Filter out any rare false-positive binary strings that aren't printable text if needed
    # Compute safe_slot_bytes: distance to min(next_nonzero_byte, next_entry_off, next_ref_off) - 1
    out = []
    for idx, e in enumerate(raw_entries):
        start = e["file_off"]
        end = start + e["orig_bytes_len"]  # index of '\x00'
        # Find next non-zero byte after the terminator
        nz = end + 1
        range_end = next(re_end for cname, _, re_end in ELF_RANGES if cname == e["cluster"])
        while nz < range_end and elf[nz] == 0:
            nz += 1
        # Also cap at any referenced byte offset strictly after start
        next_ref = min((r for r in extra_ref_foffs if r > start), default=range_end)
        next_entry = raw_entries[idx + 1]["file_off"] if idx + 1 < len(raw_entries) and raw_entries[idx + 1]["cluster"] == e["cluster"] else range_end
        limit = min(nz, next_ref, next_entry, range_end)
        safe_slot_bytes = max(e["orig_bytes_len"], limit - start - 1)  # leave >=1 byte for '\x00'

        s = e["orig_jp"]
        va = e["vaddr"]
        out.append({
            "id": f"ELF_{idx:04d}",
            "cluster": e["cluster"],
            "file_off": start,
            "vaddr": f"0x{va:08X}",
            "orig_bytes_len": e["orig_bytes_len"],
            "safe_slot_bytes": safe_slot_bytes,
            "data_ptrs": [f"0x{p:06X}" for p in data_ptrs.get(va, [])],
            "code_refs": [[f"0x{a:06X}", f"0x{b:06X}"] for a, b in code_refs.get(va, [])],
            "orig_jp": s,
            "format_tags": FMT_RE.findall(s),
            "has_half_toggle": ("$H" in s or "$h" in s),
            "needs_icon_padding": ("\u3000\u3000\u3000\u3000" in s),
        })

    print(f"[ELF] Extracted {len(out)} translatable strings (Cluster A={sum(1 for x in out if x['cluster']=='A')}, B={sum(1 for x in out if x['cluster']=='B')})")
    print(f"[ELF] Strings with data_ptrs: {sum(1 for x in out if x['data_ptrs'])}, code_refs: {sum(1 for x in out if x['code_refs'])}, no refs: {sum(1 for x in out if not x['data_ptrs'] and not x['code_refs'])}")
    print(f"[ELF] Skipped ASCII entries in clusters: {len(skipped_samples)} (sample: {skipped_samples[:12]})")
    # Verify nothing leaked from keyboard/kanji picker
    for x in out:
        assert not (0x3D8658 <= x["file_off"] < 0x3DBBF8), f"Leaked forbidden range: {x}"
    return out


def extract_ksts_all(iso_path: str, entries: dict, tables: dict):
    pb_entry = entries["/PROJECT.BIN;1"]
    pb_base = pb_entry["lba"] * common.SECTOR_SIZE

    with open(iso_path, "rb") as f:
        f.seek(pb_base)
        pb_meta = common.parse_project_bin(f.read(common.PB_DATA_START))
        recs = pb_meta["recs"]
        order_pairs = pb_meta["order_pairs"]

        unique_map = {}  # orig_jp -> uid
        unique_list = []
        manifest = []
        rt_ok = 0
        rt_fail = []
        total_lines = 0
        total_bc_refs = 0

        for fid, sec in order_pairs:
            size = recs[fid][6]
            f.seek(pb_base + common.PB_DATA_START + sec * common.SECTOR_SIZE)
            magic = f.read(4)
            if magic != b"KSTS":
                continue
            f.seek(pb_base + common.PB_DATA_START + sec * common.SECTOR_SIZE)
            data = f.read(size)
            parsed = common.parse_ksts(data)
            total_bc_refs += len(parsed["bc_refs"])

            # Decode lines + run null-op round-trip check
            decoded_lines = []
            reencoded_glyphs = []
            file_line_refs = []
            for orig_rel_off, gs in parsed["lines"]:
                total_lines += 1
                txt = common.decode_glyphs(gs, tables)
                decoded_lines.append(txt)
                # Re-encode preferring exact Shift-JIS mapping for byte-for-byte check
                rg = tuple(common.encode_text_to_glyphs(txt, tables, prefer_ascii=False, add_term=True))
                reencoded_glyphs.append(rg)

                if txt not in unique_map:
                    uid = f"K_{len(unique_list):05d}"
                    unique_map[txt] = uid
                    orig_line_count = txt.count("\n") + 1
                    # Measure orig px using original space width 20
                    max_orig_px = 0
                    for sub in txt.split("\n"):
                        px = sum(common.glyph_advance(g, tables["vwf"], space_w=common.ORIG_SPACE_WIDTH) for g in common.encode_text_to_glyphs(sub, tables, prefer_ascii=False, add_term=False))
                        if px > max_orig_px:
                            max_orig_px = px
                    unique_list.append({
                        "id": uid,
                        "orig_jp": txt,
                        "orig_line_count": orig_line_count,
                        "max_orig_px": max_orig_px,
                        "occurrences": 1,
                    })
                else:
                    uid = unique_map[txt]
                    uid_idx = int(uid[2:])
                    unique_list[uid_idx]["occurrences"] += 1
                file_line_refs.append([orig_rel_off, uid])

            rebuilt = common.rebuild_ksts(parsed, reencoded_glyphs, preserve_pad=parsed["text_pad"])
            if rebuilt == data:
                rt_ok += 1
            else:
                # Find first differing byte
                diff_pos = next((i for i in range(min(len(rebuilt), len(data))) if rebuilt[i] != data[i]), min(len(rebuilt), len(data)))
                rt_fail.append((fid, len(data), len(rebuilt), hex(diff_pos)))

            manifest.append({
                "fid": fid,
                "n_offs": parsed["n_offs"],
                "line_count": len(parsed["lines"]),
                "orig_size": len(data),
                "bc_refs": len(parsed["bc_refs"]),
                "lines": file_line_refs,
            })

    print(f"[KSTS] Processed {len(manifest)} KSTS files: {total_lines} total lines, {len(unique_list)} unique lines, {total_bc_refs} bytecode 0x03 refs")
    print(f"[KSTS] Null-op byte-for-byte round-trip: {rt_ok}/{len(manifest)} exact matches!")
    if rt_fail:
        print(f"[KSTS] FAILURES: {rt_fail[:10]}")
    return unique_list, manifest, rt_ok == len(manifest)


def main():
    os.makedirs(common.TRANS_DIR, exist_ok=True)
    entries = common.get_iso_entries(common.ORIG_ISO)
    elf = common.read_iso_file(common.ORIG_ISO, "/SLPM_656.80;1", entries)
    assert len(elf) == common.ELF_EXPECTED_SIZE, f"Unexpected ELF size: {len(elf)}"
    tables = common.load_glyph_tables(elf)
    print(f"[FONT] Loaded {len(tables['glyph_to_sjis'])} SJIS glyphs, {len(tables['ascii_to_glyph'])} ASCII glyphs, VWF space={tables['vwf'][0]}")

    elf_strings = extract_elf_strings(elf)
    elf_out = os.path.join(common.TRANS_DIR, "elf_strings.json")
    with open(elf_out, "w", encoding="utf-8") as f:
        json.dump(elf_strings, f, ensure_ascii=False, indent=2)
    print(f"[ELF] Saved {elf_out}")

    unique_list, manifest, rt_all_ok = extract_ksts_all(common.ORIG_ISO, entries, tables)
    with open(os.path.join(common.TRANS_DIR, "ksts_unique.json"), "w", encoding="utf-8") as f:
        json.dump(unique_list, f, ensure_ascii=False, indent=2)
    with open(os.path.join(common.TRANS_DIR, "ksts_manifest.json"), "w", encoding="utf-8") as f:
        json.dump(manifest, f, ensure_ascii=False)
    print(f"[KSTS] Saved ksts_unique.json and ksts_manifest.json")

    if not rt_all_ok:
        sys.exit(2)


if __name__ == "__main__":
    main()
