"""MIPS R5900 runtime 60 FPS sub-frame interpolator for SLPM_656.80's JPFL UI engine.

Placed inside repurposed PH[1]:
  - 0x00610000..0x00610FFF : Code cave (<= 4 KB)
  - 0x00612000..0x00619FFF : 512-slot x 64-byte sprite interpolation table (32 KB, zero-init)

Hooks:
  - 0x00301E00 (PlaceObject sprite apply) -> snapshots previous mat/cx before applying target
  - 0x003011B0 (Sprite render build)      -> interpolates mat/cx across sub-frames
  - 0x00302720 (MovieClip render build)   -> interpolates mat/cx across sub-frames
  - 0x00302A24 (Button render build)      -> interpolates mat/cx across sub-frames
"""
import struct
from typing import Dict, List, Optional, Tuple

CODE_VADDR = 0x00610000
TBL_VADDR = 0x00612000
SEG_END_VADDR = 0x0061A000
CODE_MAX_BYTES = 0x1000

ORIG_APPLY_SPRITE = 0x00300730
ORIG_COPY_CX = 0x00300810
ORIG_BUILD_MAT = 0x003008A0
SYS_FPS_ADDR = 0x0058DAE4  # lui 0x0059; lw -0x251C

# MIPS register aliases
ZERO, AT, V0, V1 = 0, 1, 2, 3
A0, A1, A2, A3 = 4, 5, 6, 7
T0, T1, T2, T3, T4, T5, T6, T7 = 8, 9, 10, 11, 12, 13, 14, 15
S0, S1, S2, S3, S4, S5, S6, S7 = 16, 17, 18, 19, 20, 21, 22, 23
T8, T9, K0, K1, GP, SP, FP, RA = 24, 25, 26, 27, 28, 29, 30, 31

# Float constants
F32_ZERO = 0x00000000
F32_POINT2 = 0x3E4CCCCD     # 0.2f
F32_EPS_LO = 0x3C23D70A     # 0.01f
F32_EPS_HI = 0x3F7D70A4     # 0.99f
F32_ONE = 0x3F800000        # 1.0f
F32_MAX_POS_D = 0x43820000  # 260.0f


def _check(cond: bool, msg: str) -> None:
    if not cond:
        raise RuntimeError(msg)


