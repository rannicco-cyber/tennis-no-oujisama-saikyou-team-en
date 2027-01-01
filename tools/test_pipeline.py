"""Offline synthetic unit tests for ELF relocation, KSTS parsing/rebuilding, and PROJECT.BIN parsing.

Runs without any PS2 ISO and remains active under `python -O`.
"""
import os
import struct
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import build_iso
import common


def _decode_lui_addiu(elf: bytes, lui_off: int, addiu_off: int) -> int:
    w_lui = struct.unpack_from("<I", elf, lui_off)[0]
    w_add = struct.unpack_from("<I", elf, addiu_off)[0]
    hi = w_lui & 0xFFFF
    lo = w_add & 0xFFFF
    simm = lo - 0x10000 if lo >= 0x8000 else lo
    return ((hi << 16) + simm) & 0xFFFFFFFF


def _test_elf_relocation() -> None:
    elf = bytearray(0x9000)

    # Protected sentinel region right after E0 (simulates GCC 8-byte-aligned "" literal)
    sentinel_off = 0x1008
    elf[sentinel_off:sentinel_off + 8] = b"\xAA" * 8

    # E0: 6-byte string whose safe_slot_bytes over-reaches into sentinel_off (23 instead of 7)
    # E1: 24-byte slot shrunk to "OK" (2 B + NUL) leaving 21 bytes slack in low page (vaddr_hi=0x0010)
    # E2: 6-byte slot expanded to 14-byte string with data_ptr + MIPS lui/addiu (relocates into E1 slack)
    # E3: 6-byte slot at vaddr=0x00108000 (file_off=0x8080, lo=0x8000 -> vaddr_hi=0x0011)
    #     shares a single lui with E4 at 0x00108010 (file_off=0x8090, lo=0x8010 -> vaddr_hi=0x0011)
    #     E3 expands to 12 bytes, forcing relocation inside matching hi=0x0011 page (E4 slack!).
    e0_off, e1_off, e2_off = 0x1000, 0x1020, 0x1040
    e3_off, e4_off = 0x8080, 0x8090
    dp_e2_off = 0x0200
    lui_e2_off, add_e2_off = 0x0100, 0x0104
    lui_shared_off, add_e3_off, add_e4_off = 0x0110, 0x0114, 0x0118

    e2_va = common.f2v(e2_off)
    e3_va = common.f2v(e3_off)
    e4_va = common.f2v(e4_off)
    common.check(build_iso.vaddr_hi(e3_va) == 0x0011 and (e3_va & 0xFFFF) == 0x8000, f"Unexpected e3_va: 0x{e3_va:08X}")
    common.check(build_iso.vaddr_hi(e4_va) == 0x0011, f"Unexpected e4_va: 0x{e4_va:08X}")

    # Seed original pointers and MIPS instructions
    struct.pack_into("<I", elf, dp_e2_off, e2_va)
    struct.pack_into("<I", elf, lui_e2_off, 0x3C040000 | build_iso.vaddr_hi(e2_va))
    struct.pack_into("<I", elf, add_e2_off, 0x24840000 | (e2_va & 0xFFFF))

    struct.pack_into("<I", elf, lui_shared_off, 0x3C050000 | build_iso.vaddr_hi(e3_va))
    struct.pack_into("<I", elf, add_e3_off, 0x24A50000 | (e3_va & 0xFFFF))
    struct.pack_into("<I", elf, add_e4_off, 0x24A60000 | (e4_va & 0xFFFF))
    orig_shared_lui = struct.unpack_from("<I", elf, lui_shared_off)[0]

    elf_strs = [
        {"id": "E0", "file_off": e0_off, "vaddr": f"0x{common.f2v(e0_off):08X}", "orig_bytes_len": 6, "safe_slot_bytes": 23, "data_ptrs": [], "code_refs": []},
        {"id": "E1", "file_off": e1_off, "vaddr": f"0x{common.f2v(e1_off):08X}", "orig_bytes_len": 22, "safe_slot_bytes": 23, "data_ptrs": [], "code_refs": []},
        {"id": "E2", "file_off": e2_off, "vaddr": f"0x{e2_va:08X}", "orig_bytes_len": 6, "safe_slot_bytes": 7, "data_ptrs": [hex(dp_e2_off)], "code_refs": [[hex(lui_e2_off), hex(add_e2_off)]]},
        {"id": "E3", "file_off": e3_off, "vaddr": f"0x{e3_va:08X}", "orig_bytes_len": 6, "safe_slot_bytes": 7, "data_ptrs": [], "code_refs": [[hex(lui_shared_off), hex(add_e3_off)]]},
        {"id": "E4", "file_off": e4_off, "vaddr": f"0x{e4_va:08X}", "orig_bytes_len": 22, "safe_slot_bytes": 23, "data_ptrs": [], "code_refs": [[hex(lui_shared_off), hex(add_e4_off)]]},
    ]
    elf_tr = {
        "E0": {"en": "1234567"},             # exactly fills capped 8-byte slot (7 + NUL)
        "E1": {"en": "OK"},                  # leaves 21 bytes slack inside 0x1020..0x1038
        "E2": {"en": "RelocatedStr!"},       # 13 B + NUL = 14 B -> relocates into E1 slack
        "E3": {"en": "SharedHiStr!"},        # 12 B + NUL = 13 B -> must stay in hi=0x0011 page (E4 slack!)
        "E4": {"en": "Hi"},                  # 2 B + NUL = 3 B -> leaves 21 B slack in hi=0x0011
    }

    reloc_map, n_in_place, n_reloc, leftover = build_iso.relocate_elf_strings(elf, elf_strs, elf_tr, {})
    common.check((n_in_place, n_reloc) == (3, 2), f"Unexpected counts: {(n_in_place, n_reloc)}")
    common.check(leftover >= 0, f"Negative slack: {leftover}")

    # Adjacent 8-byte literal after E0 must remain untouched
    common.check(bytes(elf[sentinel_off:sentinel_off + 8]) == b"\xAA" * 8, "8-byte slot cap violated sentinel bytes!")

    # Verify E2 data_ptr and lui/addiu
    e2_new_off, e2_new_va = reloc_map["E2"]
    common.check(struct.unpack_from("<I", elf, dp_e2_off)[0] == e2_new_va, "E2 data_ptr not updated")
    common.check(_decode_lui_addiu(elf, lui_e2_off, add_e2_off) == e2_new_va, "E2 lui/addiu mismatch")
    common.check(bytes(elf[e2_new_off:e2_new_off + 14]) == b"RelocatedStr!\x00", "E2 relocated bytes mismatch")

    # Verify E3 shared lui stayed unchanged and new target has matching hi=0x0011
    e3_new_off, e3_new_va = reloc_map["E3"]
    common.check(struct.unpack_from("<I", elf, lui_shared_off)[0] == orig_shared_lui, "Shared lui was modified!")
    common.check(build_iso.vaddr_hi(e3_new_va) == 0x0011, f"E3 relocated out of shared hi page: 0x{e3_new_va:08X}")
    common.check(_decode_lui_addiu(elf, lui_shared_off, add_e3_off) == e3_new_va, "E3 lui/addiu mismatch")
    common.check(_decode_lui_addiu(elf, lui_shared_off, add_e4_off) == e4_va, "E4 lui/addiu corrupted")
    common.check(bytes(elf[e3_new_off:e3_new_off + 13]) == b"SharedHiStr!\x00", "E3 relocated bytes mismatch")

    # Verify unreferenced overflow past capped 8-byte slot raises RuntimeError
    bad_strs = [
        {"id": "B0", "file_off": 0x1000, "vaddr": f"0x{common.f2v(0x1000):08X}", "orig_bytes_len": 6, "safe_slot_bytes": 23, "data_ptrs": [], "code_refs": []},
    ]
    bad_tr = {"B0": {"en": "12345678"}}  # 8 B + NUL = 9 B > capped 8-byte slot
    raised = False
    try:
        build_iso.relocate_elf_strings(bytearray(0x2000), bad_strs, bad_tr, {})
    except RuntimeError:
        raised = True
    common.check(raised, "Expected RuntimeError for unreferenced string overflowing capped 8-byte slot")
    print("[TEST-PIPE] ELF relocation & 8-byte slot cap: PASS")


