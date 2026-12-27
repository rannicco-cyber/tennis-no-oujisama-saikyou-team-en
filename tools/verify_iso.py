import argparse
import hashlib
import json
import os
import re
import struct
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import common
import gfx_codec
import jpfl_interp_patch
import name14_patch

ELF_STRS_PATH = os.path.join(common.TRANS_DIR, "elf_strings.json")
ELF_TR_PATH = os.path.join(common.TRANS_DIR, "elf_translations.json")
ELF_RELOC_PATH = os.path.join(common.WORK_DIR, "elf_reloc_map.json")
ELF_U16_STRS_PATH = os.path.join(common.TRANS_DIR, "elf_u16_strings.json")
ELF_U16_TR_PATH = os.path.join(common.TRANS_DIR, "elf_u16_translations.json")
ELF_U16_RELOC_PATH = os.path.join(common.WORK_DIR, "elf_u16_reloc_map.json")
KSTS_MANIFEST_PATH = os.path.join(common.TRANS_DIR, "ksts_manifest.json")
GFX_PATCHED_DIR = os.path.join(common.TRANS_DIR, "gfx_patched")
GFX_NAME_RE = re.compile(r"^(TXDT|JPFL)_(\d+)\.bin$")

JP_RE = re.compile(r"[\u3040-\u309F\u30A0-\u30FF\u4E00-\u9FFF]")
FMT_RE = re.compile(r"%[-+0-9.*]*[sdxXufc%]")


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


def verify_udf_sector(f, sec_no: int, expect_tag: int):
    f.seek(sec_no * common.SECTOR_SIZE)
    d = f.read(common.SECTOR_SIZE)
    tag, _, ck, _, _, crc, crclen, tloc = struct.unpack_from("<HHBBHHHI", d, 0)
    common.check(tag == expect_tag, f"sec {sec_no}: tag {tag} != {expect_tag}")
    common.check(((sum(d[0:4]) + sum(d[5:16])) & 0xFF) == ck, f"sec {sec_no}: bad tag checksum")
    common.check(udf_crc(d[16:16 + crclen]) == crc, f"sec {sec_no}: bad ECMA-167 CRC")
    return d