class MipsAsm:
    def __init__(self, base_va: int):
        self.base_va = base_va
        self.words: List[int] = []
        self.labels: Dict[str, int] = {}
        self.fixups: List[Tuple[int, str, str]] = []  # (idx, kind, target_label)

    def pc(self) -> int:
        return self.base_va + len(self.words) * 4

    def label(self, name: str) -> None:
        _check(name not in self.labels, f"Duplicate label {name}")
        self.labels[name] = self.pc()

    def emit(self, w: int) -> None:
        self.words.append(w & 0xFFFFFFFF)

    def nop(self) -> None:
        self.emit(0)

    def _r(self, rs: int, rt: int, rd: int, sh: int, fn: int) -> None:
        self.emit(((rs & 31) << 21) | ((rt & 31) << 16) | ((rd & 31) << 11) | ((sh & 31) << 6) | (fn & 63))

    def _i(self, op: int, rs: int, rt: int, imm: int) -> None:
        self.emit(((op & 63) << 26) | ((rs & 31) << 21) | ((rt & 31) << 16) | (imm & 0xFFFF))

    def _j(self, op: int, target_va: int) -> None:
        _check((target_va & 3) == 0, f"Unaligned jump target: {hex(target_va)}")
        self.emit(((op & 63) << 26) | ((target_va >> 2) & 0x03FFFFFF))

    # Integer ALU / shifts / moves
    def daddu(self, rd, rs, rt): self._r(rs, rt, rd, 0, 0x2D)
    def addu(self, rd, rs, rt): self._r(rs, rt, rd, 0, 0x21)
    def subu(self, rd, rs, rt): self._r(rs, rt, rd, 0, 0x23)
    def xor(self, rd, rs, rt): self._r(rs, rt, rd, 0, 0x26)
    def sll(self, rd, rt, sh): self._r(0, rt, rd, sh, 0x00)
    def srl(self, rd, rt, sh): self._r(0, rt, rd, sh, 0x02)
    def slti(self, rt, rs, imm): self._i(0x0A, rs, rt, imm)
    def sltiu(self, rt, rs, imm): self._i(0x0B, rs, rt, imm)
    def addiu(self, rt, rs, imm): self._i(0x09, rs, rt, imm)
    def andi(self, rt, rs, imm): self._i(0x0C, rs, rt, imm)
    def ori(self, rt, rs, imm): self._i(0x0D, rs, rt, imm)
    def lui(self, rt, imm): self._i(0x0F, 0, rt, imm)
    def li32(self, rt, val: int):
        val &= 0xFFFFFFFF
        hi = (val >> 16) & 0xFFFF
        lo = val & 0xFFFF
        if hi == 0 and lo < 0x8000:
            self.ori(rt, ZERO, lo)
        else:
            self.lui(rt, hi)
            if lo != 0:
                self.ori(rt, rt, lo)

    # Loads / stores
    def lh(self, rt, imm, rs): self._i(0x21, rs, rt, imm)
    def lw(self, rt, imm, rs): self._i(0x23, rs, rt, imm)
    def lbu(self, rt, imm, rs): self._i(0x24, rs, rt, imm)
    def lhu(self, rt, imm, rs): self._i(0x25, rs, rt, imm)
    def sb(self, rt, imm, rs): self._i(0x28, rs, rt, imm)
    def sh(self, rt, imm, rs): self._i(0x29, rs, rt, imm)
    def sw(self, rt, imm, rs): self._i(0x2B, rs, rt, imm)
    def ld(self, rt, imm, rs): self._i(0x37, rs, rt, imm)
    def sd(self, rt, imm, rs): self._i(0x3F, rs, rt, imm)
    def lwc1(self, ft, imm, rs): self._i(0x31, rs, ft, imm)
    def swc1(self, ft, imm, rs): self._i(0x39, rs, ft, imm)

    # COP1
    def _f(self, fmt, ft, fs, fd, fn):
        self.emit((0x11 << 26) | ((fmt & 31) << 21) | ((ft & 31) << 16) | ((fs & 31) << 11) | ((fd & 31) << 6) | (fn & 63))

    def mfc1(self, rt, fs): self._f(0, rt, fs, 0, 0)
    def mtc1(self, rt, fs): self._f(4, rt, fs, 0, 0)
    def add_s(self, fd, fs, ft): self._f(16, ft, fs, fd, 0)
    def sub_s(self, fd, fs, ft): self._f(16, ft, fs, fd, 1)
    def mul_s(self, fd, fs, ft): self._f(16, ft, fs, fd, 2)
    def div_s(self, fd, fs, ft): self._f(16, ft, fs, fd, 3)
    def abs_s(self, fd, fs): self._f(16, 0, fs, fd, 5)
    def mov_s(self, fd, fs): self._f(16, 0, fs, fd, 6)
    def cvt_w_s(self, fd, fs): self._f(16, 0, fs, fd, 36)
    def cvt_s_w(self, fd, fs): self._f(20, 0, fs, fd, 32)
    def c_lt_s(self, fs, ft): self._f(16, ft, fs, 0, 52)
    def c_le_s(self, fs, ft): self._f(16, ft, fs, 0, 54)

    # Branches / jumps
    def jr(self, rs): self._r(rs, 0, 0, 0, 0x08)
    def j_abs(self, target_va: int): self._j(2, target_va)
    def jal_abs(self, target_va: int): self._j(3, target_va)

    def _br(self, kind: str, rs: int, rt: int, target_label: str):
        idx = len(self.words)
        self.fixups.append((idx, "br", target_label))
        if kind == "beq": self._i(4, rs, rt, 0)
        elif kind == "bne": self._i(5, rs, rt, 0)
        elif kind == "blez": self._i(6, rs, 0, 0)
        elif kind == "bgtz": self._i(7, rs, 0, 0)
        elif kind == "bc1f": self._f(8, 0, 0, 0, 0)
        elif kind == "bc1t": self._f(8, 1, 0, 0, 0)
        else: raise ValueError(kind)

    def beq(self, rs, rt, lbl): self._br("beq", rs, rt, lbl)
    def bne(self, rs, rt, lbl): self._br("bne", rs, rt, lbl)
    def blez(self, rs, lbl): self._br("blez", rs, 0, lbl)
    def bgtz(self, rs, lbl): self._br("bgtz", rs, 0, lbl)
    def bc1f(self, lbl): self._br("bc1f", 0, 0, lbl)
    def bc1t(self, lbl): self._br("bc1t", 0, 0, lbl)
    def b(self, lbl): self._br("beq", ZERO, ZERO, lbl)

    def jal(self, target_label: str):
        idx = len(self.words)
        self.fixups.append((idx, "j", target_label))
        self._j(3, 0)

    def finalize(self) -> bytes:
        out = list(self.words)
        for idx, kind, lbl in self.fixups:
            _check(lbl in self.labels, f"Unknown label {lbl}")
            target_va = self.labels[lbl]
            pc = self.base_va + idx * 4
            if kind == "br":
                delta = (target_va - (pc + 4)) >> 2
                _check(-32768 <= delta <= 32767, f"Branch out of range to {lbl}: {delta}")
                out[idx] = (out[idx] & 0xFFFF0000) | (delta & 0xFFFF)
            elif kind == "j":
                _check(((pc + 4) >> 28) == (target_va >> 28), f"Jump region mismatch: {hex(pc)} -> {hex(target_va)}")
                out[idx] = (out[idx] & 0xFC000000) | ((target_va >> 2) & 0x03FFFFFF)
            else:
                raise ValueError(kind)
        return struct.pack(f"<{len(out)}I", *out)