def _build_synthetic_ksts(n_offs: int, bad_vm_ref: bool = False):
    # Text pool with 3 lines: rel offs 0x00, 0x08, 0x12
    l0 = (0x00B6, 0x00B7, common.GLYPH_TERM)            # 2 + 6 = 8 B -> next at 0x08
    l1 = (0x00B8, 0x00B9, 0x00BA, common.GLYPH_TERM)    # 2 + 8 = 10 B -> next at 0x12
    l2 = (0x00BB, common.GLYPH_TERM)                    # 2 + 4 = 6 B -> end at 0x18 (aligned)
    text_pool = b"".join(struct.pack(f"<{len(g) + 1}H", len(g), *g) for g in (l0, l1, l2))

    sec01 = b"\x11\x22\x33\x44" * 2  # 8 B
    # sec[2..3] decoy word 0x03000000 (must NOT be treated as a VM line ref)
    sec23 = struct.pack("<I", 0x03000000)
    # sec[4] real KSTS VM instructions covering both 0x01000025 and 0x01000023
    ref0 = 0x03FFFFFF if bad_vm_ref else 0x03000000
    sec4 = struct.pack(
        "<IIIIIII",
        0x01000025, ref0,
        0x01000014, 0x12345678,
        0x01000023, 0x03000012,
        0x00000021,
    )
    sec67 = b"\x55\x66\x77\x88"

    if n_offs == 9:
        sec7 = struct.pack("<III", 0x1001, 0x08, 0x00) + struct.pack("<III", 0x1002, 0x12, 0x20) + struct.pack("<II", 0xFFFFFFFF, 0xFFFFFFFF)
        sec8 = b"LIPSYNC!"
    else:
        sec7 = struct.pack("<II", 0x1001, 0x08) + struct.pack("<II", 0x1002, 0x00) + struct.pack("<II", 0xFFFFFFFF, 0xFFFFFFFF)
        sec8 = b""

    hdr_sz = 12 + n_offs * 4
    o0 = hdr_sz
    o1 = o0 + 4
    o2 = o0 + len(sec01)
    o4 = o2 + len(sec23)
    o5 = o4 + len(sec4)
    o6 = o5 + len(text_pool)
    o7 = o6 + len(sec67)
    offs = [o0, o1, o2, o2, o4, o5, o6, o7]
    if n_offs == 9:
        offs.append(o7 + len(sec7))

    hdr = struct.pack("<4sII", b"KSTS", n_offs, 0) + b"".join(struct.pack("<I", o | 0x80000000) for o in offs)
    return hdr + sec01 + sec23 + sec4 + text_pool + sec67 + sec7 + sec8


