"""Save-compatible 14-character ASCII Name Entry patch for SLPM_656.80.

Encodes 9..14 printable ASCII names into the existing 18-byte uint16_t[9] save slots using:
  - u16[0]      = 0x7FFE sentinel (unused; max valid glyph ID is 0x0E30)
  - bytes[2..15] = up to 14 raw ASCII bytes (0x20..0x7E, zero-padded)
  - u16[8]      = 0x7FFF native terminator
Names with <= 8 characters or containing any non-ASCII glyph stay in native uint16_t[9] format.

Placed in repurposed PH[1] at common.ELF_NAME14_CODE_VADDR (0x00611080..0x00611FFF).
"""
import argparse
import os
import struct
import sys
from typing import List, Tuple

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import common
import jpfl_interp_patch as jp

CODE_VADDR = common.ELF_NAME14_CODE_VADDR
CODE_MAX_BYTES = common.ELF_JPFL_TBL_VADDR - CODE_VADDR
NAME_MAX = common.NAME14_MAX_CHARS
ASCII_SENTINEL = 0x7FFE
TERM_GLYPH = 0x7FFF
MYSTR_ASSIGN_U16 = 0x00305830
ASCII_TABLE_VA = common.ASCII_TABLE_VADDR
ASCII_COUNT = 95  # 0x20..0x7E


def _jal_word(target_va: int) -> int:
    common.check((target_va & 3) == 0, f"Unaligned jal target: 0x{target_va:08X}")
    return (3 << 26) | ((target_va >> 2) & 0x03FFFFFF)