def _v2f(va: int) -> int:
    return va - 0x00100000 + 0x80


def build_jpfl_interp_blob() -> Tuple[bytes, List[Tuple[int, int, int, str]]]:
    a = MipsAsm(CODE_VADDR)

    # ------------------------------------------------------------------
    # find_or_alloc_slot(a0=sprite_ptr, a1=alloc_flag) -> v0=slot_addr/0
    # Leaf helper; clobbers t0..t7, v0, v1
    # ------------------------------------------------------------------
    a.label("find_or_alloc_slot")
    a.srl(T0, A0, 4)
    a.srl(T1, A0, 13)
    a.xor(T0, T0, T1)
    a.andi(T0, T0, 0x1FF)          # t0 = base hash index
    a.lui(T2, TBL_VADDR >> 16)
    a.ori(T2, T2, TBL_VADDR & 0xFFFF)  # t2 = table base
    a.daddu(T3, ZERO, ZERO)        # t3 = probe counter k = 0
    a.daddu(T4, ZERO, ZERO)        # t4 = first empty/inactive candidate (0 if none)
    a.daddu(T7, ZERO, ZERO)        # t7 = slot addr at k=0 (eviction fallback)

    a.label("foa_loop")
    a.addu(T5, T0, T3)
    a.andi(T5, T5, 0x1FF)
    a.sll(T5, T5, 6)               # * 64
    a.addu(T5, T2, T5)             # t5 = slot_addr
    a.bne(T3, ZERO, "foa_not_first")
    a.nop()
    a.daddu(T7, T5, ZERO)
    a.label("foa_not_first")
    a.lw(T6, 0x00, T5)             # t6 = slot->sprite_ptr
    a.beq(T6, A0, "foa_found")
    a.nop()
    # Record first empty or inactive slot
    a.bne(T4, ZERO, "foa_next")
    a.nop()
    a.beq(T6, ZERO, "foa_save_cand")
    a.nop()
    a.lw(V1, 0x04, T5)             # slot->active
    a.bne(V1, ZERO, "foa_next")
    a.nop()
    a.label("foa_save_cand")
    a.daddu(T4, T5, ZERO)
    a.label("foa_next")
    a.addiu(T3, T3, 1)
    a.slti(V1, T3, 8)
    a.bne(V1, ZERO, "foa_loop")
    a.nop()

    # Not found
    a.bne(A1, ZERO, "foa_alloc")
    a.nop()
    a.jr(RA)
    a.daddu(V0, ZERO, ZERO)

    a.label("foa_alloc")
    a.bne(T4, ZERO, "foa_use_cand")
    a.nop()
    a.daddu(T4, T7, ZERO)          # fallback: evict probe slot 0
    a.label("foa_use_cand")
    a.sw(A0, 0x00, T4)
    a.sw(ZERO, 0x04, T4)
    a.jr(RA)
    a.daddu(V0, T4, ZERO)

    a.label("foa_found")
    a.jr(RA)
    a.daddu(V0, T5, ZERO)

    # ------------------------------------------------------------------
    # hook_place_apply(a0=sprite_list, a1=new_mat, a2=new_cx, a3=char_id)
    # Called from 0x00301E00 where caller's s5 = MovieClip*.
    # Frame size: 80 bytes (16-byte aligned).
    #   sp+0x00..0x3F: sd ra, s0..s6
    #   sp+0x40: f32 step
    # ------------------------------------------------------------------
    a.label("hook_place_apply")
    a.addiu(SP, SP, -80)
    a.sd(RA, 0x00, SP)
    a.sd(S0, 0x08, SP)
    a.sd(S1, 0x10, SP)
    a.sd(S2, 0x18, SP)
    a.sd(S3, 0x20, SP)
    a.sd(S4, 0x28, SP)
    a.sd(S5, 0x30, SP)
    a.sd(S6, 0x38, SP)

    a.daddu(S0, A0, ZERO)          # saved sprite_list
    a.daddu(S1, A1, ZERO)          # saved new_mat
    a.daddu(S2, A2, ZERO)          # saved new_cx
    a.daddu(S3, A3, ZERO)          # saved char_id
    a.daddu(S6, S5, ZERO)          # s6 = MovieClip* (from caller's s5)

    # Default step f0 = 0.2f
    a.li32(V0, F32_POINT2)
    a.mtc1(V0, 0)
    a.nop()

    # Try dynamic step = jpfl_fps / sys_fps from MovieClip* (s6)
    a.lw(V0, 0x00, S6)             # owner
    a.beq(V0, ZERO, "pa_have_step")
    a.nop()
    a.lui(V1, 0x0001)
    a.addu(V1, V0, V1)
    a.lw(V0, 0x1150, V1)           # jpfl header
    a.beq(V0, ZERO, "pa_have_step")
    a.nop()
    a.lui(V1, 0x0059)
    a.lw(V1, -0x251C, V1)          # sys_fps @ 0x0058DAE4
    a.blez(V1, "pa_have_step")
    a.nop()
    a.lwc1(1, 0x04, V0)            # f1 = jpfl_fps
    a.mtc1(V1, 2)
    a.nop()
    a.cvt_s_w(2, 2)                # f2 = float(sys_fps)
    a.div_s(0, 1, 2)               # f0 = jpfl_fps / sys_fps
    a.nop()

    a.label("pa_have_step")
    a.swc1(0, 0x40, SP)            # save step on stack

    # Compute can_interp -> s4 (0 or 1)
    a.daddu(S4, ZERO, ZERO)
    a.bne(S3, ZERO, "pa_can_done") # char_id != 0 -> brand new sprite / reset
    a.nop()
    a.lw(V0, 0x418, S6)            # mc_pending
    a.slti(V0, V0, 2)              # pending <= 1?
    a.beq(V0, ZERO, "pa_can_done")
    a.nop()
    a.bne(S1, ZERO, "pa_check_step")
    a.nop()
    a.beq(S2, ZERO, "pa_can_done") # neither mat nor cx
    a.nop()

    a.label("pa_check_step")
    a.li32(V0, F32_EPS_LO)
    a.mtc1(V0, 1)
    a.nop()
    a.c_lt_s(1, 0)                 # 0.01f < step
    a.bc1f("pa_can_done")
    a.nop()
    a.li32(V0, F32_EPS_HI)
    a.mtc1(V0, 1)
    a.nop()
    a.c_lt_s(0, 1)                 # step < 0.99f
    a.bc1f("pa_can_done")
    a.nop()
    a.addiu(S4, ZERO, 1)

    a.label("pa_can_done")
    a.daddu(S5, S0, ZERO)          # s5 = cur sprite node
    a.label("pa_walk")
    a.beq(S5, ZERO, "pa_walk_done")
    a.nop()

    a.beq(S4, ZERO, "pa_snap_off")
    a.nop()

    # Anti-teleport guard when new_mat != 0
    a.beq(S1, ZERO, "pa_snapshot")
    a.nop()
    a.li32(V0, F32_MAX_POS_D)
    a.mtc1(V0, 4)                  # f4 = 260.0f
    a.li32(V0, F32_ONE)
    a.mtc1(V0, 5)                  # f5 = 1.0f
    a.nop()
    # i = 0, 1: max delta 260.0f
    for i in range(2):
        a.lwc1(1, i * 4, S1)
        a.lwc1(2, 0x3C + i * 4, S5)
        a.sub_s(3, 1, 2)
        a.abs_s(3, 3)
        a.c_le_s(3, 4)
        a.bc1f("pa_snap_off")
        a.nop()
    # i = 2..5: max delta 1.0f
    for i in range(2, 6):
        a.lwc1(1, i * 4, S1)
        a.lwc1(2, 0x3C + i * 4, S5)
        a.sub_s(3, 1, 2)
        a.abs_s(3, 3)
        a.c_le_s(3, 5)
        a.bc1f("pa_snap_off")
        a.nop()

    a.label("pa_snapshot")
    a.daddu(A0, S5, ZERO)
    a.jal("find_or_alloc_slot")
    a.addiu(A1, ZERO, 1)           # alloc = 1
    # Copy 6 floats sprite+0x3C..0x53 -> slot+0x10..0x27
    for i in range(6):
        a.lw(T0, 0x3C + i * 4, S5)
        a.sw(T0, 0x10 + i * 4, V0)
    # Copy 8 halfwords sprite+0x58..0x67 -> slot+0x28..0x37
    for i in range(4):
        a.lw(T0, 0x58 + i * 4, S5)
        a.sw(T0, 0x28 + i * 4, V0)
    a.sw(ZERO, 0x08, V0)           # slot->t = 0.0f
    a.lw(T0, 0x40, SP)             # saved step
    a.sw(T0, 0x0C, V0)             # slot->step = step
    a.addiu(T0, ZERO, 1)
    a.b("pa_next")
    a.sw(T0, 0x04, V0)             # slot->active = 1

    a.label("pa_snap_off")
    a.daddu(A0, S5, ZERO)
    a.jal("find_or_alloc_slot")
    a.daddu(A1, ZERO, ZERO)        # alloc = 0
    a.beq(V0, ZERO, "pa_next")
    a.nop()
    a.sw(ZERO, 0x04, V0)           # slot->active = 0

    a.label("pa_next")
    a.b("pa_walk")
    a.lw(S5, 0x30, S5)             # sp = sp->next

    a.label("pa_walk_done")
    # Call original 0x00300730(s0, s1, s2, s3)
    a.daddu(A0, S0, ZERO)
    a.daddu(A1, S1, ZERO)
    a.daddu(A2, S2, ZERO)
    a.jal_abs(ORIG_APPLY_SPRITE)
    a.daddu(A3, S3, ZERO)

    a.ld(RA, 0x00, SP)
    a.ld(S0, 0x08, SP)
    a.ld(S1, 0x10, SP)
    a.ld(S2, 0x18, SP)
    a.ld(S3, 0x20, SP)
    a.ld(S4, 0x28, SP)
    a.ld(S5, 0x30, SP)
    a.ld(S6, 0x38, SP)
    a.jr(RA)
    a.addiu(SP, SP, 80)

    # ------------------------------------------------------------------
    # hook_build_interp(a0=sprite)
    # Replaces:
    #   jal 0x00300810(sprite+104, sprite+88)
    #   jal 0x003008A0(sprite, sprite+60)
    # Frame size: 96 bytes (16-byte aligned).
    #   sp+0x00..0x17: f32 tmp_mat[6]
    #   sp+0x18..0x27: s16 tmp_cx[8]
    #   sp+0x30..0x47: sd ra, s0, s1
    # ------------------------------------------------------------------
    a.label("hook_build_interp")
    a.addiu(SP, SP, -96)
    a.sd(RA, 0x30, SP)
    a.sd(S0, 0x38, SP)
    a.sd(S1, 0x40, SP)
    a.daddu(S0, A0, ZERO)

    a.jal("find_or_alloc_slot")
    a.daddu(A1, ZERO, ZERO)        # alloc = 0
    a.daddu(S1, V0, ZERO)
    a.beq(S1, ZERO, "bi_fast")
    a.nop()
    a.lw(V0, 0x04, S1)             # slot->active
    a.beq(V0, ZERO, "bi_fast")
    a.nop()

    # Active interpolation: t += step; clamp to 1.0f
    a.lwc1(2, 0x08, S1)            # f2 = t
    a.lwc1(3, 0x0C, S1)            # f3 = step
    a.li32(V0, F32_ONE)
    a.mtc1(V0, 4)                  # f4 = 1.0f
    a.add_s(2, 2, 3)               # f2 = t + step
    a.c_lt_s(2, 4)                 # t < 1.0f ?
    a.bc1t("bi_keep_active")
    a.nop()
    a.mov_s(2, 4)                  # t = 1.0f
    a.sw(ZERO, 0x04, S1)           # active = 0
    a.label("bi_keep_active")
    a.swc1(2, 0x08, S1)

    # Interpolate 6 floats: prev (s1+0x10) -> cur (s0+0x3C) into sp+0x00
    for i in range(6):
        a.lwc1(0, 0x10 + i * 4, S1)
        a.lwc1(1, 0x3C + i * 4, S0)
        a.sub_s(1, 1, 0)
        a.mul_s(1, 1, 2)
        a.add_s(0, 0, 1)
        a.swc1(0, i * 4, SP)

    # Interpolate 8 s16s: prev (s1+0x28) -> cur (s0+0x58) into sp+0x18
    for i in range(8):
        a.lh(T0, 0x28 + i * 2, S1)
        a.lh(T1, 0x58 + i * 2, S0)
        a.mtc1(T0, 0)
        a.mtc1(T1, 1)
        a.nop()
        a.cvt_s_w(0, 0)
        a.cvt_s_w(1, 1)
        a.sub_s(1, 1, 0)
        a.mul_s(1, 1, 2)
        a.add_s(0, 0, 1)
        a.cvt_w_s(0, 0)
        a.mfc1(T0, 0)
        a.sh(T0, 0x18 + i * 2, SP)

    a.addiu(A0, S0, 104)
    a.jal_abs(ORIG_COPY_CX)
    a.addiu(A1, SP, 0x18)

    a.daddu(A0, S0, ZERO)
    a.jal_abs(ORIG_BUILD_MAT)
    a.addiu(A1, SP, 0x00)
    a.b("bi_done")
    a.nop()

    a.label("bi_fast")
    a.addiu(A0, S0, 104)
    a.jal_abs(ORIG_COPY_CX)
    a.addiu(A1, S0, 88)
    a.daddu(A0, S0, ZERO)
    a.jal_abs(ORIG_BUILD_MAT)
    a.addiu(A1, S0, 60)

    a.label("bi_done")
    a.ld(RA, 0x30, SP)
    a.ld(S0, 0x38, SP)
    a.ld(S1, 0x40, SP)
    a.jr(RA)
    a.addiu(SP, SP, 96)

    blob = a.finalize()
    _check(len(blob) <= CODE_MAX_BYTES, f"JPFL interp code cave too big: {len(blob)} > {CODE_MAX_BYTES}")

    place_va = a.labels["hook_place_apply"]
    build_va = a.labels["hook_build_interp"]
    jal_place = 0x0C000000 | (place_va >> 2)
    jal_build = 0x0C000000 | (build_va >> 2)

    patches = [
        (0x00301E00, 0x0C0C01CC, jal_place, "JPFL PlaceObject snapshot hook"),
        (0x003011B0, 0x0C0C0204, jal_build, "JPFL Sprite build interp hook"),
        (0x003011B4, 0x26250058, 0x0220202D, "JPFL Sprite build arg0=s1"),
        (0x003011B8, 0x0220202D, 0x00000000, "JPFL Sprite build nop1"),
        (0x003011BC, 0x0C0C0228, 0x00000000, "JPFL Sprite build nop2"),
        (0x003011C0, 0x2625003C, 0x00000000, "JPFL Sprite build nop3"),
        (0x00302720, 0x0C0C0204, jal_build, "JPFL MovieClip build interp hook"),
        (0x00302724, 0x26050058, 0x0200202D, "JPFL MovieClip build arg0=s0"),
        (0x00302728, 0x0200202D, 0x00000000, "JPFL MovieClip build nop1"),
        (0x0030272C, 0x0C0C0228, 0x00000000, "JPFL MovieClip build nop2"),
        (0x00302730, 0x2605003C, 0x00000000, "JPFL MovieClip build nop3"),
        (0x00302A24, 0x0C0C0228, jal_build, "JPFL Button build interp hook"),
        (0x00302A28, 0x27A50040, 0x00000000, "JPFL Button build nop1"),
    ]
    return blob, patches