def _test_ksts_heuristic_and_rebuild() -> None:
    for n_offs in (9, 8):
        raw = _build_synthetic_ksts(n_offs)
        p = common.parse_ksts(raw)
        common.check(p["n_offs"] == n_offs, f"Expected n_offs={n_offs}, got {p['n_offs']}")
        common.check(len(p["lines"]) == 3, f"Expected 3 KSTS lines, got {len(p['lines'])}")
        # Only the 2 real sec[4] VM operands (rel 16 and 32 in pre_text); decoy 0x03000000 in sec[2..3] ignored
        common.check(p["bc_refs"] == [16, 32], f"Unexpected bc_refs for {n_offs}-off KSTS: {p['bc_refs']}")

        # Rebuild with expanded line 0 (auto-terminated!), shrunk line 1, and odd-sized total text pool needing 2B pad
        new_lines = [
            (0x00A1, 0x00A2, 0x00A3, 0x00A4, 0x00A5),  # 5 + term = 6 glyphs -> 2 + 12 = 14 B (next @ 0x0E)
            (0x00B1, common.GLYPH_TERM),                # 2 + 4 = 6 B (next @ 0x14)
            (0x00C1, 0x00C2, common.GLYPH_TERM),        # 2 + 6 = 8 B (end @ 0x1C, 4B aligned)
        ]
        rebuilt = common.rebuild_ksts(p, new_lines)
        p2 = common.parse_ksts(rebuilt)
        common.check([o for o, _ in p2["lines"]] == [0x00, 0x0E, 0x14], f"Unexpected remapped line offs: {p2['lines']}")
        common.check(p2["lines"][0][1][-1] == common.GLYPH_TERM, "Missing auto-appended terminator")
        common.check(p2["sec67"] == p["sec67"] and p2["sec8_tail"] == p["sec8_tail"], "sec67/sec8_tail altered")

        # Verify offsets shifted by delta = (0x1C - 0x18) = +4
        for i in range(6, n_offs):
            common.check(p2["offs"][i] == p["offs"][i] + 4, f"Offset[{i}] did not shift by +4")

        # Verify sec[2..3] decoy is untouched and both sec[4] VM operands (0x25 & 0x23) were remapped
        decoy_word = struct.unpack_from("<I", p2["pre_text"], p2["offs"][2] - p2["offs"][0])[0]
        common.check(decoy_word == 0x03000000, f"Decoy in sec[2..3] altered: 0x{decoy_word:08X}")
        s4_words = struct.unpack_from("<IIIIIII", p2["pre_text"], p2["offs"][4] - p2["offs"][0])
        expected_s4 = (0x01000025, 0x03000000, 0x01000014, 0x12345678, 0x01000023, 0x03000014, 0x00000021)
        common.check(s4_words == expected_s4, f"Bad remapped sec[4]: {tuple(hex(w) for w in s4_words)}")

        # Verify invalid 0x03FFFFFF VM operand inside sec[4] raises ValueError
        bad_raised = False
        try:
            common.parse_ksts(_build_synthetic_ksts(n_offs, bad_vm_ref=True))
        except ValueError:
            bad_raised = True
        common.check(bad_raised, f"Expected ValueError for invalid 0x03FFFFFF VM operand ({n_offs}-off)")

        # Verify sec7 offsets remapped
        if n_offs == 9:
            s7_0 = struct.unpack_from("<III", p2["sec7"], 0)
            s7_1 = struct.unpack_from("<III", p2["sec7"], 12)
            common.check(s7_0 == (0x1001, 0x0E, 0x00) and s7_1 == (0x1002, 0x14, 0x20), f"Bad sec7 (9-off): {s7_0}, {s7_1}")
        else:
            s7_0 = struct.unpack_from("<II", p2["sec7"], 0)
            s7_1 = struct.unpack_from("<II", p2["sec7"], 8)
            common.check(s7_0 == (0x1001, 0x0E) and s7_1 == (0x1002, 0x00), f"Bad sec7 (8-off): {s7_0}, {s7_1}")

        # Verify 2-byte padding when text pool length is 2 mod 4
        odd_lines = [(0x00A1, common.GLYPH_TERM), (0x00B1, common.GLYPH_TERM), (0x00C1, common.GLYPH_TERM)]  # 3 * 6 = 18 B -> +2 B pad
        p3 = common.parse_ksts(common.rebuild_ksts(p, odd_lines))
        common.check(len(p3["text_pad"]) == 2 and (p3["offs"][6] - p3["offs"][5]) % 4 == 0, "Expected 2-byte 4B-alignment pad")

        # Line-count mismatch raises ValueError
        raised = False
        try:
            common.rebuild_ksts(p, [(common.GLYPH_TERM,)])
        except ValueError:
            raised = True
        common.check(raised, "Expected ValueError on KSTS line-count mismatch")
    print("[TEST-PIPE] KSTS parse/rebuild & exact sec[4] VM 0x03 walker (8-off & 9-off): PASS")