def build_name14_blob() -> Tuple[bytes, List[Tuple[int, int, int, str]]]:
    """Assemble unpack_name14_assign + pack_name14_write and return (blob, 64 ELF patches)."""
    asm = jp.MipsAsm(CODE_VADDR)

    # ------------------------------------------------------------------
    # unpack_name14_assign(a0=MyStringImpl*, a1=const uint16_t* src)
    # ------------------------------------------------------------------
    unpack_va = asm.pc()
    asm.beq(jp.A1, jp.ZERO, "unpack_fast")
    asm.nop()
    asm.lhu(jp.T0, 0, jp.A1)
    asm.ori(jp.T1, jp.ZERO, ASCII_SENTINEL)
    asm.bne(jp.T0, jp.T1, "unpack_fast")
    asm.nop()

    # Packed path: decode up to 14 ASCII bytes at a1+2 into uint16_t tmp[15] at sp+0
    asm.addiu(jp.SP, jp.SP, -48)
    asm.sd(jp.RA, 32, jp.SP)
    asm.daddu(jp.T0, jp.ZERO, jp.ZERO)      # i = 0
    asm.li32(jp.T3, ASCII_TABLE_VA)         # ascii_to_glyph table
    asm.addiu(jp.T4, jp.ZERO, NAME_MAX)     # 14

    asm.label("dec_loop")
    asm.addu(jp.T1, jp.A1, jp.T0)
    asm.lbu(jp.T1, 2, jp.T1)
    asm.beq(jp.T1, jp.ZERO, "dec_done")
    asm.nop()
    asm.addiu(jp.T1, jp.T1, -0x20)
    asm.sltiu(jp.T2, jp.T1, ASCII_COUNT)
    asm.beq(jp.T2, jp.ZERO, "dec_store")
    asm.daddu(jp.V0, jp.ZERO, jp.ZERO)      # delay slot: fallback space glyph 0x0000
    asm.sll(jp.T1, jp.T1, 1)
    asm.addu(jp.T1, jp.T3, jp.T1)
    asm.lhu(jp.V0, 0, jp.T1)

    asm.label("dec_store")
    asm.sll(jp.T2, jp.T0, 1)
    asm.addu(jp.T2, jp.SP, jp.T2)
    asm.sh(jp.V0, 0, jp.T2)
    asm.addiu(jp.T0, jp.T0, 1)
    asm.bne(jp.T0, jp.T4, "dec_loop")
    asm.nop()

    asm.label("dec_done")
    asm.sll(jp.T2, jp.T0, 1)
    asm.addu(jp.T2, jp.SP, jp.T2)
    asm.ori(jp.V0, jp.ZERO, TERM_GLYPH)
    asm.sh(jp.V0, 0, jp.T2)
    asm.jal_abs(MYSTR_ASSIGN_U16)
    asm.daddu(jp.A1, jp.SP, jp.ZERO)        # delay slot: a1 = tmp (a0 preserved)
    asm.ld(jp.RA, 32, jp.SP)
    asm.jr(jp.RA)
    asm.addiu(jp.SP, jp.SP, 48)

    asm.label("unpack_fast")
    asm.j_abs(MYSTR_ASSIGN_U16)
    asm.nop()

    # ------------------------------------------------------------------
    # pack_name14_write(a0=uint16_t* dst, a1=const uint16_t* src) [leaf]
    # ------------------------------------------------------------------
    pack_va = asm.pc()
    asm.ori(jp.T7, jp.ZERO, TERM_GLYPH)
    asm.daddu(jp.T0, jp.ZERO, jp.ZERO)      # len = 0
    asm.addiu(jp.T6, jp.ZERO, NAME_MAX)     # 14

    asm.label("cnt_loop")
    asm.sll(jp.T1, jp.T0, 1)
    asm.addu(jp.T1, jp.A1, jp.T1)
    asm.lhu(jp.T2, 0, jp.T1)
    asm.beq(jp.T2, jp.T7, "cnt_done")
    asm.nop()
    asm.addiu(jp.T0, jp.T0, 1)
    asm.bne(jp.T0, jp.T6, "cnt_loop")
    asm.nop()

    asm.label("cnt_done")
    asm.slti(jp.T1, jp.T0, 9)
    asm.bne(jp.T1, jp.ZERO, "write_native")
    asm.nop()

    # Length 9..14: map every glyph to printable ASCII (0x20..0x7E) or fall back to 8 native glyphs
    asm.li32(jp.T3, ASCII_TABLE_VA)
    asm.addiu(jp.T6, jp.ZERO, ASCII_COUNT)
    asm.daddu(jp.T1, jp.ZERO, jp.ZERO)      # i = 0

    asm.label("pack_loop")
    asm.sll(jp.T2, jp.T1, 1)
    asm.addu(jp.T2, jp.A1, jp.T2)
    asm.lhu(jp.T4, 0, jp.T2)                # g = src[i]
    asm.daddu(jp.T5, jp.ZERO, jp.ZERO)      # j = 0

    asm.label("scan_loop")
    asm.sll(jp.V0, jp.T5, 1)
    asm.addu(jp.V0, jp.T3, jp.V0)
    asm.lhu(jp.V0, 0, jp.V0)
    asm.beq(jp.V0, jp.T4, "found_ascii")
    asm.nop()
    asm.addiu(jp.T5, jp.T5, 1)
    asm.bne(jp.T5, jp.T6, "scan_loop")
    asm.nop()

    # Non-ASCII glyph found -> truncate safely to 8 native uint16_t glyphs + 0x7FFF
    asm.addiu(jp.T0, jp.ZERO, 8)
    asm.beq(jp.ZERO, jp.ZERO, "write_native")
    asm.nop()

    asm.label("found_ascii")
    asm.addiu(jp.V1, jp.T5, 0x20)
    asm.addu(jp.A2, jp.A0, jp.T1)
    asm.sb(jp.V1, 2, jp.A2)
    asm.addiu(jp.T1, jp.T1, 1)
    asm.bne(jp.T1, jp.T0, "pack_loop")
    asm.nop()

    # Zero-pad bytes[2 + len .. 15]
    asm.addiu(jp.T6, jp.ZERO, NAME_MAX)
    asm.label("pad_check")
    asm.beq(jp.T1, jp.T6, "pad_done")
    asm.nop()
    asm.addu(jp.A2, jp.A0, jp.T1)
    asm.sb(jp.ZERO, 2, jp.A2)
    asm.beq(jp.ZERO, jp.ZERO, "pad_check")
    asm.addiu(jp.T1, jp.T1, 1)

    asm.label("pad_done")
    asm.ori(jp.V0, jp.ZERO, ASCII_SENTINEL)
    asm.sh(jp.V0, 0, jp.A0)
    asm.jr(jp.RA)
    asm.sh(jp.T7, 16, jp.A0)

    # Native uint16_t[len] + 0x7FFF writer (len in t0, 0 <= len <= 8)
    asm.label("write_native")
    asm.daddu(jp.T1, jp.ZERO, jp.ZERO)
    asm.label("nat_check")
    asm.beq(jp.T1, jp.T0, "nat_done")
    asm.nop()
    asm.sll(jp.T2, jp.T1, 1)
    asm.addu(jp.A2, jp.A1, jp.T2)
    asm.lhu(jp.V0, 0, jp.A2)
    asm.addu(jp.A3, jp.A0, jp.T2)
    asm.sh(jp.V0, 0, jp.A3)
    asm.beq(jp.ZERO, jp.ZERO, "nat_check")
    asm.addiu(jp.T1, jp.T1, 1)

    asm.label("nat_done")
    asm.sll(jp.T2, jp.T0, 1)
    asm.addu(jp.A3, jp.A0, jp.T2)
    asm.jr(jp.RA)
    asm.sh(jp.T7, 0, jp.A3)

    blob = asm.finalize()
    common.check(len(blob) <= CODE_MAX_BYTES, f"name14 blob too large: {len(blob)} > {CODE_MAX_BYTES}")

    jal_unpack = _jal_word(unpack_va)
    jal_pack = _jal_word(pack_va)

    patches: List[Tuple[int, int, int, str]] = [
        # --- Storage hooks (13 words) ---
        (0x00305B34, 0x0C0C160C, jal_unpack, "MyString(u16*) unpack 0x7FFE"),
        (0x0035A600, 0x24060008, 0x2406000E, "set_team_name max 8->14"),
        (0x0035A61C, 0x96030000, 0x24440022, "set_team_name dst=save+0x22"),
        (0x0035A620, 0x24440022, jal_pack, "set_team_name jal pack_name14_write"),
        (0x0035A624, 0x24027FFF, 0x0200282D, "set_team_name delay: a1=s0"),
        (0x0035A628, 0x10620009, 0x1000000B, "set_team_name b 0x0035A658"),
        (0x0035A62C, 0x00000000, 0x00000000, "set_team_name nop"),
        (0x002B5A84, 0x24060008, 0x2406000E, "set_saved_team_name max 8->14"),
        (0x002B5AA4, 0x94440000, 0x26040064, "set_saved_team_name dst=s0+0x64"),
        (0x002B5AA8, 0x24037FFF, jal_pack, "set_saved_team_name jal pack_name14_write"),
        (0x002B5AAC, 0x10830008, 0x0040282D, "set_saved_team_name delay: a1=v0"),
        (0x002B5AB0, 0x26050064, 0x10000009, "set_saved_team_name b 0x002B5AD8"),
        (0x002B5AB4, 0xA4A40000, 0x00000000, "set_saved_team_name nop"),

        # --- Name Entry class alloc & relocated 14-slot arrays (50 words) ---
        # text_objs[14]: 0x00A0 -> 0x04E0, MyString slots[14]: 0x00C0 -> 0x0518 (slots[13] = 0x054C)
        (0x00319528, 0x240404DC, 0x24040560, "NameEntry alloc 0x4DC->0x560"),
        (0x00319594, 0x260400C0, 0x26040518, "NameEntry ctor slots base"),
        (0x003195AC, 0x24080008, 0x2408000E, "NameEntry ctor slots count 8->14"),
        (0x003195F8, 0x262400C0, 0x26240518, "NameEntry dtor slots base"),
        (0x0031960C, 0x24070008, 0x2407000E, "NameEntry dtor slots count 8->14"),
        (0x003198E0, 0x2411FF76, 0x2411FF70, "NameEntry init slot0 x=-138->-144"),
        (0x00319918, 0x264500C0, 0x26450518, "NameEntry init slots base"),
        (0x003199C4, 0x2A020008, 0x2A02000E, "NameEntry init loop 8->14"),
        (0x003199C8, 0x26310027, 0x26310016, "NameEntry init step 39->22"),
        (0x003199D8, 0xAE5300A0, 0xAE5304E0, "NameEntry init text_objs store"),
        (0x003199E4, 0x2AC10008, 0x2AC1000E, "NameEntry init cursor clamp check 8->14"),
        (0x003199F8, 0x24160007, 0x2416000D, "NameEntry init cursor max 7->13"),
        (0x00319F28, 0x8C8200A0, 0x8C8204E0, "NameEntry fade-in text_objs load"),
        (0x00319F3C, 0x28620008, 0x2862000E, "NameEntry fade-in loop 8->14"),
        (0x0031A000, 0x2A220008, 0x2A22000E, "NameEntry del check 8->14"),
        (0x0031A018, 0x2A210007, 0x2A21000D, "NameEntry del shift check 7->13"),
        (0x0031A034, 0x264500C0, 0x26450518, "NameEntry del clear slots base"),
        (0x0031A058, 0x264500C0, 0x26450518, "NameEntry del shift dst slots base"),
        (0x0031A064, 0x244600C0, 0x24460518, "NameEntry del shift src slots base"),
        (0x0031A078, 0x2A220007, 0x2A22000D, "NameEntry del shift loop 7->13"),
        (0x0031A3E8, 0x8C8200A0, 0x8C8204E0, "NameEntry fade-out text_objs load"),
        (0x0031A3FC, 0x28620008, 0x2862000E, "NameEntry fade-out loop 8->14"),
        (0x0031A58C, 0x24110008, 0x2411000E, "NameEntry confirm end sentinel 8->14"),
        (0x0031A5A8, 0x26A400C0, 0x26A40518, "NameEntry confirm ltrim slots base"),
        (0x0031A5D8, 0x2A820008, 0x2A82000E, "NameEntry confirm ltrim loop 8->14"),
        (0x0031A5E8, 0x24140007, 0x2414000D, "NameEntry confirm rtrim idx 7->13"),
        (0x0031A5EC, 0x2615001C, 0x26150034, "NameEntry confirm rtrim off 28->52"),
        (0x0031A600, 0x26A400C0, 0x26A40518, "NameEntry confirm rtrim slots base"),
        (0x0031A67C, 0x268600C0, 0x26860518, "NameEntry confirm concat slots base"),
        (0x0031A7EC, 0x28410008, 0x2841000E, "NameEntry ins shift check 8->14"),
        (0x0031A7F4, 0x24110007, 0x2411000D, "NameEntry ins shift idx 7->13"),
        (0x0031A7F8, 0x2612001C, 0x26120034, "NameEntry ins shift off 28->52"),
        (0x0031A804, 0x264500C0, 0x26450518, "NameEntry ins shift clear base"),
        (0x0031A828, 0x264500C0, 0x26450518, "NameEntry ins shift dst base"),
        (0x0031A834, 0x244600C0, 0x24460518, "NameEntry ins shift src base"),
        (0x0031AB40, 0x244500C0, 0x24450518, "NameEntry ins write slots base"),
        (0x0031AB58, 0x28410008, 0x2841000E, "NameEntry ins advance check 8->14"),
        (0x0031AB74, 0x24020007, 0x2402000D, "NameEntry ins advance max 7->13"),
        (0x0031AC1C, 0x264400C0, 0x26440518, "NameEntry del scan slots base"),
        (0x0031AC54, 0x2A220008, 0x2A22000E, "NameEntry del scan loop 8->14"),
        (0x0031AC94, 0x260500DC, 0x2605054C, "NameEntry del clear last slot[13]"),
        (0x0031AF00, 0x28410008, 0x2841000E, "NameEntry L1/R1 clamp check 8->14"),
        (0x0031AF1C, 0x24020007, 0x2402000D, "NameEntry L1/R1 clamp max 7->13"),
        (0x0031B294, 0x00041880, 0x24010016, "NameEntry cursor X: addiu at, zero, 22"),
        (0x0031B298, 0x00641821, 0x00810018, "NameEntry cursor X: mult a0, at"),
        (0x0031B29C, 0x000318C0, 0x00001812, "NameEntry cursor X: mflo v1"),
        (0x0031B2A0, 0x00641823, 0x00000000, "NameEntry cursor X: nop"),
        (0x0031B830, 0x260500C0, 0x26050518, "NameEntry redraw slots base"),
        (0x0031B834, 0x8E0400A0, 0x8E0404E0, "NameEntry redraw text_objs load"),
        (0x0031B850, 0x2A220008, 0x2A22000E, "NameEntry redraw loop 8->14"),

        # --- Name validator NG-word bypass (1 word) ---
        # Skip Konami's fid=2177 NG substring loop (bans "ea"/"um", blocking "Team<leader>")
        # while keeping empty (return 3) and all-space (return 2) checks and destructor cleanup.
        (0x00358A98, 0x1020002D, 0x1000002D, "Name validator skip NG substring list (keep empty/space checks)"),
    ]
    return blob, patches