def _self_test(check_iso: bool = True) -> None:
    blob, patches = build_jpfl_interp_blob()
    n = len(blob) // 4
    words = struct.unpack(f"<{n}I", blob)
    print(f"[JPFL-INTERP] Code cave: {len(blob)} bytes ({n} insns) @ 0x{CODE_VADDR:08X}..0x{CODE_VADDR+len(blob):08X}")
    _check(len(blob) <= CODE_MAX_BYTES, f"JPFL interp code cave too big: {len(blob)} > {CODE_MAX_BYTES}")

    # Verify every branch/jump target is aligned and within code cave or known game functions
    known_ext = {ORIG_APPLY_SPRITE, ORIG_COPY_CX, ORIG_BUILD_MAT}
    sp_adds = []
    for i, w in enumerate(words):
        pc = CODE_VADDR + i * 4
        op = (w >> 26) & 0x3F
        if op in (4, 5, 6, 7) or (op == 17 and ((w >> 21) & 31) == 8):
            imm = w & 0xFFFF
            simm = imm - 0x10000 if imm >= 0x8000 else imm
            tgt = pc + 4 + simm * 4
            _check(CODE_VADDR <= tgt < CODE_VADDR + len(blob), f"Bad branch @ 0x{pc:08X} -> 0x{tgt:08X}")
        elif op == 3:
            tgt = (pc & 0xF0000000) | ((w & 0x03FFFFFF) << 2)
            _check((CODE_VADDR <= tgt < CODE_VADDR + len(blob)) or (tgt in known_ext), f"Bad jal @ 0x{pc:08X} -> 0x{tgt:08X}")
        elif op == 9 and ((w >> 21) & 31) == SP and ((w >> 16) & 31) == SP:
            imm = w & 0xFFFF
            simm = imm - 0x10000 if imm >= 0x8000 else imm
            sp_adds.append((pc, simm))

    # Check stack symmetry: (-80, +80) and (-96, +96)
    _check([d for _, d in sp_adds] == [-80, 80, -96, 96], f"Unexpected SP deltas: {sp_adds}")
    print(f"[JPFL-INTERP] Verified all branches, jumps, and stack frames: {[(hex(p), d) for p, d in sp_adds]}")

    if check_iso:
        # Verify all 13 hook original words match SLPM_656.80
        import os, sys
        sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
        import common
        elf = common.read_iso_file(common.ORIG_ISO, "/SLPM_656.80;1")
        for va, orig_w, new_w, lbl in patches:
            got = struct.unpack_from("<I", elf, _v2f(va))[0]
            _check(got == orig_w, f"Hook mismatch @ 0x{va:08X} ({lbl}): got 0x{got:08X}, expected 0x{orig_w:08X}")
            print(f"  hook 0x{va:08X}: 0x{orig_w:08X} -> 0x{new_w:08X} ({lbl})")
    else:
        print(f"[JPFL-INTERP] Skipped ORIG_ISO hook-word check (--no-iso); {len(patches)} patch descriptors built.")
    print("[JPFL-INTERP] ALL SELF-TESTS PASSED!")


if __name__ == "__main__":
    import argparse
    ap = argparse.ArgumentParser(description="Build and verify the JPFL 60 FPS MIPS interpolator blob.")
    ap.add_argument("--no-iso", action="store_true", help="Skip verifying hook original words against the source ISO")
    args = ap.parse_args()
    _self_test(check_iso=not args.no_iso)