def _test_project_bin_and_gfx_manifest() -> None:
    pb = bytearray(common.PB_DATA_START)
    # n_recs = hdr_u32[3] + 1 -> put 2 records (hdr_u32[3] = 1)
    struct.pack_into("<I", pb, 12, 1)
    struct.pack_into("<7I", pb, common.PB_REC_TBL_OFF, 0, 0, 2, 2048, 0, 0, 3000)
    struct.pack_into("<7I", pb, common.PB_REC_TBL_OFF + common.PB_REC_SIZE, 0, 2, 1, 2048, 0, 0, 1234)
    # Physical order table: 2 pairs [(0, 0), (1, 2)]
    struct.pack_into("<I", pb, common.PB_ORDER_TBL_OFF, 2)
    struct.pack_into("<II", pb, common.PB_ORDER_TBL_OFF + 8, 0, 0)
    struct.pack_into("<II", pb, common.PB_ORDER_TBL_OFF + 16, 1, 2)

    parsed = common.parse_project_bin(bytes(pb))
    common.check(parsed["n_recs"] == 2 and parsed["n_order"] == 2, f"Bad PB counts: {parsed['n_recs']}, {parsed['n_order']}")
    common.check(parsed["recs"][0][6] == 3000 and parsed["recs"][1][6] == 1234, f"Bad PB recs: {parsed['recs']}")
    common.check(parsed["order_pairs"] == [[0, 0], [1, 2]], f"Bad PB order_pairs: {parsed['order_pairs']}")

    expected = common.get_expected_gfx_fids()
    n_txdt = sum(1 for k in expected.values() if k == "TXDT")
    n_jpfl = sum(1 for k in expected.values() if k == "JPFL")
    common.check(len(expected) == 685 and n_txdt == 642 and n_jpfl == 43, f"Unexpected GFX set: {(len(expected), n_txdt, n_jpfl)}")
    print("[TEST-PIPE] PROJECT.BIN parser & expected GFX set (685): PASS")