def get_entry_vaddrs() -> Tuple[int, int]:
    """Return (unpack_va, pack_va) entry points inside CODE_VADDR."""
    _, patches = build_name14_blob()
    unpack_va = (patches[0][2] & 0x03FFFFFF) << 2
    pack_va = (patches[3][2] & 0x03FFFFFF) << 2
    return unpack_va, pack_va


def _self_test_structure(blob: bytes, patches: List[Tuple[int, int, int, str]]) -> None:
    common.check(len(blob) % 4 == 0 and 0 < len(blob) <= CODE_MAX_BYTES, f"Bad blob size: {len(blob)}")
    common.check(len(patches) == 64, f"Expected 64 patches, got {len(patches)}")
    seen = set()
    for va, orig_w, new_w, label in patches:
        common.check(va not in seen, f"Duplicate patch addr: 0x{va:08X}")
        seen.add(va)
        common.check((va & 3) == 0, f"Unaligned patch addr: 0x{va:08X} ({label})")
        common.check(0 <= orig_w <= 0xFFFFFFFF and 0 <= new_w <= 0xFFFFFFFF, f"Invalid word @ 0x{va:08X}")
    # Check stack balance in blob
    words = struct.unpack(f"<{len(blob)//4}I", blob)
    sp_delta = 0
    for i, w in enumerate(words):
        if ((w >> 16) & 0xFFFF) == 0x27BD:  # addiu sp, sp, imm
            imm = w & 0xFFFF
            simm = imm - 0x10000 if imm >= 0x8000 else imm
            sp_delta += simm
            common.check(simm % 16 == 0, f"Unaligned SP adjust {simm} at +0x{i*4:X}")
    common.check(sp_delta == 0, f"Unbalanced SP total delta: {sp_delta}")