def verify_iso(
    orig_iso: str = None,
    en_iso: str = None,
    check_full_orig_sha: bool = True,
    verbose: bool = True,
) -> dict:
    orig_iso = orig_iso or common.ORIG_ISO
    en_iso = en_iso or common.EN_ISO

    def log(msg: str) -> None:
        if verbose:
            print(msg)

    common.check(os.path.exists(en_iso), f"Missing {en_iso}", FileNotFoundError)
    orig_size = os.path.getsize(orig_iso)
    en_size = os.path.getsize(en_iso)
    log(f"[CHECK] Original ISO: {orig_size} bytes ({orig_size // 2048} sectors)")
    log(f"[CHECK] English  ISO: {en_size} bytes ({en_size // 2048} sectors)")
    common.check(orig_size == common.ORIG_ISO_SIZE, f"Original ISO size changed: {orig_size} != {common.ORIG_ISO_SIZE}", ValueError)
    common.check(en_size % 2048 == 0, f"English ISO size not sector-aligned: {en_size}", ValueError)

    allow = common.load_jp_allowlist()

    # 1. Verify ISO9660 directory tree
    orig_entries = common.get_iso_entries(orig_iso)
    en_entries = common.get_iso_entries(en_iso)
    orig_info = common.verify_original_iso(orig_iso, orig_entries, check_full_iso_sha=check_full_orig_sha)
    log(
        f"[PASS] Original ISO identity verified: {orig_info['disc_serial']} v{orig_info['disc_version']} "
        f"(ELF sha256={orig_info['elf_sha256'][:12]}..., PROJECT.BIN sha256={orig_info['project_bin_sha256'][:12]}..."
        + (f", ISO sha256={orig_info['iso_sha256'][:12]}..." if check_full_orig_sha else ", full ISO sha skipped")
        + ")."
    )
    orig_files = {k for k in orig_entries if k not in ("__pvd__",)}
    en_files = {k for k in en_entries if k not in ("__pvd__",)}
    common.check(orig_files == en_files, "ISO9660 file list mismatch!")
    total_en_sectors = en_entries["__pvd__"]["vol_space_sectors"]
    common.check(total_en_sectors * 2048 == en_size, "PVD vol_space_sectors != actual ISO size")
    for k in sorted(en_files):
        e = en_entries[k]
        if e["is_dir"]:
            continue
        common.check((e["lba"] * 2048 + e["size"]) <= en_size, f"Out-of-bounds file {k}")
    log(f"[PASS] ISO9660 tree: {len(en_files)} entries verified within bounds.")

    # 2. Verify UDF 1.02 descriptors
    with open(en_iso, "rb") as f:
        pd_m = verify_udf_sector(f, 34, 5)
        pd_r = verify_udf_sector(f, 50, 5)
        verify_udf_sector(f, 256, 2)
        fe = verify_udf_sector(f, 301, 261)
        fe_elf = verify_udf_sector(f, common.UDF_ELF_FE_SEC, 261)
        verify_udf_sector(f, total_en_sectors - 1, 2)
        pstart, plen = struct.unpack_from("<II", pd_m, 188)
        common.check(pstart == 277 and pstart + plen == total_en_sectors - 1, f"Unexpected UDF partition bounds: {(pstart, plen)}")
        common.check(struct.unpack_from("<II", pd_r, 188) == (pstart, plen), "Reserve UDF PD bounds mismatch")
        for cur_fe, iso_key in ((fe, "/PROJECT.BIN;1"), (fe_elf, "/SLPM_656.80;1")):
            fe_info_len = struct.unpack_from("<Q", cur_fe, 56)[0]
            ea_len = struct.unpack_from("<I", cur_fe, 168)[0]
            ext_len, ext_loc = struct.unpack_from("<II", cur_fe, 176 + ea_len)
            ie = en_entries[iso_key]
            common.check(fe_info_len == ie["size"] and ext_len == ie["size"], f"UDF FE size mismatch for {iso_key}")
            common.check(pstart + ext_loc == ie["lba"], f"UDF FE LBA mismatch for {iso_key}")
    log(f"[PASS] UDF 1.02 descriptors verified (PD, AVDP, Backup AVDP, PROJECT.BIN FE 301 & SLPM_656.80 FE {common.UDF_ELF_FE_SEC} CRC/checksum OK).")

    # 3. Verify SLPM_656.80
    orig_elf = common.read_iso_file(orig_iso, "/SLPM_656.80;1", orig_entries)
    en_elf = common.read_iso_file(en_iso, "/SLPM_656.80;1", en_entries)
    en_elf_sha = common.sha256_bytes(en_elf)
    common.check(len(orig_elf) == common.ELF_EXPECTED_SIZE, f"Original ELF size mismatch: {len(orig_elf)} != {common.ELF_EXPECTED_SIZE}")
    common.check(len(en_elf) > len(orig_elf), "Patched ELF is not larger than original ELF")
    common.check(en_elf[:0x54] == orig_elf[:0x54], "ELF header/PH[0] modified!")
    common.check(en_elf[0x74:0x80] == orig_elf[0x74:0x80], "ELF header tail modified!")
    ph1 = struct.unpack_from("<IIIIIIII", en_elf, 0x54)
    common.check(ph1[0] == 1 and ph1[2] == common.ELF_U16_SEG_VADDR and ph1[3] == common.ELF_U16_SEG_VADDR, f"PH[1] type/addr mismatch: {ph1}")
    common.check(
        ph1[4] == ph1[5] and ph1[4] == (common.ELF_PH1_END_VADDR - common.ELF_U16_SEG_VADDR) and ph1[6] == 7 and ph1[7] == 0x80,
        f"PH[1] size/flags/align mismatch: {ph1}",
    )
    common.check(ph1[1] + ph1[4] == len(en_elf), "PH[1] segment does not match ELF EOF")
    jpfl_blob, jpfl_patches = jpfl_interp_patch.build_jpfl_interp_blob()
    jpfl_code_foff = ph1[1] + (common.ELF_JPFL_CODE_VADDR - common.ELF_U16_SEG_VADDR)
    common.check(en_elf[jpfl_code_foff:jpfl_code_foff + len(jpfl_blob)] == jpfl_blob, "JPFL60 code cave mismatch!")
    no_vwf_blob, no_vwf_patches = common.get_elf_no_vwf_helper()
    no_vwf_foff = ph1[1] + (common.ELF_NO_VWF_HELPER_VADDR - common.ELF_U16_SEG_VADDR)
    common.check(en_elf[no_vwf_foff:no_vwf_foff + len(no_vwf_blob)] == no_vwf_blob, "no-VWF helper blob mismatch!")
    name14_blob, name14_patches = name14_patch.build_name14_blob()
    name14_foff = ph1[1] + (common.ELF_NAME14_CODE_VADDR - common.ELF_U16_SEG_VADDR)
    common.check(en_elf[name14_foff:name14_foff + len(name14_blob)] == name14_blob, "name14 code cave mismatch!")
    font_glyph_blob, font_glyph_tbl_patches, font_glyph_vwf_patches = common.get_elf_font_glyph_patches()
    font_glyph_foff = ph1[1] + (common.ELF_FONT_GLYPH_PATCH_VADDR - common.ELF_U16_SEG_VADDR)
    common.check(en_elf[font_glyph_foff:font_glyph_foff + len(font_glyph_blob)] == font_glyph_blob, "Patched font glyph blob mismatch!")
    scout_bio_blob, scout_bio_patches = common.get_elf_scout_bio_helper()
    scout_bio_foff = ph1[1] + (common.ELF_SCOUT_BIO_HELPER_VADDR - common.ELF_U16_SEG_VADDR)
    common.check(en_elf[scout_bio_foff:scout_bio_foff + len(scout_bio_blob)] == scout_bio_blob, "Scout bio helper blob mismatch!")
    jpfl_tbl_foff = ph1[1] + (common.ELF_JPFL_TBL_VADDR - common.ELF_U16_SEG_VADDR)
    common.check(en_elf[jpfl_tbl_foff:jpfl_tbl_foff + 0x8000] == b"\x00" * 0x8000, "JPFL60 table not zero-init!")
    for va, _, exp_w, label in jpfl_patches:
        got_w = struct.unpack_from("<I", en_elf, common.v2f(va))[0]
        common.check(got_w == exp_w, f"JPFL60 hook mismatch @ 0x{va:08X} ({label}): got 0x{got_w:08X}, expected 0x{exp_w:08X}")
    for va, _, exp_w, label in no_vwf_patches:
        got_w = struct.unpack_from("<I", en_elf, common.v2f(va))[0]
        common.check(got_w == exp_w, f"no-VWF hook mismatch @ 0x{va:08X} ({label}): got 0x{got_w:08X}, expected 0x{exp_w:08X}")
    for va, _, exp_w, label in name14_patches:
        got_w = struct.unpack_from("<I", en_elf, common.v2f(va))[0]
        common.check(got_w == exp_w, f"name14 hook mismatch @ 0x{va:08X} ({label}): got 0x{got_w:08X}, expected 0x{exp_w:08X}")
    for va, _, exp_u32, label in font_glyph_tbl_patches:
        got_u32 = struct.unpack_from("<I", en_elf, common.v2f(va))[0]
        common.check(got_u32 == exp_u32, f"Font glyph table mismatch @ 0x{va:08X} ({label}): got 0x{got_u32:08X}, expected 0x{exp_u32:08X}")
    for va, _, exp_b, label in font_glyph_vwf_patches:
        foff = common.v2f(va)
        got_b = en_elf[foff:foff + len(exp_b)]
        common.check(got_b == exp_b, f"Font glyph VWF mismatch @ 0x{va:08X} ({label}): got {got_b.hex()}, expected {exp_b.hex()}")
    for va, _, exp_w, label in scout_bio_patches:
        got_w = struct.unpack_from("<I", en_elf, common.v2f(va))[0]
        common.check(got_w == exp_w, f"Scout bio hook mismatch @ 0x{va:08X} ({label}): got 0x{got_w:08X}, expected 0x{exp_w:08X}")
    e_shoff = struct.unpack_from("<I", en_elf, 0x20)[0]
    sh5_addr, sh5_off, sh5_sz = struct.unpack_from("<III", en_elf, e_shoff + 5 * 40 + 12)
    common.check((sh5_addr, sh5_off, sh5_sz) == (common.ELF_U16_SEG_VADDR, ph1[1], ph1[4]), "SH[5] mismatch")
    for foff, exp_w, label in (
        (common.v2f(0x001001D0), 0x3C040000 | (common.ELF_NEW_HEAP_START >> 16), "CRT0 lui"),
        (common.v2f(0x001001D8), 0x24840000 | (common.ELF_NEW_HEAP_START & 0xFFFF), "CRT0 addiu"),
        (common.v2f(0x001955C4), 0x3C020000 | (common.ELF_NEW_HEAP_START >> 16), "Alloc lui"),
        (common.v2f(0x001955CC), 0x24420000 | (common.ELF_NEW_HEAP_START & 0xFFFF), "Alloc addiu"),
        (0x3C6FC4, common.ELF_NEW_HEAP_START, "libkernl _end"),
    ):
        got_w = struct.unpack_from("<I", en_elf, foff)[0]
        common.check(got_w == exp_w, f"Heap patch mismatch ({label}): got 0x{got_w:08X}, expected 0x{exp_w:08X}")
    common.check(en_elf[0x3D86A0:0x3DBBF8] == orig_elf[0x3D86A0:0x3DBBF8], "Keyboard/kanji picker modified!")
    common.check(en_elf[common.v2f(common.VWF_TABLE_VADDR)] == common.EN_SPACE_WIDTH, "VWF space width not patched!")
    font_patches = common.get_elf_font_patches()
    for va, _, exp_w, label in font_patches:
        got_w = struct.unpack_from("<I", en_elf, common.v2f(va))[0]
        common.check(got_w == exp_w, f"ELF font patch mismatch @ 0x{va:08X} ({label}): got 0x{got_w:08X}, expected 0x{exp_w:08X}")
    tables = common.load_glyph_tables(en_elf)

    with open(ELF_STRS_PATH, encoding="utf-8") as f:
        elf_strs = json.load(f)
    with open(ELF_TR_PATH, encoding="utf-8") as f:
        elf_tr = json.load(f)
    common.check(
        os.path.isfile(ELF_RELOC_PATH),
        f"Missing relocation map: {ELF_RELOC_PATH}. Run: py tools\\build_iso.py",
        FileNotFoundError,
    )
    with open(ELF_RELOC_PATH, encoding="utf-8") as f:
        reloc_map = json.load(f)

    # Build allowed 8-byte-aligned ELF SJIS writable slot ranges (prevents clobbering adjacent "" literals)
    allowed_elf_slots = set()
    patched_data_ptrs = set()
    for x in elf_strs:
        own_slot_size = ((x["orig_bytes_len"] + 1 + 7) // 8) * 8
        capped_safe = min(x["safe_slot_bytes"], own_slot_size - 1)
        s0 = x["file_off"]
        allowed_elf_slots.update(range(s0, s0 + capped_safe + 1))
        for dp_s in x["data_ptrs"]:
            dp_off = int(dp_s, 16)
            patched_data_ptrs.update(range(dp_off, dp_off + 4))

    # Check every ELF string reads cleanly through its pointer / slot
    fmt_bad = 0
    elf_jp_leftover = 0
    elf_jp_allowed = 0
    for x in elf_strs:
        eid = x["id"]
        expected_en = elf_tr[eid]["en"]
        expected_bytes = common.encode_elf_bytes(expected_en, tables)
        if eid in reloc_map:
            pos, va_s = reloc_map[eid]
            va = int(va_s, 16)
            for off in range(pos, pos + len(expected_bytes) + 1):
                common.check(
                    off in allowed_elf_slots,
                    f"Relocated {eid} writes outside allowed 8-byte-aligned .rodata slots at foff=0x{off:X}",
                )
            for dp_s in x["data_ptrs"]:
                common.check(struct.unpack_from("<I", en_elf, int(dp_s, 16))[0] == va, f"ELF data_ptr mismatch for {eid} at {dp_s}")
            for lui_s, addiu_s in x["code_refs"]:
                w_lui = struct.unpack_from("<I", en_elf, int(lui_s, 16))[0]
                w_add = struct.unpack_from("<I", en_elf, int(addiu_s, 16))[0]
                hi = w_lui & 0xFFFF
                lo = w_add & 0xFFFF
                simm = lo - 0x10000 if lo >= 0x8000 else lo
                common.check(((hi << 16) + simm) == va, f"Bad MIPS ref for {eid}")
        else:
            pos = x["file_off"]
            for off in range(pos, pos + len(expected_bytes) + 1):
                common.check(
                    off in allowed_elf_slots,
                    f"In-place {eid} writes outside allowed 8-byte-aligned .rodata slots at foff=0x{off:X}",
                )
        end = en_elf.find(b"\x00", pos)
        actual = en_elf[pos:end]
        common.check(actual == expected_bytes, f"ELF mismatch for {eid}")
        orig_fmt = FMT_RE.findall(x["orig_jp"])
        en_fmt = FMT_RE.findall(expected_en)
        if orig_fmt != en_fmt and not (x["orig_jp"] == "%d％" and en_fmt == ["%d", "%%"]):
            fmt_bad += 1
        if JP_RE.search(expected_en):
            if eid in allow["elf_sjis"]:
                elf_jp_allowed += 1
            else:
                elf_jp_leftover += 1
    common.check(fmt_bad == 0, f"Found {fmt_bad} ELF format tag mismatches")
    common.check(elf_jp_leftover == 0, f"Untranslated Japanese ELF SJIS strings: {elf_jp_leftover}")
    log(
        f"[PASS] SLPM_656.80: all {len(elf_strs)} SJIS strings (jp={elf_jp_leftover}, allowed={elf_jp_allowed}), "
        f"pointers, MIPS refs, VWF space={common.EN_SPACE_WIDTH}, {len(font_patches)} font-engine patches "
        f"(track={common.VWF_TRACK_PX}px, row_h={common.EN_ROW_HEIGHT}px), and kanji picker verified."
    )

    # Verify all relocated u16 strings in PH[1] via their data pointers
    with open(ELF_U16_STRS_PATH, encoding="utf-8") as f:
        u16_strs = json.load(f)
    with open(ELF_U16_TR_PATH, encoding="utf-8") as f:
        u16_tr = json.load(f)
    common.check(
        os.path.isfile(ELF_U16_RELOC_PATH),
        f"Missing u16 relocation map: {ELF_U16_RELOC_PATH}. Run: py tools\\build_iso.py",
        FileNotFoundError,
    )
    with open(ELF_U16_RELOC_PATH, encoding="utf-8") as f:
        u16_reloc = json.load(f)
    u16_jp = 0
    u16_jp_allowed = 0
    u16_unmapped = 0
    for rec in u16_strs:
        uid = rec["id"]
        exp_en = u16_tr[uid]["en"]
        exp_gs = common.encode_text_to_glyphs(exp_en, tables, prefer_ascii=True, add_term=True)
        foff, va_s = u16_reloc[uid]
        va = int(va_s, 16)
        common.check(common.ELF_U16_SEG_VADDR <= va < common.ELF_NEW_HEAP_START, f"u16 addr out of PH[1]: {uid} -> {va_s}")
        for dp_s in rec["data_ptrs"]:
            dp_off = int(dp_s, 16)
            if dp_off < common.ELF_DATA_PTR_MIN_FOFF:
                common.check(en_elf[dp_off:dp_off + 4] == orig_elf[dp_off:dp_off + 4], f"code word modified at {dp_s}")
                continue
            patched_data_ptrs.update(range(dp_off, dp_off + 4))
            common.check(struct.unpack_from("<I", en_elf, dp_off)[0] == va, f"u16 ptr mismatch for {uid} at {dp_s}")
        # Read back terminated glyph sequence
        got_gs = []
        pos = foff
        while True:
            g = struct.unpack_from("<H", en_elf, pos)[0]
            pos += 2
            got_gs.append(g)
            if g == common.GLYPH_TERM:
                break
            if g == common.GLYPH_COLOR:
                got_gs.append(struct.unpack_from("<H", en_elf, pos)[0])
                pos += 2
            common.check(len(got_gs) < 1024, f"Runaway u16 string for {uid}")
        common.check(got_gs == exp_gs, f"u16 bytes mismatch for {uid}")
        # Check no unmapped / JP leftover
        i = 0
        while i < len(got_gs) - 1:
            g = got_gs[i]
            i += 1
            if g == common.GLYPH_COLOR:
                i += 1
                continue
            if g not in (common.GLYPH_NEWLINE, common.GLYPH_HALF_ON, common.GLYPH_HALF_OFF, 0x8005, 0xFFFF):
                if g not in tables["glyph_to_sjis"] and g not in tables["glyph_to_ascii"]:
                    u16_unmapped += 1
        if JP_RE.search(exp_en):
            if uid in allow["elf_u16"]:
                u16_jp_allowed += 1
            else:
                u16_jp += 1
    common.check(u16_jp == 0 and u16_unmapped == 0, f"u16 bad: jp={u16_jp}, unmapped={u16_unmapped}")
    rodata_allowed = allowed_elf_slots | patched_data_ptrs
    rodata_bad = [
        off for off in range(0x3CD000, 0x3DE000)
        if en_elf[off] != orig_elf[off] and off not in rodata_allowed
    ]
    if rodata_bad:
        raise RuntimeError(
            f".rodata modified outside 8-byte-aligned ELF slots ({len(rodata_bad)} bytes, "
            f"first=0x{rodata_bad[0]:X}, vaddr=0x{common.f2v(rodata_bad[0]):08X})"
        )
    log(
        f"[PASS] SLPM_656.80 .rodata boundary check: 0 unexpected modified bytes in 0x3CD000..0x3DE000 "
        f"({len(allowed_elf_slots)} slot bytes allowed)."
    )
    log(
        f"[PASS] SLPM_656.80 PH[1]: all {len(u16_strs)} u16 strings verified via data_ptrs "
        f"(size={ph1[4]/1024:.1f} KB, heap=0x{common.ELF_NEW_HEAP_START:08X}, jp={u16_jp}, allowed={u16_jp_allowed}, unmapped={u16_unmapped})."
    )

    # Print 20 sample ELF strings
    if verbose:
        print("\n--- Sample 20 translated ELF strings ---")
        for idx in range(0, len(elf_strs), max(1, len(elf_strs) // 20)):
            x = elf_strs[idx]
            print(f"  {x['id']}: {x['orig_jp']!r} -> {elf_tr[x['id']]['en']!r}")

    # 4. Verify PROJECT.BIN + all 2,679 files (185 KSTS + patched TXDT/JPFL + untouched SHA-256!)
    with open(KSTS_MANIFEST_PATH, encoding="utf-8") as f:
        manifest = json.load(f)
    ksts_fids = {m["fid"] for m in manifest}

    gfx_patched_files = {}
    if os.path.isdir(GFX_PATCHED_DIR):
        for fname in sorted(os.listdir(GFX_PATCHED_DIR)):
            m = GFX_NAME_RE.match(fname)
            if not m:
                continue
            kind, fid_s = m.group(1), m.group(2)
            fid_i = int(fid_s)
            common.check(fid_i not in gfx_patched_files, f"Duplicate patched gfx for fid={fid_i}")
            gfx_patched_files[fid_i] = (kind, os.path.join(GFX_PATCHED_DIR, fname))
    expected_gfx = common.get_expected_gfx_fids()
    actual_gfx = {fid: kind for fid, (kind, _) in gfx_patched_files.items()}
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
    common.verify_gfx_render_manifest(GFX_PATCHED_DIR)
    overlap = set(gfx_patched_files) & ksts_fids
    common.check(not overlap, f"Patched graphics overlap KSTS fids: {sorted(overlap)[:10]}")

    orig_pb_base = orig_entries["/PROJECT.BIN;1"]["lba"] * common.SECTOR_SIZE
    en_pb_base = en_entries["/PROJECT.BIN;1"]["lba"] * common.SECTOR_SIZE
    en_pb_size = en_entries["/PROJECT.BIN;1"]["size"]

    ksts_checked = 0
    txdt_checked = 0
    jpfl_checked = 0
    gfx_subs_decoded = 0
    non_patched_checked = 0
    total_sec7 = 0
    total_bc = 0
    total_sec1_strings = 0
    total_bc_sec1_refs = 0
    total_sec6_refs = 0
    sec1_jp_leftover = 0
    unmapped_glyphs = 0
    jp_leftover_lines = 0
    jp_allowed_lines = 0
    sample_ksts = []

    with open(orig_iso, "rb") as fo, open(en_iso, "rb") as fe_f:
        fo.seek(orig_pb_base)
        opb = common.parse_project_bin(fo.read(common.PB_DATA_START))
        fe_f.seek(en_pb_base)
        epb = common.parse_project_bin(fe_f.read(common.PB_DATA_START))
        common.check(epb["n_order"] == opb["n_order"] == 2679, f"Unexpected PROJECT.BIN order count: {epb['n_order']}")

        prev_end = 0
        for (ofid, osec), (efid, esec) in zip(opb["order_pairs"], epb["order_pairs"]):
            common.check(ofid == efid, f"PROJECT.BIN order fid mismatch: {ofid} != {efid}")
            common.check(esec >= prev_end, f"Overlap at fid={efid}: esec={esec} < prev_end={prev_end}")
            esize = epb["recs"][efid][6]
            ensec = epb["recs"][efid][2]
            common.check(ensec == (esize + 2047) // 2048, f"Sector count mismatch at fid={efid}: {ensec}")
            prev_end = esec + ensec

            fe_f.seek(en_pb_base + common.PB_DATA_START + esec * common.SECTOR_SIZE)
            edata = fe_f.read(esize)

            if efid in ksts_fids:
                parsed = common.parse_ksts(edata)
                valid_offs = {o for o, _ in parsed["lines"]}
                # Verify Section 7
                pos = 0
                while pos + parsed["rec_sz"] <= len(parsed["sec7"]):
                    a, b = struct.unpack_from("<II", parsed["sec7"], pos)
                    if a == 0xFFFFFFFF and b == 0xFFFFFFFF:
                        break
                    common.check(b in valid_offs, f"fid={efid} bad sec7 offset 0x{b:X}")
                    total_sec7 += 1
                    pos += parsed["rec_sz"]
                # Verify bytecode 0x03 refs
                total_bc += len(parsed["bc_refs"])
                # Verify sec[0] and sec[1] typed pools, sec[4]/sec[6] 0x01 refs, and zero JP in sec[0]/sec[1]
                sec0_bytes = edata[parsed["offs"][0]:parsed["offs"][1]]
                sec1_bytes = edata[parsed["offs"][1]:parsed["offs"][2]]
                sec4_bytes = edata[parsed["offs"][4]:parsed["offs"][5]]
                sec0_entries = common.parse_ksts_sec1(sec0_bytes)
                sec1_entries = common.parse_ksts_sec1(sec1_bytes)
                valid_sec1_offs = {rel for rel, _, _ in sec1_entries}
                total_bc_sec1_refs += len(common.walk_ksts_sec4_sec1_refs(sec4_bytes, valid_sec1_offs))
                total_sec6_refs += len(common.walk_ksts_sec6_sec1_refs(parsed["sec67"], valid_sec1_offs))
                for s_idx, pool_entries in ((0, sec0_entries), (1, sec1_entries)):
                    for rel_off, t, payload in pool_entries:
                        if t != 3:
                            continue
                        if s_idx == 1:
                            total_sec1_strings += 1
                        for g in payload[:-1]:
                            if g not in (common.GLYPH_NEWLINE, common.GLYPH_HALF_ON, common.GLYPH_HALF_OFF, 0xFFFF):
                                if g not in tables["glyph_to_sjis"] and g not in tables["glyph_to_ascii"]:
                                    unmapped_glyphs += 1
                        stxt = "".join(
                            "\n" if g == common.GLYPH_NEWLINE
                            else ("$H" if g == common.GLYPH_HALF_ON
                                  else ("$h" if g == common.GLYPH_HALF_OFF
                                        else tables["glyph_to_ascii"].get(g, tables["glyph_to_sjis"].get(g, f"<G:{g:04X}>"))))
                            for g in payload[:-1]
                        )
                        if JP_RE.search(stxt):
                            sec1_jp_leftover += 1
                for li, (rel_off, gs) in enumerate(parsed["lines"]):
                    common.check(gs[-1] == common.GLYPH_TERM, f"fid={efid} line {li} missing terminator")
                    for g in gs[:-1]:
                        if g not in (common.GLYPH_NEWLINE, common.GLYPH_HALF_ON, common.GLYPH_HALF_OFF, 0xFFFF):
                            if g not in tables["glyph_to_sjis"] and g not in tables["glyph_to_ascii"]:
                                unmapped_glyphs += 1
                    txt = "".join(
                        "\n" if g == common.GLYPH_NEWLINE
                        else ("$H" if g == common.GLYPH_HALF_ON
                              else ("$h" if g == common.GLYPH_HALF_OFF
                                    else tables["glyph_to_ascii"].get(g, tables["glyph_to_sjis"].get(g, f"<G:{g:04X}>"))))
                        for g in gs[:-1]
                    )
                    if JP_RE.search(txt):
                        if f"{efid}:{li}" in allow["ksts"]:
                            jp_allowed_lines += 1
                        else:
                            jp_leftover_lines += 1
                    if efid in (308, 2382, 315, 444, 1698, 2178) and li < 4:
                        sample_ksts.append((efid, li, txt))
                ksts_checked += 1
            elif efid in gfx_patched_files:
                kind, gpath = gfx_patched_files[efid]
                with open(gpath, "rb") as gf:
                    expected_bytes = gf.read()
                common.check(edata == expected_bytes, f"Patched {kind} fid={efid} byte mismatch vs {gpath}!")
                osize = opb["recs"][ofid][6]
                fo.seek(orig_pb_base + common.PB_DATA_START + osec * common.SECTOR_SIZE)
                odata = fo.read(osize)
                if kind == "TXDT":
                    op = gfx_codec.parse_txdt(odata)
                    ep = gfx_codec.parse_txdt(edata)
                    common.check(ep["n_sub"] == op["n_sub"], f"TXDT fid={efid} n_sub mismatch")
                    common.check(ep["hdr_extra"] == op["hdr_extra"], f"TXDT fid={efid} hdr_extra mismatch")
                    for os_sub, es in zip(op["subs"], ep["subs"]):
                        common.check(
                            (es["w"], es["h"], es["us"], es["vs"]) == (
                                os_sub["w"], os_sub["h"], os_sub["us"], os_sub["vs"]
                            ),
                            f"TXDT fid={efid} sub {es['index']} metadata mismatch",
                        )
                        gfx_codec.decode_ps2_tex(es["p_raw"], es["c_raw"], es["w"], es["h"])
                        gfx_subs_decoded += 1
                    txdt_checked += 1
                elif kind == "JPFL":
                    op = gfx_codec.parse_jpfl(odata)
                    ep = gfx_codec.parse_jpfl(edata)
                    common.check(len(ep["subs"]) == len(op["subs"]), f"JPFL fid={efid} n_tex mismatch")
                    if efid == 790:
                        expected_tail = bytearray(op["tail"])
                        t_off = 0x1584C - (len(odata) - len(op["tail"]))
                        common.check(struct.unpack_from("<f", expected_tail, t_off)[0] == -47.25, "JPFL fid=790 orig School tx mismatch")
                        struct.pack_into("<f", expected_tail, t_off, -54.0)
                        common.check(ep["tail"] == bytes(expected_tail), "JPFL fid=790 tail modified outside School tx")
                    else:
                        common.check(ep["tail"] == op["tail"], f"JPFL fid={efid} tail modified")
                    for os_sub, es in zip(op["subs"], ep["subs"]):
                        common.check(
                            (es["w"], es["h"], es["psm"]) == (
                                os_sub["w"], os_sub["h"], os_sub["psm"]
                            ),
                            f"JPFL fid={efid} sub {es['index']} metadata mismatch",
                        )
                        gfx_codec.decode_ps2_tex(es["p_raw"], es["c_raw"], es["w"], es["h"])
                        gfx_subs_decoded += 1
                    jpfl_checked += 1
            else:
                osize = opb["recs"][ofid][6]
                common.check(esize == osize, f"Untouched fid={ofid} size changed!")
                fo.seek(orig_pb_base + common.PB_DATA_START + osec * common.SECTOR_SIZE)
                odata = fo.read(osize)
                common.check(hashlib.sha256(edata).digest() == hashlib.sha256(odata).digest(), f"Untouched fid={ofid} SHA mismatch!")
                non_patched_checked += 1

        common.check((common.PB_DATA_START + prev_end * common.SECTOR_SIZE) == en_pb_size, "PROJECT.BIN trailing size mismatch!")

    common.check(unmapped_glyphs == 0, f"Unmapped glyphs found: {unmapped_glyphs}")
    common.check(jp_leftover_lines == 0, f"Untranslated Japanese KSTS lines: {jp_leftover_lines}")
    common.check(sec1_jp_leftover == 0, f"Untranslated Japanese KSTS sec[0]/sec[1] strings: {sec1_jp_leftover}")
    expected_untouched = 2679 - len(ksts_fids) - len(gfx_patched_files)
    common.check(txdt_checked + jpfl_checked == len(gfx_patched_files), "Not all patched graphics verified!")
    common.check(non_patched_checked == expected_untouched, f"Expected {expected_untouched} untouched files, got {non_patched_checked}")
    log(
        f"[PASS] PROJECT.BIN verified: {ksts_checked}/185 KSTS OK "
        f"(sec7={total_sec7}, bc_0x03={total_bc}, sec1_strs={total_sec1_strings}, bc_0x01={total_bc_sec1_refs}, "
        f"sec6_0x01={total_sec6_refs}, sec1_jp={sec1_jp_leftover}, unmapped={unmapped_glyphs}, jp_leftover={jp_leftover_lines}, allowed={jp_allowed_lines}), "
        f"{txdt_checked} TXDT + {jpfl_checked} JPFL ({gfx_subs_decoded} sub-textures decoded), "
        f"{non_patched_checked}/{expected_untouched} untouched files SHA-256 identical!"
    )

    # Compute output PROJECT.BIN SHA-256 by streaming sectors
    pb_hasher = hashlib.sha256()
    with open(en_iso, "rb") as fpb:
        fpb.seek(en_pb_base)
        rem = en_pb_size
        while rem > 0:
            chunk = fpb.read(min(4 * 1024 * 1024, rem))
            if not chunk:
                break
            pb_hasher.update(chunk)
            rem -= len(chunk)
    en_pb_sha = pb_hasher.hexdigest()

    if verbose:
        print("\n--- Sample translated KSTS lines ---")
        for fid, li, txt in sample_ksts[:20]:
            print(f"  [fid={fid:4d} #{li}]: {txt!r}")
        print("\n[ALL CHECKS PASSED]")

    return {
        "status": "PASS",
        "orig": orig_info,
        "output": {
            "iso_size": en_size,
            "iso_sectors": total_en_sectors,
            "elf_size": len(en_elf),
            "elf_sha256": en_elf_sha,
            "project_bin_size": en_pb_size,
            "project_bin_sha256": en_pb_sha,
        },
        "counts": {
            "elf_sjis_strings": len(elf_strs),
            "elf_sjis_jp_leftover": elf_jp_leftover,
            "elf_sjis_jp_allowed": elf_jp_allowed,
            "elf_u16_strings": len(u16_strs),
            "elf_u16_jp_leftover": u16_jp,
            "elf_u16_jp_allowed": u16_jp_allowed,
            "elf_font_patches": len(font_patches),
            "jpfl60_hooks": len(jpfl_patches),
            "ksts_files": ksts_checked,
            "ksts_sec7_refs": total_sec7,
            "ksts_bc_refs": total_bc,
            "ksts_sec1_strings": total_sec1_strings,
            "ksts_sec1_jp_leftover": sec1_jp_leftover,
            "ksts_bc_sec1_refs": total_bc_sec1_refs,
            "ksts_sec6_refs": total_sec6_refs,
            "ksts_unmapped_glyphs": unmapped_glyphs,
            "ksts_jp_leftover_lines": jp_leftover_lines,
            "ksts_jp_allowed_lines": jp_allowed_lines,
            "txdt_files": txdt_checked,
            "jpfl_files": jpfl_checked,
            "gfx_subtextures_decoded": gfx_subs_decoded,
            "untouched_files_verified": non_patched_checked,
        },
    }


def main():
    ap = argparse.ArgumentParser(description="Verify rebuilt English PS2 ISO against original JP v2.01 ISO.")
    ap.add_argument("--orig-iso", default=common.ORIG_ISO, help="Path to original Japanese v2.01 ISO")
    ap.add_argument("--en-iso", default=common.EN_ISO, help="Path to rebuilt English ISO")
    ap.add_argument("--skip-orig-sha", action="store_true", help="Skip full 1.45 GB original ISO SHA-256 (still verifies ELF & PROJECT.BIN SHA-256)")
    ap.add_argument("--quiet", action="store_true", help="Suppress sample dumps and verbose output")
    args = ap.parse_args()
    verify_iso(
        orig_iso=args.orig_iso,
        en_iso=args.en_iso,
        check_full_orig_sha=not args.skip_orig_sha,
        verbose=not args.quiet,
    )


if __name__ == "__main__":
    main()
