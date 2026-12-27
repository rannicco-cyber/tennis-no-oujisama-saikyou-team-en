import argparse
import datetime
import json
import os
import re
import shutil
import struct
import subprocess
import sys
from collections import defaultdict

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import common
import jpfl_interp_patch
import name14_patch
import verify_iso

ELF_STRS_PATH = os.path.join(common.TRANS_DIR, "elf_strings.json")
ELF_TR_PATH = os.path.join(common.TRANS_DIR, "elf_translations.json")
ELF_U16_STRS_PATH = os.path.join(common.TRANS_DIR, "elf_u16_strings.json")
ELF_U16_TR_PATH = os.path.join(common.TRANS_DIR, "elf_u16_translations.json")
KSTS_TR_PATH = os.path.join(common.TRANS_DIR, "ksts_translations.json")
KSTS_CHOICES_PATH = os.path.join(common.TRANS_DIR, "ksts_choices.json")
KSTS_MANIFEST_PATH = os.path.join(common.TRANS_DIR, "ksts_manifest.json")
GFX_PATCHED_DIR = os.path.join(common.TRANS_DIR, "gfx_patched")
GFX_NAME_RE = re.compile(r"^(TXDT|JPFL)_(\d+)\.bin$")

# UDF 1.02 verified sector numbers in original ISO
UDF_MAIN_PD_SEC = 34
UDF_RES_PD_SEC = 50
UDF_PART_START = 277
UDF_AVDP_SEC = 256
UDF_ORIG_BACKUP_AVDP = 709391
UDF_PROJECT_BIN_FE_SEC = 301
UDF_ELF_FE_SEC = common.UDF_ELF_FE_SEC

# Verified heap-start references in SLPM_656.80 shifted from 0x005BF900 -> ELF_NEW_HEAP_START (0x00640000)
ELF_HEAP_PATCHES = [
    (common.v2f(0x001001D0), 0x3C04005C, 0x3C040000 | (common.ELF_NEW_HEAP_START >> 16), "CRT0 SetupHeap lui"),
    (common.v2f(0x001001D8), 0x2484F900, 0x24840000 | (common.ELF_NEW_HEAP_START & 0xFFFF), "CRT0 SetupHeap addiu"),
    (common.v2f(0x001955C4), 0x3C02005C, 0x3C020000 | (common.ELF_NEW_HEAP_START >> 16), "Allocator init lui"),
    (common.v2f(0x001955CC), 0x2442F900, 0x24420000 | (common.ELF_NEW_HEAP_START & 0xFFFF), "Allocator init addiu"),
    (0x3C6FC4, 0x005BF900, common.ELF_NEW_HEAP_START, "libkernl _end"),
]


def udf_crc(data: bytes) -> int:
    crc = 0
    for b in data:
        crc ^= b << 8
        for _ in range(8):
            if crc & 0x8000:
                crc = ((crc << 1) ^ 0x1021) & 0xFFFF
            else:
                crc = (crc << 1) & 0xFFFF
    return crc


def finalize_udf_sector(sec: bytearray, tag_loc: int) -> bytes:
    common.check(len(sec) == common.SECTOR_SIZE, f"UDF sector length {len(sec)} != {common.SECTOR_SIZE}")
    struct.pack_into("<I", sec, 12, tag_loc)
    crclen = struct.unpack_from("<H", sec, 10)[0]
    crc = udf_crc(bytes(sec[16:16 + crclen]))
    struct.pack_into("<H", sec, 8, crc)
    ck = (sum(sec[0:4]) + sum(sec[5:16])) & 0xFF
    sec[4] = ck
    return bytes(sec)


def coalesce_intervals(intervals):
    if not intervals:
        return []
    intervals = sorted(intervals)
    merged = [list(intervals[0])]
    for s, e in intervals[1:]:
        if s <= merged[-1][1]:
            if e > merged[-1][1]:
                merged[-1][1] = e
        else:
            merged.append([s, e])
    return merged


def vaddr_hi(va: int) -> int:
    return ((va >> 16) + (1 if (va & 0x8000) else 0)) & 0xFFFF