def main() -> None:
    ap = argparse.ArgumentParser(description="Build and verify the 14-character Name Entry MIPS patch.")
    ap.add_argument("--no-iso", action="store_true", help="Skip checking original words in ORIG_ISO")
    args = ap.parse_args()

    blob, patches = build_name14_blob()
    _self_test_structure(blob, patches)
    unpack_va, pack_va = get_entry_vaddrs()
    print(
        f"[NAME14] Blob: {len(blob)} bytes ({len(blob)//4} insns) @ 0x{CODE_VADDR:08X}..0x{CODE_VADDR+len(blob):08X} "
        f"(unpack=0x{unpack_va:08X}, pack=0x{pack_va:08X})"
    )
    if args.no_iso:
        print(f"[NAME14] Skipped ORIG_ISO hook-word check (--no-iso); {len(patches)} patch descriptors built.")
    else:
        elf = common.read_iso_file(common.ORIG_ISO, "/SLPM_656.80;1")
        for va, orig_w, _, label in patches:
            cur_w = struct.unpack_from("<I", elf, common.v2f(va))[0]
            common.check(cur_w == orig_w, f"ORIG mismatch @ 0x{va:08X} ({label}): got 0x{cur_w:08X}, expected 0x{orig_w:08X}")
        print(f"[NAME14] Verified all {len(patches)} original instruction words in SLPM_656.80.")
    print("[NAME14] ALL SELF-TESTS PASSED!")


if __name__ == "__main__":
    main()