def _test_ksts_sec1_choices_and_vm_remap() -> None:
    # sec[0]: one type-2 int entry (8 B)
    sec0 = struct.pack("<II", 2, 0x00000042)
    # sec[1]:
    #   +0x00: type=2 int (8 B)
    #   +0x08: type=3 odd len=2 (6 + 4 = 10 B -> +2 B 0x7FFF pad = 12 B)
    #   +0x14: type=3 even len=3 (6 + 6 = 12 B, no pad)
    #   +0x20: type=1 float (8 B)
    s1_a_orig = (0x00C1, common.GLYPH_TERM)
    s1_b_orig = (0x00C2, 0x00C3, common.GLYPH_TERM)
    sec1 = (
        struct.pack("<II", 2, 7)
        + struct.pack("<IH", 3, len(s1_a_orig)) + struct.pack(f"<{len(s1_a_orig)}H", *s1_a_orig) + b"\xff\x7f"
        + struct.pack("<IH", 3, len(s1_b_orig)) + struct.pack(f"<{len(s1_b_orig)}H", *s1_b_orig)
        + struct.pack("<II", 1, 0x3F800000)
    )
    common.check(len(sec1) == 0x28, f"Unexpected synthetic sec1 len: 0x{len(sec1):X}")

    # sec[4]: exercise op 0x0A (2 args), op 0x1D (1 arg), op 0x25 (1 arg -> sec[5]), op 0x18 (1 arg -> sec[6]), op 0x17 (0 args)
    sec4 = struct.pack(
        "<IIIIIIIIIII",
        0x0000000A, 0x01000008, 0x01000020,
        0x0100001D, 0x01000014,
        0x01000025, 0x03000008,
        0x00000018, 0x06000000,
        0x01000017,
        0x00000000,
    )
    # sec[5]: 2 lines at rel offs 0x00 (8 B) and 0x08 (6 B) + 2 B pad -> 16 B
    l0 = (0x00B6, 0x00B7, common.GLYPH_TERM)
    l1 = (0x00B8, common.GLYPH_TERM)
    text_pool = (
        struct.pack(f"<{len(l0) + 1}H", len(l0), *l0)
        + struct.pack(f"<{len(l1) + 1}H", len(l1), *l1)
        + b"\x00\x00"
    )
    # sec[6]: 1 choice block with 2 entries referencing +0x08 and +0x14 (cond=0x01000000 and 0x01000020)
    sec6 = struct.pack("<IIIIIII", 2, 0x01000008, 0x01000000, 0x10, 0x01000014, 0x01000020, 0x20)
    sec7 = struct.pack("<III", 1, 0x08, 0) + struct.pack("<II", 0xFFFFFFFF, 0xFFFFFFFF)
    sec8 = b"TAIL"

    n_offs = 9
    o0 = 12 + n_offs * 4
    o1 = o0 + len(sec0)
    o2 = o1 + len(sec1)
    o5 = o2 + len(sec4)
    o6 = o5 + len(text_pool)
    o7 = o6 + len(sec6)
    o8 = o7 + len(sec7)
    offs = [o0, o1, o2, o2, o2, o5, o6, o7, o8]
    raw = struct.pack("<4sII", b"KSTS", n_offs, 0) + b"".join(struct.pack("<I", o | 0x80000000) for o in offs)
    raw += sec0 + sec1 + sec4 + text_pool + sec6 + sec7 + sec8

    p = common.parse_ksts(raw)
    # Replace:
    #   +0x08 (len=2, 12 B) -> len=5 (6 + 10 = 16 B, no pad -> delta +4)
    #   +0x14 (len=3, 12 B) -> len=4 (6 + 8 = 14 B + 2 B 0x7FFF pad = 16 B -> delta +4)
    #   float shifts from +0x20 -> +0x28; total delta1 = +8
    # Replace text pool line 0 (8 B -> 12 B, delta5 = +4; line 1 moves 0x08 -> 0x0C)
    new_lines = [
        (0x00A1, 0x00A2, 0x00A3, 0x00A4, common.GLYPH_TERM),
        (0x00B8, common.GLYPH_TERM),
    ]
    new_sec1 = {
        0x08: (0x00D1, 0x00D2, 0x00D3, 0x00D4, common.GLYPH_TERM),
        0x14: (0x00E1, 0x00E2, 0x00E3, common.GLYPH_TERM),
    }
    rebuilt = common.rebuild_ksts(p, new_lines, new_sec1_strings=new_sec1)
    p2 = common.parse_ksts(rebuilt)

    # Dual-delta offset checks: offs[2..5] += delta1 (+8); offs[6..8] += delta1 + delta5 (+12)
    for i in range(2, 6):
        common.check(p2["offs"][i] == p["offs"][i] + 8, f"offs[{i}] expected +8, got {p2['offs'][i] - p['offs'][i]}")
    for i in range(6, 9):
        common.check(p2["offs"][i] == p["offs"][i] + 12, f"offs[{i}] expected +12, got {p2['offs'][i] - p['offs'][i]}")

    # Verify sec[1] entries & 0x7FFF padding
    s1_bytes = rebuilt[p2["offs"][1]:p2["offs"][2]]
    common.check(s1_bytes[0x26:0x28] == b"\xff\x7f", f"Expected 0x7FFF pad on odd sec[1] entry, got {s1_bytes[0x26:0x28].hex()}")
    s1_parsed = common.parse_ksts_sec1(s1_bytes)
    common.check([r for r, _, _ in s1_parsed] == [0x00, 0x08, 0x18, 0x28], f"Unexpected remapped sec[1] offs: {s1_parsed}")

    # Verify sec[4] 0x01xxxxxx and 0x03xxxxxx remapping
    s4_bytes = rebuilt[p2["offs"][4]:p2["offs"][5]]
    s4_words = struct.unpack("<11I", s4_bytes)
    expected_s4 = (
        0x0000000A, 0x01000008, 0x01000028,
        0x0100001D, 0x01000018,
        0x01000025, 0x0300000C,
        0x00000018, 0x06000000,
        0x01000017,
        0x00000000,
    )
    common.check(s4_words == expected_s4, f"Bad remapped sec[4]: {tuple(hex(w) for w in s4_words)}")
    common.check(len(common.walk_ksts_sec4_sec1_refs(s4_bytes, {0x00, 0x08, 0x18, 0x28})) == 3, "Expected 3 sec[4] 0x01 refs")

    # Verify sec[6] remapping
    s6_words = struct.unpack("<7I", p2["sec67"])
    expected_s6 = (2, 0x01000008, 0x01000000, 0x10, 0x01000018, 0x01000028, 0x20)
    common.check(s6_words == expected_s6, f"Bad remapped sec[6]: {tuple(hex(w) for w in s6_words)}")
    common.check(len(common.walk_ksts_sec6_sec1_refs(p2["sec67"], {0x00, 0x08, 0x18, 0x28})) == 4, "Expected 4 sec[6] 0x01 refs")
    print("[TEST-PIPE] KSTS sec[1] choices & VM/sec[6] remapping: PASS")