def relocate_elf_strings(elf: bytearray, elf_strs: list, elf_tr: dict, tables: dict):
    """Write in-place ELF SJIS strings and relocate overflowing ones within capped 8-byte slots."""
    # Track shared lui instructions across all code_refs
    lui_users = defaultdict(set)
    for x in elf_strs:
        for lui_s, _ in x["code_refs"]:
            lui_users[int(lui_s, 16)].add(x["id"])

    # Partition into in-place vs relocated
    in_place = []
    reloc = []
    free_intervals = []  # [start_off, end_off_excl)

    for x in elf_strs:
        eid = x["id"]
        en = elf_tr[eid]["en"]
        en_bytes = common.encode_elf_bytes(en, tables)
        own_slot_size = ((x["orig_bytes_len"] + 1 + 7) // 8) * 8
        capped_safe = min(x["safe_slot_bytes"], own_slot_size - 1)
        slot_start = x["file_off"]
        slot_end = slot_start + capped_safe + 1  # exclusive (includes null byte)

        if len(en_bytes) <= capped_safe:
            in_place.append((x, en_bytes))
            # Zero-out whole slot first; trailing bytes become allocatable slack
            free_start = slot_start + len(en_bytes) + 1
            if free_start < slot_end:
                free_intervals.append((free_start, slot_end))
        else:
            if not x["data_ptrs"] and not x["code_refs"]:
                raise RuntimeError(f"ELF string {eid} overflows slot with no refs: {en!r}")
            reloc.append((x, en_bytes))
            free_intervals.append((slot_start, slot_end))

    # Zero all vacated/trailing bytes (never touch anything outside capped 8-byte slot!)
    for s, e in free_intervals:
        elf[s:e] = b"\x00" * (e - s)

    # Write in-place strings
    for x, en_bytes in in_place:
        pos = x["file_off"]
        elf[pos:pos + len(en_bytes)] = en_bytes
        elf[pos + len(en_bytes)] = 0

    # Coalesce free slack pool
    pool = coalesce_intervals(free_intervals)
    # Sort reloc largest-first (first-fit decreasing) for optimal packing
    # First place strings with shared lui (must match original hi)
    def must_match_hi(x):
        for lui_s, _ in x["code_refs"]:
            if len(lui_users[int(lui_s, 16)]) > 1:
                return vaddr_hi(int(x["vaddr"], 16))
        return None

    reloc.sort(key=lambda t: (0 if must_match_hi(t[0]) is not None else 1, -len(t[1])))

    def alloc_slot(need_len: int, req_hi=None) -> int:
        for i, (s, e) in enumerate(pool):
            if req_hi is None:
                if e - s >= need_len:
                    pool[i][0] = s + need_len
                    return s
            else:
                # Find sub-position within [s, e) whose vaddr_hi == req_hi
                for cand in range(s, e - need_len + 1):
                    if vaddr_hi(common.f2v(cand)) == req_hi:
                        # Split interval if needed
                        if cand == s:
                            pool[i][0] = s + need_len
                        else:
                            pool[i] = [s, cand]
                            if cand + need_len < e:
                                pool.insert(i + 1, [cand + need_len, e])
                        return cand
        raise RuntimeError(f"Out of ELF slack space allocating {need_len} bytes (req_hi={req_hi})")

    reloc_map = {}
    for x, en_bytes in reloc:
        need = len(en_bytes) + 1
        req_hi = must_match_hi(x)
        new_off = alloc_slot(need, req_hi=req_hi)
        new_va = common.f2v(new_off)
        elf[new_off:new_off + len(en_bytes)] = en_bytes
        elf[new_off + len(en_bytes)] = 0
        reloc_map[x["id"]] = (new_off, new_va)

        # Update all 32-bit data pointers
        for dp_s in x["data_ptrs"]:
            dp_off = int(dp_s, 16)
            old_val = struct.unpack_from("<I", elf, dp_off)[0]
            common.check(old_val == int(x["vaddr"], 16), f"data_ptr mismatch at {dp_s}: {hex(old_val)} != {x['vaddr']}")
            struct.pack_into("<I", elf, dp_off, new_va)

        # Update all MIPS lui/addiu pairs
        new_hi = vaddr_hi(new_va)
        new_lo = new_va & 0xFFFF
        for lui_s, addiu_s in x["code_refs"]:
            lui_off = int(lui_s, 16)
            addiu_off = int(addiu_s, 16)
            w_lui = struct.unpack_from("<I", elf, lui_off)[0]
            w_add = struct.unpack_from("<I", elf, addiu_off)[0]
            old_hi = w_lui & 0xFFFF
            if len(lui_users[lui_off]) > 1:
                common.check(new_hi == old_hi, f"Shared lui {lui_s} changed hi {hex(old_hi)} -> {hex(new_hi)}")
            else:
                struct.pack_into("<I", elf, lui_off, (w_lui & 0xFFFF0000) | new_hi)
            struct.pack_into("<I", elf, addiu_off, (w_add & 0xFFFF0000) | new_lo)

    leftover_slack = sum(e - s for s, e in pool)
    return reloc_map, len(in_place), len(reloc), leftover_slack


def patch_elf(orig_elf: bytes, tables: dict) -> bytes:
    elf = bytearray(orig_elf)
    with open(ELF_STRS_PATH, encoding="utf-8") as f:
        elf_strs = json.load(f)
    with open(ELF_TR_PATH, encoding="utf-8") as f:
        elf_tr = json.load(f)

    reloc_map, n_in_place, n_reloc, leftover_slack = relocate_elf_strings(elf, elf_strs, elf_tr, tables)

    # Patch VWF space (0x0000) left_bearing byte at v=0x0048EBC0 (f=0x38EC40) from 20 -> EN_SPACE_WIDTH
    vwf_space_off = common.v2f(common.VWF_TABLE_VADDR)
    common.check(elf[vwf_space_off] == common.ORIG_SPACE_WIDTH, f"Unexpected VWF space width: {elf[vwf_space_off]}")
    elf[vwf_space_off] = common.EN_SPACE_WIDTH

    # Apply verified MIPS font-engine patches (default VWF+DropShadow ON, tracking, row height)
    font_patches = common.get_elf_font_patches()
    for va, orig_w, new_w, label in font_patches:
        foff = common.v2f(va)
        cur_w = struct.unpack_from("<I", elf, foff)[0]
        common.check(cur_w == orig_w, f"ELF patch mismatch @ 0x{va:08X} ({label}): got 0x{cur_w:08X}, expected 0x{orig_w:08X}")
        struct.pack_into("<I", elf, foff, new_w)
        print(f"  [ELF-FONT] 0x{va:08X}: 0x{orig_w:08X} -> 0x{new_w:08X} ({label})")

    common.check(len(elf) == common.ELF_EXPECTED_SIZE, f"Unexpected patched ELF base size: {len(elf)} != {common.ELF_EXPECTED_SIZE}")
    print(
        f"[ELF-PATCH] In-place={n_in_place}, Relocated={n_reloc}, "
        f"Unused slack remaining={leftover_slack} bytes, "
        f"VWF space={common.ORIG_SPACE_WIDTH}->{common.EN_SPACE_WIDTH}, "
        f"font_patches={len(font_patches)}"
    )

    # Save relocation map in build/ so the git working tree stays clean
    os.makedirs(common.WORK_DIR, exist_ok=True)
    with open(os.path.join(common.WORK_DIR, "elf_reloc_map.json"), "w", encoding="utf-8") as f:
        json.dump({k: [v[0], f"0x{v[1]:08X}"] for k, v in reloc_map.items()}, f, indent=2)

    # Relocate all translated u16 glyph strings into repurposed PH[1] at 0x005C0000
    with open(ELF_U16_STRS_PATH, encoding="utf-8") as f:
        u16_strs = json.load(f)
    with open(ELF_U16_TR_PATH, encoding="utf-8") as f:
        u16_tr = json.load(f)

    # Align new PH[1] file offset to 0x80 (matches p_align=0x80 and 0x005C0000 % 0x80 == 0)
    new_seg_off = (len(elf) + 0x7F) & ~0x7F
    if new_seg_off > len(elf):
        elf.extend(b"\x00" * (new_seg_off - len(elf)))

    u16_pool = bytearray()
    u16_reloc_map = {}
    for rec in u16_strs:
        uid = rec["id"]
        en = u16_tr[uid]["en"]
        gs = common.encode_text_to_glyphs(en, tables, prefer_ascii=True, add_term=True)
        raw = struct.pack(f"<{len(gs)}H", *gs)
        rel_off = len(u16_pool)
        new_va = common.ELF_U16_SEG_VADDR + rel_off
        new_foff = new_seg_off + rel_off
        u16_pool.extend(raw)
        if len(u16_pool) % 4 != 0:
            u16_pool.extend(b"\x00" * (4 - (len(u16_pool) % 4)))
        u16_reloc_map[uid] = [new_foff, f"0x{new_va:08X}"]

        orig_va = int(rec["vaddr"], 16)
        for dp_s in rec["data_ptrs"]:
            dp_off = int(dp_s, 16)
            if dp_off < common.ELF_DATA_PTR_MIN_FOFF:
                continue  # instruction word, not a pointer
            old_val = struct.unpack_from("<I", elf, dp_off)[0]
            common.check(old_val == orig_va, f"u16 data_ptr mismatch for {uid} at {dp_s}: 0x{old_val:08X} != 0x{orig_va:08X}")
            struct.pack_into("<I", elf, dp_off, new_va)

    u16_end_off = len(u16_pool)
    jpfl_code_rel = common.ELF_JPFL_CODE_VADDR - common.ELF_U16_SEG_VADDR
    jpfl_seg_sz = common.ELF_JPFL_SEG_END_VADDR - common.ELF_U16_SEG_VADDR
    ph1_total_sz = common.ELF_PH1_END_VADDR - common.ELF_U16_SEG_VADDR
    common.check(
        u16_end_off <= jpfl_code_rel,
        f"u16 pool overlaps JPFL code cave: 0x{u16_end_off:X} > 0x{jpfl_code_rel:X}",
    )
    jpfl_blob, jpfl_patches = jpfl_interp_patch.build_jpfl_interp_blob()
    no_vwf_rel = common.ELF_NO_VWF_HELPER_VADDR - common.ELF_U16_SEG_VADDR
    no_vwf_blob, no_vwf_patches = common.get_elf_no_vwf_helper()
    name14_rel = common.ELF_NAME14_CODE_VADDR - common.ELF_U16_SEG_VADDR
    name14_blob, name14_patches = name14_patch.build_name14_blob()
    scout_bio_rel = common.ELF_SCOUT_BIO_HELPER_VADDR - common.ELF_U16_SEG_VADDR
    scout_bio_blob, scout_bio_patches = common.get_elf_scout_bio_helper()
    font_glyph_rel = common.ELF_FONT_GLYPH_PATCH_VADDR - common.ELF_U16_SEG_VADDR
    font_glyph_blob, font_glyph_tbl_patches, font_glyph_vwf_patches = common.get_elf_font_glyph_patches()
    common.check(
        jpfl_code_rel + len(jpfl_blob) <= no_vwf_rel,
        f"JPFL code cave overlaps no-VWF helper: 0x{jpfl_code_rel + len(jpfl_blob):X} > 0x{no_vwf_rel:X}",
    )
    common.check(
        no_vwf_rel + len(no_vwf_blob) <= name14_rel,
        f"no-VWF helper overlaps name14 code cave: 0x{no_vwf_rel + len(no_vwf_blob):X} > 0x{name14_rel:X}",
    )
    common.check(
        name14_rel + len(name14_blob) <= scout_bio_rel,
        f"name14 code cave overlaps scout bio helper: 0x{name14_rel + len(name14_blob):X} > 0x{scout_bio_rel:X}",
    )
    common.check(
        scout_bio_rel + len(scout_bio_blob) <= (common.ELF_JPFL_TBL_VADDR - common.ELF_U16_SEG_VADDR),
        "scout bio helper overlaps JPFL sprite table",
    )
    common.check(
        jpfl_seg_sz <= font_glyph_rel,
        f"font glyph patch overlaps JPFL sprite table: 0x{font_glyph_rel:X} < 0x{jpfl_seg_sz:X}",
    )
    common.check(
        font_glyph_rel + len(font_glyph_blob) <= ph1_total_sz,
        f"font glyph patch overflows PH[1]: 0x{font_glyph_rel + len(font_glyph_blob):X} > 0x{ph1_total_sz:X}",
    )
    u16_pool.extend(b"\x00" * (jpfl_code_rel - len(u16_pool)))
    u16_pool.extend(jpfl_blob)
    u16_pool.extend(b"\x00" * (no_vwf_rel - len(u16_pool)))
    u16_pool.extend(no_vwf_blob)
    u16_pool.extend(b"\x00" * (name14_rel - len(u16_pool)))
    u16_pool.extend(name14_blob)
    u16_pool.extend(b"\x00" * (scout_bio_rel - len(u16_pool)))
    u16_pool.extend(scout_bio_blob)
    u16_pool.extend(b"\x00" * (jpfl_seg_sz - len(u16_pool)))  # zeros 0x00612000..0x00619FFF table
    u16_pool.extend(b"\x00" * (font_glyph_rel - len(u16_pool)))
    u16_pool.extend(font_glyph_blob)
    u16_pool.extend(b"\x00" * (ph1_total_sz - len(u16_pool)))
    common.check(
        len(u16_pool) == ph1_total_sz <= common.ELF_U16_SEG_MAX_SIZE,
        f"PH[1] segment size invalid: {len(u16_pool)} (expected {ph1_total_sz}, max {common.ELF_U16_SEG_MAX_SIZE})",
    )
    elf.extend(u16_pool)

    # Apply JPFL 60 FPS sub-frame interpolation hooks
    for va, orig_w, new_w, label in jpfl_patches:
        foff = common.v2f(va)
        cur_w = struct.unpack_from("<I", elf, foff)[0]
        common.check(cur_w == orig_w, f"JPFL hook mismatch @ 0x{va:08X} ({label}): got 0x{cur_w:08X}, expected 0x{orig_w:08X}")
        struct.pack_into("<I", elf, foff, new_w)
    print(f"  [ELF-JPFL60] Code cave {len(jpfl_blob)} B @ 0x{common.ELF_JPFL_CODE_VADDR:08X}, table 32 KB @ 0x{common.ELF_JPFL_TBL_VADDR:08X}, {len(jpfl_patches)} hooks applied")

    # Apply no-VWF wrapper hooks for fixed-width Name/Password Entry grids and slot boxes
    for va, orig_w, new_w, label in no_vwf_patches:
        foff = common.v2f(va)
        cur_w = struct.unpack_from("<I", elf, foff)[0]
        common.check(cur_w == orig_w, f"no-VWF hook mismatch @ 0x{va:08X} ({label}): got 0x{cur_w:08X}, expected 0x{orig_w:08X}")
        struct.pack_into("<I", elf, foff, new_w)
    print(f"  [ELF-NOVWF] Helper {len(no_vwf_blob)} B @ 0x{common.ELF_NO_VWF_HELPER_VADDR:08X}, {len(no_vwf_patches)} hooks applied")

    # Apply save-compatible 14-char packed-ASCII Name Entry patches
    for va, orig_w, new_w, label in name14_patches:
        foff = common.v2f(va)
        cur_w = struct.unpack_from("<I", elf, foff)[0]
        common.check(cur_w == orig_w, f"name14 hook mismatch @ 0x{va:08X} ({label}): got 0x{cur_w:08X}, expected 0x{orig_w:08X}")
        struct.pack_into("<I", elf, foff, new_w)
    print(f"  [ELF-NAME14] Code cave {len(name14_blob)} B @ 0x{common.ELF_NAME14_CODE_VADDR:08X}, {len(name14_patches)} patches applied")

    # Apply patched comma/period font glyph table offsets and VWF metrics
    for va, orig_u32, new_u32, label in font_glyph_tbl_patches:
        foff = common.v2f(va)
        cur_u32 = struct.unpack_from("<I", elf, foff)[0]
        common.check(cur_u32 == orig_u32, f"Font glyph table mismatch @ 0x{va:08X} ({label}): got 0x{cur_u32:08X}, expected 0x{orig_u32:08X}")
        struct.pack_into("<I", elf, foff, new_u32)
    for va, orig_b, new_b, label in font_glyph_vwf_patches:
        foff = common.v2f(va)
        cur_b = bytes(elf[foff:foff + len(orig_b)])
        common.check(cur_b == orig_b, f"Font glyph VWF mismatch @ 0x{va:08X} ({label}): got {cur_b.hex()}, expected {orig_b.hex()}")
        elf[foff:foff + len(new_b)] = new_b
    print(
        f"  [ELF-GLYPH] Patched glyphs {len(font_glyph_blob)} B @ 0x{common.ELF_FONT_GLYPH_PATCH_VADDR:08X}, "
        f"{len(font_glyph_tbl_patches)} tbl + {len(font_glyph_vwf_patches)} vwf patches"
    )

    # Apply Scout Menu bio 0.85x scale helper & status y-offset patches
    for va, orig_w, new_w, label in scout_bio_patches:
        foff = common.v2f(va)
        cur_w = struct.unpack_from("<I", elf, foff)[0]
        common.check(cur_w == orig_w, f"Scout bio hook mismatch @ 0x{va:08X} ({label}): got 0x{cur_w:08X}, expected 0x{orig_w:08X}")
        struct.pack_into("<I", elf, foff, new_w)
    print(f"  [ELF-SCOUTBIO] Helper {len(scout_bio_blob)} B @ 0x{common.ELF_SCOUT_BIO_HELPER_VADDR:08X}, {len(scout_bio_patches)} patches applied")

    # Patch heap-start references from 0x005BF900 -> ELF_NEW_HEAP_START (0x00640000)
    for foff, orig_w, new_w, label in ELF_HEAP_PATCHES:
        cur_w = struct.unpack_from("<I", elf, foff)[0]
        common.check(cur_w == orig_w, f"Heap patch mismatch @ f=0x{foff:X} ({label}): got 0x{cur_w:08X}, expected 0x{orig_w:08X}")
        struct.pack_into("<I", elf, foff, new_w)
        print(f"  [ELF-HEAP] f=0x{foff:X}: 0x{orig_w:08X} -> 0x{new_w:08X} ({label})")

    # Verify ELF32 headers and repurpose PH[1] (offset 0x54) and SH[5]
    e_phoff = struct.unpack_from("<I", elf, 0x1C)[0]
    e_shoff = struct.unpack_from("<I", elf, 0x20)[0]
    e_phentsize, e_phnum, e_shentsize, e_shnum = struct.unpack_from("<HHHH", elf, 0x2A)
    common.check(e_phoff == 0x34 and e_phentsize == 32 and e_phnum == 2, f"Unexpected ELF program header layout: {(e_phoff, e_phentsize, e_phnum)}")
    common.check(e_shentsize == 40 and e_shnum >= 6, f"Unexpected ELF section header layout: {(e_shentsize, e_shnum)}")
    ph1_off = e_phoff + e_phentsize
    old_ph1 = struct.unpack_from("<IIIIIIII", elf, ph1_off)
    common.check(old_ph1[0] == 1 and old_ph1[2] == 0x005BF900 and old_ph1[4] == 0 and old_ph1[5] == 0, f"Unexpected PH[1]: {old_ph1}")
    struct.pack_into(
        "<IIIIIIII", elf, ph1_off,
        1,                            # p_type = PT_LOAD
        new_seg_off,                  # p_offset
        common.ELF_U16_SEG_VADDR,     # p_vaddr
        common.ELF_U16_SEG_VADDR,     # p_paddr
        len(u16_pool),                # p_filesz
        len(u16_pool),                # p_memsz
        7,                            # p_flags = PF_R | PF_W | PF_X
        0x80,                         # p_align
    )
    sh5_off = e_shoff + 5 * e_shentsize
    sh5_addr = struct.unpack_from("<I", elf, sh5_off + 12)[0]
    common.check(sh5_addr == 0x005BF900, f"Unexpected SH[5] sh_addr: 0x{sh5_addr:08X}")
    struct.pack_into("<III", elf, sh5_off + 12, common.ELF_U16_SEG_VADDR, new_seg_off, len(u16_pool))

    with open(os.path.join(common.WORK_DIR, "elf_u16_reloc_map.json"), "w", encoding="utf-8") as f:
        json.dump(u16_reloc_map, f, indent=2)
    print(
        f"[ELF-U16] Relocated {len(u16_strs)} u16 strings into PH[1] "
        f"@ v=0x{common.ELF_U16_SEG_VADDR:08X} f=0x{new_seg_off:X} "
        f"size={len(u16_pool)} bytes ({len(u16_pool)/1024:.1f} KB / {common.ELF_U16_SEG_MAX_SIZE/1024:.0f} KB), "
        f"heap shifted -> 0x{common.ELF_NEW_HEAP_START:08X}, final ELF={len(elf)} bytes"
    )

    return bytes(elf)


def rebuild_project_bin(orig_iso_path: str, entries: dict, tables: dict, out_pb_path: str) -> dict:
    with open(KSTS_TR_PATH, encoding="utf-8") as f:
        ksts_tr = json.load(f)
    with open(KSTS_CHOICES_PATH, encoding="utf-8") as f:
        ksts_choices = json.load(f)
    with open(KSTS_MANIFEST_PATH, encoding="utf-8") as f:
        manifest = json.load(f)
    manifest_by_fid = {m["fid"]: m for m in manifest}
    choices_by_fid = defaultdict(dict)
    for rec in ksts_choices:
        cfid = int(rec["fid"])
        coff = int(rec["sec1_off"])
        common.check(cfid in manifest_by_fid, f"ksts_choices fid={cfid} not in ksts_manifest.json")
        common.check(coff not in choices_by_fid[cfid], f"Duplicate ksts_choices entry fid={cfid} sec1_off=0x{coff:X}")
        choices_by_fid[cfid][coff] = tuple(
            common.encode_text_to_glyphs(rec["en"], tables, prefer_ascii=True, add_term=True)
        )
    choices_applied = 0

    gfx_by_fid = {}
    if os.path.isdir(GFX_PATCHED_DIR):
        for fname in sorted(os.listdir(GFX_PATCHED_DIR)):
            m = GFX_NAME_RE.match(fname)
            if not m:
                continue
            kind, fid_s = m.group(1), m.group(2)
            fid_i = int(fid_s)
            common.check(fid_i not in gfx_by_fid, f"Duplicate patched gfx for fid={fid_i}")
            gfx_by_fid[fid_i] = (kind, os.path.join(GFX_PATCHED_DIR, fname))
    expected_gfx = common.get_expected_gfx_fids()
    actual_gfx = {fid: kind for fid, (kind, _) in gfx_by_fid.items()}
    missing_gfx = sorted(set(expected_gfx) - set(actual_gfx))
    extra_gfx = sorted(set(actual_gfx) - set(expected_gfx))
    bad_kind_gfx = sorted(fid for fid in (set(expected_gfx) & set(actual_gfx)) if actual_gfx[fid] != expected_gfx[fid])
    common.check(
        not missing_gfx and not extra_gfx and not bad_kind_gfx,
        f"Incomplete/mismatched patched graphics in {GFX_PATCHED_DIR} "
        f"(found={len(actual_gfx)}, expected={len(expected_gfx)}, "
        f"missing={len(missing_gfx)} {missing_gfx[:10]}, extra={len(extra_gfx)} {extra_gfx[:10]}, "
        f"wrong_kind={len(bad_kind_gfx)} {bad_kind_gfx[:10]}). Run: py tools\\gfx_render.py",
    )
    gfx_manifest = common.verify_gfx_render_manifest(GFX_PATCHED_DIR)
    overlap = set(gfx_by_fid) & set(manifest_by_fid)
    common.check(not overlap, f"Patched graphics overlap KSTS fids: {sorted(overlap)[:10]}")

    pb_entry = entries["/PROJECT.BIN;1"]
    pb_base = pb_entry["lba"] * common.SECTOR_SIZE

    rebuilt_ksts_sizes = []
    patched_gfx_stats = []
    with open(orig_iso_path, "rb") as src:
        src.seek(pb_base)
        pb_meta = common.parse_project_bin(src.read(common.PB_DATA_START))
        hdr = bytearray(pb_meta["hdr"])
        ptr_tbl = pb_meta["ptr_tbl"]
        recs = [list(r) for r in pb_meta["recs"]]
        order_tbl = bytearray(pb_meta["order_tbl"])
        order_pairs = pb_meta["order_pairs"]

        cur_sector = 0
        with open(out_pb_path, "wb") as dst:
            # Reserve space for header + tables (0x1C800 bytes)
            dst.write(b"\x00" * common.PB_DATA_START)

            for idx, (fid, orig_sec) in enumerate(order_pairs):
                orig_size = recs[fid][6]
                src.seek(pb_base + common.PB_DATA_START + orig_sec * common.SECTOR_SIZE)
                data = src.read(orig_size)

                if fid in manifest_by_fid:
                    m = manifest_by_fid[fid]
                    parsed = common.parse_ksts(data)
                    common.check(len(parsed["lines"]) == len(m["lines"]), f"fid={fid} line count mismatch")
                    new_glyph_lines = []
                    for (orig_rel_off, _), (man_off, uid) in zip(parsed["lines"], m["lines"]):
                        common.check(orig_rel_off == man_off, f"fid={fid} offset mismatch")
                        en = ksts_tr[uid]
                        gs = tuple(common.encode_text_to_glyphs(en, tables, prefer_ascii=True, add_term=True))
                        new_glyph_lines.append(gs)
                    fid_choices = choices_by_fid.get(fid, {})
                    out_data = common.rebuild_ksts(
                        parsed, new_glyph_lines, preserve_pad=None, new_sec1_strings=fid_choices
                    )
                    choices_applied += len(fid_choices)
                    rebuilt_ksts_sizes.append((fid, len(data), len(out_data)))
                    if len(out_data) > 8 * 1024 * 1024:
                        raise RuntimeError(f"Rebuilt KSTS fid={fid} exceeded 8 MB safety cap: {len(out_data)} bytes!")
                elif fid in gfx_by_fid:
                    kind, gpath = gfx_by_fid[fid]
                    with open(gpath, "rb") as gf:
                        out_data = gf.read()
                    expected_magic = kind.encode("ascii")
                    common.check(
                        out_data[:4] == expected_magic,
                        f"fid={fid} patched magic {out_data[:4]!r} != {expected_magic!r}",
                    )
                    common.check(
                        data[:4] == expected_magic,
                        f"fid={fid} original magic {data[:4]!r} != {expected_magic!r}",
                    )
                    patched_gfx_stats.append((fid, kind, len(data), len(out_data)))
                else:
                    out_data = data

                new_size = len(out_data)
                new_nsectors = (new_size + common.SECTOR_SIZE - 1) // common.SECTOR_SIZE
                pad_len = new_nsectors * common.SECTOR_SIZE - new_size

                dst.write(out_data)
                if pad_len:
                    dst.write(b"\x00" * pad_len)

                recs[fid][2] = new_nsectors
                recs[fid][6] = new_size
                struct.pack_into("<II", order_tbl, 8 + idx * 8, fid, cur_sector)
                cur_sector += new_nsectors

            # Serialize updated records table
            rec_tbl = bytearray(pb_meta["rec_tbl"])
            for fid, r in enumerate(recs):
                struct.pack_into("<7I", rec_tbl, fid * common.PB_REC_SIZE, *r)

            # Write header + ptr_tbl + rec_tbl + order_tbl + gap padding
            dst.seek(0)
            dst.write(hdr)
            dst.write(ptr_tbl)
            # Zero gap between ptr_tbl end (0x4000) if needed
            pos_now = common.PB_HDR_SIZE + len(ptr_tbl)
            if pos_now < common.PB_REC_TBL_OFF:
                dst.write(b"\x00" * (common.PB_REC_TBL_OFF - pos_now))
            dst.write(rec_tbl)
            dst.write(order_tbl)

    new_pb_bytes = os.path.getsize(out_pb_path)
    new_pb_sectors = new_pb_bytes // common.SECTOR_SIZE
    common.check(new_pb_bytes % common.SECTOR_SIZE == 0, f"PROJECT.BIN size not sector-aligned: {new_pb_bytes}")
    rebuilt_ksts_sizes.sort(key=lambda t: -t[2])
    n_txdt = sum(1 for _, k, _, _ in patched_gfx_stats if k == "TXDT")
    n_jpfl = sum(1 for _, k, _, _ in patched_gfx_stats if k == "JPFL")
    gfx_orig_tot = sum(osz for _, _, osz, _ in patched_gfx_stats)
    gfx_new_tot = sum(nsz for _, _, _, nsz in patched_gfx_stats)
    print(
        f"[PB-REPACK] Rebuilt {len(rebuilt_ksts_sizes)} KSTS files ({choices_applied} choices translated). "
        f"Injected {len(patched_gfx_stats)} patched graphics ({n_txdt} TXDT, {n_jpfl} JPFL): "
        f"{gfx_orig_tot} -> {gfx_new_tot} bytes (delta {gfx_new_tot - gfx_orig_tot:+d} bytes). "
        f"PROJECT.BIN: {pb_entry['size']} -> {new_pb_bytes} bytes ({pb_entry['size']//2048} -> {new_pb_sectors} sectors)"
    )
    print("  Top 5 largest rebuilt KSTS files:")
    for fid, osz, nsz in rebuilt_ksts_sizes[:5]:
        print(f"    fid={fid:4d}: {osz:7d} -> {nsz:7d} bytes ({nsz/1024/1024:.2f} MB)")
    return {"size": new_pb_bytes, "sectors": new_pb_sectors, "gfx_inputs": gfx_manifest}


def write_en_iso(orig_iso: str, en_iso: str, entries: dict, patched_elf: bytes, pb_path: str, pb_info: dict):
    pb_entry = entries["/PROJECT.BIN;1"]
    elf_entry = entries["/SLPM_656.80;1"]
    orig_sectors = entries["__pvd__"]["vol_space_sectors"]
    orig_pb_sectors = (pb_entry["size"] + common.SECTOR_SIZE - 1) // common.SECTOR_SIZE
    orig_elf_sectors = (elf_entry["size"] + common.SECTOR_SIZE - 1) // common.SECTOR_SIZE
    new_elf_size = len(patched_elf)
    new_elf_sectors = (new_elf_size + common.SECTOR_SIZE - 1) // common.SECTOR_SIZE

    print(f"[ISO] Copying {orig_iso} -> {en_iso} ...")
    shutil.copyfile(orig_iso, en_iso)

    with open(en_iso, "r+b") as f:
        # 1. Place PROJECT.BIN and (if expanded) SLPM_656.80
        new_pb_size = pb_info["size"]
        new_pb_sectors = pb_info["sectors"]
        append_elf = new_elf_sectors > orig_elf_sectors
        if not append_elf:
            new_elf_lba = elf_entry["lba"]
            f.seek(new_elf_lba * common.SECTOR_SIZE)
            f.write(patched_elf)
            rem_elf = (orig_elf_sectors * common.SECTOR_SIZE) - new_elf_size
            if rem_elf > 0:
                f.write(b"\x00" * rem_elf)

        if new_pb_sectors <= orig_pb_sectors and not append_elf:
            new_pb_lba = pb_entry["lba"]
            print(f"[ISO] Writing PROJECT.BIN IN-PLACE at LBA {new_pb_lba}...")
            f.seek(new_pb_lba * common.SECTOR_SIZE)
            with open(pb_path, "rb") as pb_f:
                shutil.copyfileobj(pb_f, f, length=4 * 1024 * 1024)
            rem_bytes = (orig_pb_sectors - new_pb_sectors) * common.SECTOR_SIZE
            if rem_bytes > 0:
                f.write(b"\x00" * rem_bytes)
            new_total_sectors = orig_sectors
            new_last_sector = orig_sectors - 1
        else:
            # Append PROJECT.BIN (and expanded SLPM_656.80 if needed), followed by 1 backup AVDP sector
            new_pb_lba = orig_sectors
            cur_lba = new_pb_lba + new_pb_sectors
            if append_elf:
                new_elf_lba = cur_lba
                cur_lba += new_elf_sectors
            new_last_sector = cur_lba
            new_total_sectors = new_last_sector + 1
            print(f"[ISO] Appending PROJECT.BIN at LBA {new_pb_lba} ({new_pb_sectors} sec)"
                  + (f", SLPM_656.80 at LBA {new_elf_lba} ({new_elf_sectors} sec)" if append_elf else "")
                  + f" (new total sectors={new_total_sectors})...")
            f.seek(new_pb_lba * common.SECTOR_SIZE)
            with open(pb_path, "rb") as pb_f:
                shutil.copyfileobj(pb_f, f, length=4 * 1024 * 1024)
            if append_elf:
                f.seek(new_elf_lba * common.SECTOR_SIZE)
                f.write(patched_elf)
                pad_elf = (new_elf_sectors * common.SECTOR_SIZE) - new_elf_size
                if pad_elf > 0:
                    f.write(b"\x00" * pad_elf)
            # Write backup AVDP at new_last_sector
            f.seek(UDF_ORIG_BACKUP_AVDP * common.SECTOR_SIZE)
            backup_avdp = bytearray(f.read(common.SECTOR_SIZE))
            final_avdp = finalize_udf_sector(backup_avdp, new_last_sector)
            f.seek(new_last_sector * common.SECTOR_SIZE)
            f.write(final_avdp)

            # Update ISO9660 PVD Volume Space Size (LE + BE)
            f.seek(16 * common.SECTOR_SIZE)
            pvd = bytearray(f.read(common.SECTOR_SIZE))
            struct.pack_into("<I", pvd, 80, new_total_sectors)
            struct.pack_into(">I", pvd, 84, new_total_sectors)
            f.seek(16 * common.SECTOR_SIZE)
            f.write(pvd)

            # Update UDF Partition Descriptors (main sec 34, reserve sec 50)
            new_part_len = new_last_sector - UDF_PART_START
            for pd_sec in (UDF_MAIN_PD_SEC, UDF_RES_PD_SEC):
                f.seek(pd_sec * common.SECTOR_SIZE)
                pd = bytearray(f.read(common.SECTOR_SIZE))
                common.check(struct.unpack_from("<H", pd, 0)[0] == 5, f"Unexpected UDF PD tag at sector {pd_sec}")
                struct.pack_into("<I", pd, 192, new_part_len)
                f.seek(pd_sec * common.SECTOR_SIZE)
                f.write(finalize_udf_sector(pd, pd_sec))

        # 2. Update ISO9660 Root Directory entry for PROJECT.BIN;1
        f.seek(pb_entry["dir_lba"] * common.SECTOR_SIZE + pb_entry["dir_off"])
        rec = bytearray(f.read(pb_entry["rec_len"]))
        struct.pack_into("<I", rec, 2, new_pb_lba)
        struct.pack_into(">I", rec, 6, new_pb_lba)
        struct.pack_into("<I", rec, 10, new_pb_size)
        struct.pack_into(">I", rec, 14, new_pb_size)
        f.seek(pb_entry["dir_lba"] * common.SECTOR_SIZE + pb_entry["dir_off"])
        f.write(rec)

        # 3. Update ISO9660 Root Directory entry for SLPM_656.80;1
        f.seek(elf_entry["dir_lba"] * common.SECTOR_SIZE + elf_entry["dir_off"])
        erec = bytearray(f.read(elf_entry["rec_len"]))
        struct.pack_into("<I", erec, 2, new_elf_lba)
        struct.pack_into(">I", erec, 6, new_elf_lba)
        struct.pack_into("<I", erec, 10, new_elf_size)
        struct.pack_into(">I", erec, 14, new_elf_size)
        f.seek(elf_entry["dir_lba"] * common.SECTOR_SIZE + elf_entry["dir_off"])
        f.write(erec)

        # 4. Update UDF File Entry for PROJECT.BIN (sector 301) and SLPM_656.80 (sector 312)
        for fe_sec, f_size, f_sectors, f_lba in (
            (UDF_PROJECT_BIN_FE_SEC, new_pb_size, new_pb_sectors, new_pb_lba),
            (UDF_ELF_FE_SEC, new_elf_size, new_elf_sectors, new_elf_lba),
        ):
            f.seek(fe_sec * common.SECTOR_SIZE)
            fe = bytearray(f.read(common.SECTOR_SIZE))
            common.check(struct.unpack_from("<H", fe, 0)[0] == 261, f"Unexpected UDF FE tag at sector {fe_sec}")
            old_tloc = struct.unpack_from("<I", fe, 12)[0]
            ea_len, ad_len = struct.unpack_from("<II", fe, 168)
            common.check(ad_len == 8, f"Unexpected UDF FE allocation descriptor length at sector {fe_sec}: {ad_len}")
            struct.pack_into("<Q", fe, 56, f_size)
            struct.pack_into("<Q", fe, 64, f_sectors)
            struct.pack_into("<II", fe, 176 + ea_len, f_size, f_lba - UDF_PART_START)
            f.seek(fe_sec * common.SECTOR_SIZE)
            f.write(finalize_udf_sector(fe, old_tloc))

    final_sz = os.path.getsize(en_iso)
    common.check(final_sz == new_total_sectors * common.SECTOR_SIZE, f"ISO size mismatch: {final_sz} != {new_total_sectors * 2048}")
    print(f"[ISO] Built {en_iso} ({final_sz} bytes, {new_total_sectors} sectors).")


def _git_commit_hash() -> str:
    try:
        out = subprocess.check_output(
            ["git", "rev-parse", "HEAD"],
            cwd=common.PROJECT_ROOT,
            stderr=subprocess.DEVNULL,
            text=True,
        )
        return out.strip()
    except Exception:
        return "unknown"


def main():
    ap = argparse.ArgumentParser(description="Build translated English PS2 ISO transactionally with verification and manifest.")
    ap.add_argument("--orig-iso", default=common.ORIG_ISO, help="Path to original Japanese v2.01 ISO")
    ap.add_argument("--en-iso", default=common.EN_ISO, help="Output path for rebuilt English ISO")
    ap.add_argument("--skip-verify", action="store_true", help="Skip post-build verification before promoting temp ISO")
    ap.add_argument("--skip-orig-sha", action="store_true", help="Skip full 1.45 GB original ISO SHA-256 (still verifies ELF & PROJECT.BIN SHA-256)")
    ap.add_argument("--manifest", default=os.path.join(common.WORK_DIR, "build_manifest.json"), help="Output path for build manifest JSON")
    args = ap.parse_args()

    orig_iso = os.path.abspath(args.orig_iso)
    en_iso = os.path.abspath(args.en_iso)
    common.check(os.path.exists(orig_iso), f"Missing original ISO: {orig_iso}", FileNotFoundError)
    if os.path.normcase(orig_iso) == os.path.normcase(en_iso) or (
        os.path.exists(en_iso) and os.path.samefile(orig_iso, en_iso)
    ):
        raise ValueError(f"Output ISO path (--en-iso) must differ from source ISO: {en_iso}")
    tmp_iso = en_iso + ".tmp"
    if os.path.exists(tmp_iso) and os.path.samefile(orig_iso, tmp_iso):
        raise ValueError(f"Temporary output ISO path resolves to source ISO: {tmp_iso}")
    entries = common.get_iso_entries(orig_iso)
    print(f"[ISO] Verifying original source image: {orig_iso} ...")
    orig_info = common.verify_original_iso(orig_iso, entries, check_full_iso_sha=not args.skip_orig_sha)
    print(
        f"[ISO] Source verified: {orig_info['disc_serial']} v{orig_info['disc_version']} "
        f"(ELF sha256={orig_info['elf_sha256'][:12]}..., PROJECT.BIN sha256={orig_info['project_bin_sha256'][:12]}...)"
    )

    orig_elf = common.read_iso_file(orig_iso, f"/{common.ORIG_DISC_SERIAL};1", entries)
    tables = common.load_glyph_tables(orig_elf)

    patched_elf = patch_elf(orig_elf, tables)
    tmp_pb = os.path.join(common.WORK_DIR, "_rebuilt_project.bin")
    os.makedirs(os.path.dirname(tmp_pb), exist_ok=True)
    os.makedirs(os.path.dirname(en_iso), exist_ok=True)
    if os.path.exists(tmp_iso):
        os.remove(tmp_iso)

    verify_res = None
    try:
        pb_info = rebuild_project_bin(orig_iso, entries, tables, tmp_pb)
        write_en_iso(orig_iso, tmp_iso, entries, patched_elf, tmp_pb, pb_info)
        if not args.skip_verify:
            print(f"[ISO] Verifying temporary build: {tmp_iso} ...")
            verify_res = verify_iso.verify_iso(
                orig_iso=orig_iso,
                en_iso=tmp_iso,
                check_full_orig_sha=False,
                verbose=False,
            )
            c = verify_res["counts"]
            print(
                f"[ISO] Verification PASS: ELF SJIS={c['elf_sjis_strings']} (jp={c['elf_sjis_jp_leftover']}), "
                f"u16={c['elf_u16_strings']} (jp={c['elf_u16_jp_leftover']}), "
                f"KSTS={c['ksts_files']} (jp={c['ksts_jp_leftover_lines']}), "
                f"TXDT={c['txdt_files']}, JPFL={c['jpfl_files']}, "
                f"untouched={c['untouched_files_verified']}"
            )
        os.replace(tmp_iso, en_iso)
        print(f"[ISO] Atomically promoted -> {en_iso}")
    finally:
        if os.path.exists(tmp_pb):
            os.remove(tmp_pb)
        if os.path.exists(tmp_iso):
            os.remove(tmp_iso)

    en_iso_sha = common.sha256_file(en_iso)
    en_iso_size = os.path.getsize(en_iso)
    manifest = {
        "built_at_utc": datetime.datetime.now(datetime.timezone.utc).isoformat(),
        "git_commit": _git_commit_hash(),
        "disc_serial": common.ORIG_DISC_SERIAL,
        "disc_version": common.ORIG_DISC_VER,
        "source": orig_info,
        "gfx_inputs": pb_info["gfx_inputs"],
        "output": {
            "iso_path": en_iso,
            "iso_size": en_iso_size,
            "iso_sectors": en_iso_size // common.SECTOR_SIZE,
            "iso_sha256": en_iso_sha,
            "elf_size": len(patched_elf),
            "elf_sha256": common.sha256_bytes(patched_elf),
            "project_bin_size": pb_info["size"],
            "project_bin_sectors": pb_info["sectors"],
            "project_bin_sha256": verify_res["output"]["project_bin_sha256"] if verify_res else None,
        },
        "verification": {
            "status": verify_res["status"] if verify_res else "SKIPPED",
            "counts": verify_res["counts"] if verify_res else None,
        },
    }
    manifest_dir = os.path.dirname(os.path.abspath(args.manifest))
    os.makedirs(manifest_dir, exist_ok=True)
    with open(args.manifest, "w", encoding="utf-8") as mf:
        json.dump(manifest, mf, indent=2)
    print(f"[ISO] Wrote build manifest -> {args.manifest}")


if __name__ == "__main__":
    main()