def _test_font_glyph_codec_and_patches() -> None:
    # Build synthetic 20x20 4bpp test bitmap covering literals, horizontal/vertical runs, and full 10x16 rects
    bmp = bytearray(200)
    for y in range(2, 6):
        for x in range(1, 5):
            bmp[y * 10 + x] = 0xAF
    bmp[19 * 10 + 9] = 0x5C
    bmp_b = bytes(bmp)
    enc = common.encode_font_glyph(bmp_b)
    common.check(common.decode_font_glyph(enc) == bmp_b, "Synthetic font glyph round-trip failed")

    # Verify 94-glyph ASCII font block, table/VWF patches, and PH[1] bounds
    blob, tbl_patches, vwf_patches = common.get_elf_font_glyph_patches()
    common.check(len(blob) > 0 and len(blob) % 4 == 0, f"Unexpected font glyph blob size: {len(blob)}")
    common.check(
        common.ELF_JPFL_SEG_END_VADDR <= common.ELF_FONT_GLYPH_PATCH_VADDR,
        "ELF_FONT_GLYPH_PATCH_VADDR must follow ELF_JPFL_SEG_END_VADDR",
    )
    common.check(
        common.ELF_FONT_GLYPH_PATCH_VADDR + len(blob) <= common.ELF_PH1_END_VADDR,
        "Font glyph blob overflows ELF_PH1_END_VADDR",
    )
    common.check(len(tbl_patches) == 94 and len(vwf_patches) == 94, f"Expected 94 glyph patches, got {len(tbl_patches)}/{len(vwf_patches)}")
    by_label_tbl = {}
    by_label_vwf = {}
    for (va, orig_u32, new_u32, label), (v_va, orig_v, new_v, v_label) in zip(tbl_patches, vwf_patches):
        target_va = common.FONT_GLYPH_DATA_VADDR + new_u32
        off = target_va - common.ELF_FONT_GLYPH_PATCH_VADDR
        common.check(0 <= off < len(blob), f"Patch {label} target out of blob bounds: 0x{target_va:08X}")
        common.check(new_u32 != orig_u32, f"Patch {label} is a no-op")
        common.check(len(orig_v) == 2 and len(new_v) == 2 and new_v[1] >= 1, f"Bad VWF for {v_label}")
        by_label_tbl[label] = off
        by_label_vwf[v_label] = tuple(new_v)

    # Verify all 94 glyphs decode cleanly, comma != period, and hyphen is narrow (<= 10 px)
    import json
    with open(common.EN_FONT_GLYPHS_PATH, "r", encoding="utf-8") as f:
        fdict = {r["char"]: r for r in json.load(f)["glyphs"]}
    common.check(len(fdict) == 94, f"Expected 94 entries in {common.EN_FONT_GLYPHS_PATH}")
    for ch, rec in fdict.items():
        common.check(len(common.decode_font_glyph(bytes.fromhex(rec["enc_hex"]))) == 200, f"Decode failed for {ch!r}")
    comma_bmp = common.decode_font_glyph(bytes.fromhex(fdict[","]["enc_hex"]))
    period_bmp = common.decode_font_glyph(bytes.fromhex(fdict["."]["enc_hex"]))
    common.check(comma_bmp != period_bmp, "Patched comma and period bitmaps must differ")
    comma_rows = [y for y in range(20) if any(comma_bmp[y * 10:(y + 1) * 10])]
    period_rows = [y for y in range(20) if any(period_bmp[y * 10:(y + 1) * 10])]
    common.check(max(comma_rows) >= max(period_rows) + 2, f"Comma must descend >=2 rows below period: {comma_rows} vs {period_rows}")
    common.check(fdict["-"]["new_vwf"][1] <= 10, f"Expected narrow hyphen <= 10px, got {fdict['-']['new_vwf']}")

    # Verify Scout bio 0.85x helper layout and jal encoding
    sb_blob, sb_patches = common.get_elf_scout_bio_helper()
    common.check(len(sb_blob) == 76 and len(sb_blob) % 4 == 0, f"Unexpected scout bio helper size: {len(sb_blob)}")
    common.check(
        common.ELF_NAME14_CODE_VADDR < common.ELF_SCOUT_BIO_HELPER_VADDR,
        "Scout bio helper must follow ELF_NAME14_CODE_VADDR",
    )
    common.check(
        common.ELF_SCOUT_BIO_HELPER_VADDR + len(sb_blob) <= common.ELF_JPFL_TBL_VADDR,
        "Scout bio helper overlaps JPFL table",
    )
    exp_jal = (3 << 26) | ((common.ELF_SCOUT_BIO_HELPER_VADDR >> 2) & 0x03FFFFFF)
    common.check(
        len(sb_patches) == 3 and sb_patches[0][2] == exp_jal,
        "Scout bio helper jal mismatch",
    )
    print("[TEST-PIPE] Font glyph codec & 94-glyph ASCII/scout-bio patches: PASS")


def main() -> None:
    _test_elf_relocation()
    _test_ksts_heuristic_and_rebuild()
    _test_ksts_sec1_choices_and_vm_remap()
    _test_project_bin_and_gfx_manifest()
    _test_font_glyph_codec_and_patches()
    print("[TEST-PIPE] ALL SYNTHETIC PIPELINE TESTS PASSED!")


if __name__ == "__main__":
    main()
