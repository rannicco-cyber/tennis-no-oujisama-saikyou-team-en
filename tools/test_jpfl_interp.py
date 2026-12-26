"""MIPS R5900 emulator-based unit tests for the 60 FPS JPFL interpolator.

Executes the real assembled machine code from `jpfl_interp_patch.build_jpfl_interp_blob()`
without requiring a PS2 ISO, verifying math, timing, anti-teleport/reset guards, linked-list
walking, hash-collision probing, inactive-slot reuse, eviction, and ABI preservation.
"""
import math
import os
import struct
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import common
import jpfl_interp_patch as jp
import name14_patch as n14


def _s16(v: int) -> int:
    v &= 0xFFFF
    return v - 0x10000 if v >= 0x8000 else v


def _s32(v: int) -> int:
    v &= 0xFFFFFFFF
    return v - 0x100000000 if v >= 0x80000000 else v


def _u32(v: int) -> int:
    return v & 0xFFFFFFFF


def _f32(v: float) -> float:
    return struct.unpack("<f", struct.pack("<f", v))[0]


def _f32_bits(v: float) -> int:
    return struct.unpack("<I", struct.pack("<f", v))[0]


def _bits_f32(b: int) -> float:
    return struct.unpack("<f", struct.pack("<I", b & 0xFFFFFFFF))[0]


class MiniMipsEE:
    """Minimal sparse-memory MIPS R5900 interpreter covering MipsAsm's exact instruction set."""

    def __init__(self):
        self.mem = {}  # addr -> byte (sparse or backed by regions)
        self.regions = []  # list of (base, bytearray)
        self.regs = [0] * 32
        self.fpr = [0] * 32  # raw IEEE-754 float32 bits
        self.fp_cond = False
        self.lo = 0
        self.stubs = {}

    def map_region(self, base: int, size: int, data: bytes = b"") -> None:
        buf = bytearray(size)
        if data:
            buf[:len(data)] = data
        self.regions.append((base, buf))

    def _locate(self, addr: int, width: int):
        addr &= 0xFFFFFFFF
        for base, buf in self.regions:
            if base <= addr and addr + width <= base + len(buf):
                return buf, addr - base
        raise MemoryError(f"Unmapped memory access at 0x{addr:08X} (width={width})")

    def read_u8(self, addr: int) -> int:
        buf, off = self._locate(addr, 1)
        return buf[off]

    def read_u16(self, addr: int) -> int:
        buf, off = self._locate(addr, 2)
        return struct.unpack_from("<H", buf, off)[0]

    def read_s16(self, addr: int) -> int:
        buf, off = self._locate(addr, 2)
        return struct.unpack_from("<h", buf, off)[0]

    def read_u32(self, addr: int) -> int:
        buf, off = self._locate(addr, 4)
        return struct.unpack_from("<I", buf, off)[0]

    def read_u64(self, addr: int) -> int:
        buf, off = self._locate(addr, 8)
        return struct.unpack_from("<Q", buf, off)[0]

    def read_f32(self, addr: int) -> float:
        return struct.unpack("<f", struct.pack("<I", self.read_u32(addr)))[0]

    def write_u8(self, addr: int, val: int) -> None:
        buf, off = self._locate(addr, 1)
        buf[off] = val & 0xFF

    def write_u16(self, addr: int, val: int) -> None:
        buf, off = self._locate(addr, 2)
        struct.pack_into("<H", buf, off, val & 0xFFFF)

    def write_u32(self, addr: int, val: int) -> None:
        buf, off = self._locate(addr, 4)
        struct.pack_into("<I", buf, off, val & 0xFFFFFFFF)

    def write_u64(self, addr: int, val: int) -> None:
        buf, off = self._locate(addr, 8)
        struct.pack_into("<Q", buf, off, val & 0xFFFFFFFFFFFFFFFF)

    def write_f32(self, addr: int, val: float) -> None:
        self.write_u32(addr, _f32_bits(val))

    def _exec(self, w: int, pc: int):
        """Execute one instruction, returning branch target if a branch/jump was triggered."""
        op = (w >> 26) & 0x3F
        rs = (w >> 21) & 0x1F
        rt = (w >> 16) & 0x1F
        rd = (w >> 11) & 0x1F
        sh = (w >> 6) & 0x1F
        fn = w & 0x3F
        imm = w & 0xFFFF
        simm = _s16(imm)
        self.regs[0] = 0

        if w == 0:
            return None
        if op == 0x00:  # R-type
            if fn == 0x00:      # sll
                self.regs[rd] = _u32(self.regs[rt] << sh)
            elif fn == 0x02:    # srl
                self.regs[rd] = _u32((self.regs[rt] & 0xFFFFFFFF) >> sh)
            elif fn == 0x08:    # jr
                return self.regs[rs] & 0xFFFFFFFF
            elif fn == 0x12:    # mflo
                self.regs[rd] = _u32(self.lo)
            elif fn == 0x18:    # mult
                self.lo = _u32(_s32(self.regs[rs]) * _s32(self.regs[rt]))
            elif fn == 0x21:    # addu
                self.regs[rd] = _u32(self.regs[rs] + self.regs[rt])
            elif fn == 0x23:    # subu
                self.regs[rd] = _u32(self.regs[rs] - self.regs[rt])
            elif fn == 0x24:    # and
                self.regs[rd] = (self.regs[rs] & self.regs[rt]) & 0xFFFFFFFFFFFFFFFF
            elif fn == 0x26:    # xor
                self.regs[rd] = (self.regs[rs] ^ self.regs[rt]) & 0xFFFFFFFF
            elif fn == 0x2D:    # daddu
                self.regs[rd] = (self.regs[rs] + self.regs[rt]) & 0xFFFFFFFFFFFFFFFF
            else:
                raise NotImplementedError(f"R-type fn=0x{fn:02X} @ 0x{pc:08X}")
        elif op == 0x02:  # j
            return ((pc + 4) & 0xF0000000) | ((w & 0x03FFFFFF) << 2)
        elif op == 0x03:  # jal
            self.regs[jp.RA] = _u32(pc + 8)
            return ((pc + 4) & 0xF0000000) | ((w & 0x03FFFFFF) << 2)
        elif op == 0x04:  # beq
            if (self.regs[rs] & 0xFFFFFFFF) == (self.regs[rt] & 0xFFFFFFFF):
                return _u32(pc + 4 + simm * 4)
        elif op == 0x05:  # bne
            if (self.regs[rs] & 0xFFFFFFFF) != (self.regs[rt] & 0xFFFFFFFF):
                return _u32(pc + 4 + simm * 4)
        elif op == 0x06:  # blez
            if _s32(self.regs[rs]) <= 0:
                return _u32(pc + 4 + simm * 4)
        elif op == 0x07:  # bgtz
            if _s32(self.regs[rs]) > 0:
                return _u32(pc + 4 + simm * 4)
        elif op == 0x09:  # addiu
            self.regs[rt] = _u32(self.regs[rs] + simm)
        elif op == 0x0A:  # slti
            self.regs[rt] = 1 if _s32(self.regs[rs]) < simm else 0
        elif op == 0x0B:  # sltiu
            self.regs[rt] = 1 if (self.regs[rs] & 0xFFFFFFFF) < (simm & 0xFFFFFFFF) else 0
        elif op == 0x0C:  # andi
            self.regs[rt] = self.regs[rs] & imm
        elif op == 0x0D:  # ori
            self.regs[rt] = (self.regs[rs] | imm) & 0xFFFFFFFFFFFFFFFF
        elif op == 0x0F:  # lui
            self.regs[rt] = _u32(imm << 16)
        elif op == 0x21:  # lh
            self.regs[rt] = self.read_s16(_u32(self.regs[rs] + simm))
        elif op == 0x23:  # lw
            self.regs[rt] = _s32(self.read_u32(_u32(self.regs[rs] + simm))) & 0xFFFFFFFF
        elif op == 0x24:  # lbu
            self.regs[rt] = self.read_u8(_u32(self.regs[rs] + simm))
        elif op == 0x25:  # lhu
            self.regs[rt] = self.read_u16(_u32(self.regs[rs] + simm))
        elif op == 0x28:  # sb
            self.write_u8(_u32(self.regs[rs] + simm), self.regs[rt])
        elif op == 0x29:  # sh
            self.write_u16(_u32(self.regs[rs] + simm), self.regs[rt])
        elif op == 0x2B:  # sw
            self.write_u32(_u32(self.regs[rs] + simm), self.regs[rt])
        elif op == 0x31:  # lwc1
            self.fpr[rt] = self.read_u32(_u32(self.regs[rs] + simm))
        elif op == 0x37:  # ld
            self.regs[rt] = self.read_u64(_u32(self.regs[rs] + simm))
        elif op == 0x39:  # swc1
            self.write_u32(_u32(self.regs[rs] + simm), self.fpr[rt])
        elif op == 0x3F:  # sd
            self.write_u64(_u32(self.regs[rs] + simm), self.regs[rt])
        elif op == 0x11:  # COP1
            fmt = rs
            fs, fd = rd, sh
            if fmt == 0:    # mfc1
                self.regs[rt] = self.fpr[fs] & 0xFFFFFFFF
            elif fmt == 4:  # mtc1
                self.fpr[fs] = self.regs[rt] & 0xFFFFFFFF
            elif fmt == 8:  # bc1f / bc1t
                want = bool(rt & 1)
                if self.fp_cond == want:
                    return _u32(pc + 4 + simm * 4)
            elif fmt == 16:  # S
                a = _bits_f32(self.fpr[fs])
                b = _bits_f32(self.fpr[rt])
                if fn == 0:     # add.s
                    self.fpr[fd] = _f32_bits(_f32(a + b))
                elif fn == 1:   # sub.s
                    self.fpr[fd] = _f32_bits(_f32(a - b))
                elif fn == 2:   # mul.s
                    self.fpr[fd] = _f32_bits(_f32(a * b))
                elif fn == 3:   # div.s
                    self.fpr[fd] = _f32_bits(_f32(a / b))
                elif fn == 5:   # abs.s
                    self.fpr[fd] = self.fpr[fs] & 0x7FFFFFFF
                elif fn == 6:   # mov.s
                    self.fpr[fd] = self.fpr[fs]
                elif fn == 36:  # cvt.w.s (truncation toward zero matches PS2 EE)
                    self.fpr[fd] = _u32(int(math.trunc(a)))
                elif fn == 52:  # c.lt.s
                    self.fp_cond = (a < b)
                elif fn == 54:  # c.le.s
                    self.fp_cond = (a <= b)
                else:
                    raise NotImplementedError(f"COP1.S fn={fn} @ 0x{pc:08X}")
            elif fmt == 20 and fn == 32:  # cvt.s.w
                self.fpr[fd] = _f32_bits(float(_s32(self.fpr[fs])))
            else:
                raise NotImplementedError(f"COP1 fmt={fmt} fn={fn} @ 0x{pc:08X}")
        else:
            raise NotImplementedError(f"op=0x{op:02X} w=0x{w:08X} @ 0x{pc:08X}")
        self.regs[0] = 0
        return None

    def call(self, entry_va: int, max_steps: int = 20000) -> int:
        sentinel = 0xDEAD0000
        self.regs[jp.RA] = sentinel
        pc = entry_va
        steps = 0
        while pc != sentinel:
            common.check(steps < max_steps, f"Emulator exceeded {max_steps} steps at 0x{pc:08X}")
            if pc in self.stubs:
                self.stubs[pc](self)
                pc = self.regs[jp.RA] & 0xFFFFFFFF
                steps += 1
                continue
            w = self.read_u32(pc)
            target = self._exec(w, pc)
            if target is not None:
                # MIPS 1-instruction delay slot
                delay_w = self.read_u32(_u32(pc + 4))
                self._exec(delay_w, _u32(pc + 4))
                pc = target
                steps += 2
            else:
                pc = _u32(pc + 4)
                steps += 1
        return steps


def _setup_env():
    blob, patches = jp.build_jpfl_interp_blob()
    place_va = (patches[0][2] & 0x03FFFFFF) << 2
    build_va = (patches[1][2] & 0x03FFFFFF) << 2
    emu = MiniMipsEE()
    emu.map_region(jp.CODE_VADDR, jp.CODE_MAX_BYTES, blob)
    emu.map_region(jp.TBL_VADDR, 0x8000)        # 512 x 64 B table
    emu.map_region(0x0058D000, 0x1000)          # sys_fps @ 0x0058DAE4
    emu.map_region(0x007FF000, 0x1000)          # stack
    emu.map_region(0x00800000, 0x20000)         # sprites, MovieClips, mats, owner
    emu.regs[jp.SP] = 0x007FFF00
    emu.write_u32(jp.SYS_FPS_ADDR, 60)

    calls = {"apply": [], "cx": [], "mat": []}

    def stub_apply(e: MiniMipsEE):
        sp, new_mat, new_cx, char_id = e.regs[jp.A0], e.regs[jp.A1], e.regs[jp.A2], e.regs[jp.A3]
        calls["apply"].append((sp, new_mat, new_cx, char_id))
        if sp and new_mat:
            for i in range(6):
                e.write_u32(sp + 0x3C + i * 4, e.read_u32(new_mat + i * 4))
        if sp and new_cx:
            for i in range(8):
                e.write_u16(sp + 0x58 + i * 2, e.read_u16(new_cx + i * 2))

    def stub_cx(e: MiniMipsEE):
        dst, src = e.regs[jp.A0], e.regs[jp.A1]
        vals = [e.read_s16(src + i * 2) for i in range(8)]
        calls["cx"].append((dst, src, vals))

    def stub_mat(e: MiniMipsEE):
        sp, src = e.regs[jp.A0], e.regs[jp.A1]
        vals = [e.read_f32(src + i * 4) for i in range(6)]
        calls["mat"].append((sp, src, vals))

    emu.stubs[jp.ORIG_APPLY_SPRITE] = stub_apply
    emu.stubs[jp.ORIG_COPY_CX] = stub_cx
    emu.stubs[jp.ORIG_BUILD_MAT] = stub_mat
    return emu, place_va, build_va, calls


def _write_sprite(emu: MiniMipsEE, sp: int, mat6, cx8, next_sp: int = 0) -> None:
    emu.write_u32(sp + 0x30, next_sp)
    for i, v in enumerate(mat6):
        emu.write_f32(sp + 0x3C + i * 4, v)
    for i, v in enumerate(cx8):
        emu.write_u16(sp + 0x58 + i * 2, v)


def _setup_mc(emu: MiniMipsEE, mc: int, owner: int, jpfl_hdr: int, jpfl_fps: float, pending: int = 0) -> None:
    emu.write_u32(mc + 0x00, owner)
    emu.write_u32(mc + 0x418, pending)
    if owner:
        emu.write_u32(owner + 0x11150, jpfl_hdr)
        emu.write_f32(jpfl_hdr + 0x04, jpfl_fps)


def _save_callee(emu: MiniMipsEE):
    return (emu.regs[jp.SP], [emu.regs[r] for r in (jp.S0, jp.S1, jp.S2, jp.S3, jp.S4, jp.S5, jp.S6)])


def _check_callee(emu: MiniMipsEE, saved, label: str):
    sp0, s_vals = saved
    common.check(emu.regs[jp.SP] == sp0, f"{label}: SP clobbered 0x{sp0:X} -> 0x{emu.regs[jp.SP]:X}")
    for r, old in zip((jp.S0, jp.S1, jp.S2, jp.S3, jp.S4, jp.S5, jp.S6), s_vals):
        common.check(emu.regs[r] == old, f"{label}: reg {r} clobbered 0x{old:X} -> 0x{emu.regs[r]:X}")


def _slot_idx(ptr: int) -> int:
    return ((ptr >> 4) ^ (ptr >> 13)) & 0x1FF


def _find_slot_state(emu: MiniMipsEE, sp: int):
    base = _slot_idx(sp)
    for k in range(8):
        addr = jp.TBL_VADDR + ((base + k) & 0x1FF) * 64
        if emu.read_u32(addr) == sp:
            return addr, k, emu.read_u32(addr + 4), emu.read_f32(addr + 8), emu.read_f32(addr + 12)
    return None


def _call_place(emu: MiniMipsEE, place_va: int, mc: int, sp: int, new_mat: int, new_cx: int, char_id: int):
    saved_sp = emu.regs[jp.SP]
    emu.regs[jp.S0] = 0x11110000
    emu.regs[jp.S1] = 0x22220000
    emu.regs[jp.S2] = 0x33330000
    emu.regs[jp.S3] = 0x44440000
    emu.regs[jp.S4] = 0x55550000
    emu.regs[jp.S5] = mc
    emu.regs[jp.S6] = 0x66660000
    saved = _save_callee(emu)
    emu.regs[jp.A0], emu.regs[jp.A1], emu.regs[jp.A2], emu.regs[jp.A3] = sp, new_mat, new_cx, char_id
    emu.call(place_va)
    _check_callee(emu, saved, "hook_place_apply")
    common.check(emu.regs[jp.SP] == saved_sp, "hook_place_apply SP mismatch")


def _call_build(emu: MiniMipsEE, build_va: int, sp: int):
    emu.regs[jp.S0] = 0xAAAA0000
    emu.regs[jp.S1] = 0xBBBB0000
    saved = _save_callee(emu)
    emu.regs[jp.A0] = sp
    emu.call(build_va)
    _check_callee(emu, saved, "hook_build_interp")


def _test_interp_math_and_fallback():
    emu, place_va, build_va, calls = _setup_env()
    mc, owner, hdr = 0x00800100, 0x00801000, 0x00802000
    sp, new_mat, new_cx = 0x00803000, 0x00803200, 0x00803300
    _setup_mc(emu, mc, owner, hdr, 12.0, pending=0)
    _write_sprite(emu, sp, [0.0, 10.0, 1.0, 0.0, 0.0, 1.0], [0, 100, 200, 0, 0, 0, 0, 0])
    target_mat = [100.0, 60.0, 1.5, 0.0, 0.0, 1.0]
    target_cx = [100, 200, 100, 0, 0, 0, 0, 0]
    for i, v in enumerate(target_mat):
        emu.write_f32(new_mat + i * 4, v)
    for i, v in enumerate(target_cx):
        emu.write_u16(new_cx + i * 2, v)

    _call_place(emu, place_va, mc, sp, new_mat, new_cx, 0)
    st = _find_slot_state(emu, sp)
    common.check(st is not None and st[2] == 1 and abs(st[4] - 0.2) < 1e-6, f"Bad initial slot state: {st}")

    # 5 sub-frames at step=0.2f -> t = 0.2, 0.4, 0.6, 0.8, 1.0
    t_exp = 0.0
    for step_i in range(1, 6):
        calls["mat"].clear()
        calls["cx"].clear()
        _call_build(emu, build_va, sp)
        t_exp = _f32(t_exp + _f32(0.2))
        if t_exp >= 1.0:
            t_exp = 1.0
        _, _, got_mat = calls["mat"][-1]
        _, _, got_cx = calls["cx"][-1]
        common.check(abs(got_mat[0] - 100.0 * t_exp) < 1e-3, f"sub {step_i} mat[0]: {got_mat[0]} vs {100.0 * t_exp}")
        common.check(abs(got_mat[1] - (10.0 + 50.0 * t_exp)) < 1e-3, f"sub {step_i} mat[1]: {got_mat[1]}")
        common.check(abs(got_mat[2] - (1.0 + 0.5 * t_exp)) < 1e-4, f"sub {step_i} mat[2]: {got_mat[2]}")
        common.check(abs(got_cx[0] - int(math.trunc(100.0 * t_exp))) <= 1, f"sub {step_i} cx[0]: {got_cx[0]}")
        common.check(abs(got_cx[1] - int(math.trunc(100.0 + 100.0 * t_exp))) <= 1, f"sub {step_i} cx[1]: {got_cx[1]}")
        common.check(abs(got_cx[2] - int(math.trunc(200.0 - 100.0 * t_exp))) <= 1, f"sub {step_i} cx[2]: {got_cx[2]}")

    st_end = _find_slot_state(emu, sp)
    common.check(st_end[2] == 0 and abs(st_end[3] - 1.0) < 1e-6, f"Slot did not finish cleanly at t=1.0: {st_end}")

    # Sub-frame 6 takes fast path passing sprite+60 / sprite+88 directly
    calls["mat"].clear()
    calls["cx"].clear()
    _call_build(emu, build_va, sp)
    common.check(calls["mat"][-1][1] == sp + 60 and calls["cx"][-1][1] == sp + 88, "Fast path not taken after t=1.0")

    # Fallback step=0.2f when owner == 0 or sys_fps <= 0
    _setup_mc(emu, mc, 0, hdr, 30.0, pending=0)
    _call_place(emu, place_va, mc, sp, new_mat, 0, 0)
    common.check(abs(_find_slot_state(emu, sp)[4] - 0.2) < 1e-6, "owner==0 fallback step != 0.2f")

    _setup_mc(emu, mc, owner, hdr, 30.0, pending=0)
    emu.write_u32(jp.SYS_FPS_ADDR, 0)
    _call_place(emu, place_va, mc, sp, new_mat, 0, 0)
    common.check(abs(_find_slot_state(emu, sp)[4] - 0.2) < 1e-6, "sys_fps==0 fallback step != 0.2f")
    print("[TEST-EMU] Interpolation math, dynamic step, fast path & fallback ABI: PASS")


def _test_guards_and_linked_list():
    emu, place_va, build_va, calls = _setup_env()
    mc, owner, hdr = 0x00800100, 0x00801000, 0x00802000
    sp1, sp2 = 0x00804000, 0x00804100
    new_mat = 0x00804200
    _setup_mc(emu, mc, owner, hdr, 12.0, pending=0)
    _write_sprite(emu, sp1, [0.0, 0.0, 1.0, 0.0, 0.0, 1.0], [0] * 8, next_sp=sp2)
    _write_sprite(emu, sp2, [5.0, 5.0, 1.0, 0.0, 0.0, 1.0], [10] * 8, next_sp=0)
    for i, v in enumerate([10.0, 20.0, 1.0, 0.0, 0.0, 1.0]):
        emu.write_f32(new_mat + i * 4, v)

    # Linked-list walk snapshots both sprites
    _call_place(emu, place_va, mc, sp1, new_mat, 0, 0)
    common.check(_find_slot_state(emu, sp1)[2] == 1 and _find_slot_state(emu, sp2)[2] == 1, "Linked-list sprites not both active")

    # Anti-teleport guard: dx = 300 > 260 disables active
    for i, v in enumerate([310.0, 20.0, 1.0, 0.0, 0.0, 1.0]):
        emu.write_f32(new_mat + i * 4, v)
    _call_place(emu, place_va, mc, sp1, new_mat, 0, 0)
    common.check(_find_slot_state(emu, sp1)[2] == 0, "Anti-teleport dx guard failed")

    # Anti-teleport guard: d_scale = 1.5 > 1.0 disables active
    _write_sprite(emu, sp1, [0.0, 0.0, 1.0, 0.0, 0.0, 1.0], [0] * 8, next_sp=0)
    for i, v in enumerate([0.0, 0.0, 2.5, 0.0, 0.0, 1.0]):
        emu.write_f32(new_mat + i * 4, v)
    _call_place(emu, place_va, mc, sp1, new_mat, 0, 0)
    common.check(_find_slot_state(emu, sp1)[2] == 0, "Anti-teleport scale guard failed")

    # char_id != 0 clears previously active slot
    _write_sprite(emu, sp1, [0.0, 0.0, 1.0, 0.0, 0.0, 1.0], [0] * 8, next_sp=0)
    for i, v in enumerate([5.0, 5.0, 1.0, 0.0, 0.0, 1.0]):
        emu.write_f32(new_mat + i * 4, v)
    _call_place(emu, place_va, mc, sp1, new_mat, 0, 0)
    common.check(_find_slot_state(emu, sp1)[2] == 1, "Failed to re-activate sp1")
    _call_place(emu, place_va, mc, sp1, new_mat, 0, 1)
    common.check(_find_slot_state(emu, sp1)[2] == 0, "char_id != 0 failed to clear active")

    # mc_pending >= 2 clears previously active slot
    _call_place(emu, place_va, mc, sp1, new_mat, 0, 0)
    common.check(_find_slot_state(emu, sp1)[2] == 1, "Failed to re-activate sp1 for pending test")
    _setup_mc(emu, mc, owner, hdr, 12.0, pending=2)
    _call_place(emu, place_va, mc, sp1, new_mat, 0, 0)
    common.check(_find_slot_state(emu, sp1)[2] == 0, "mc_pending >= 2 failed to clear active")
    print("[TEST-EMU] Anti-teleport, reset guards & linked-list walk: PASS")


def _test_collision_reuse_and_eviction():
    emu, place_va, _, _ = _setup_env()
    mc, owner, hdr = 0x00800100, 0x00801000, 0x00802000
    _setup_mc(emu, mc, owner, hdr, 12.0, pending=0)
    # Construct 9 distinct addresses that all hash to the exact same 9-bit bucket!
    # Hash = ((p >> 4) ^ (p >> 13)) & 0x1FF -> changing both bit 4+k and bit 13+k cancels out in XOR.
    base = 0x00800000
    colliders = [base + i * (0x2000 + 0x10) for i in range(9)]
    buckets = {_slot_idx(p) for p in colliders}
    common.check(len(buckets) == 1, f"Colliders did not share one bucket: {buckets}")

    new_mat = 0x0081F000
    for i, v in enumerate([1.0, 1.0, 1.0, 0.0, 0.0, 1.0]):
        emu.write_f32(new_mat + i * 4, v)
    for sp in colliders[:8]:
        _write_sprite(emu, sp, [0.0, 0.0, 1.0, 0.0, 0.0, 1.0], [0] * 8)
        _call_place(emu, place_va, mc, sp, new_mat, 0, 0)

    probe_positions = [_find_slot_state(emu, sp)[1] for sp in colliders[:8]]
    common.check(sorted(probe_positions) == list(range(8)), f"Expected probe slots 0..7 occupied: {probe_positions}")

    # Deactivate probe slot 3 (colliders[3]) -> colliders[8] must reuse slot 3!
    _call_place(emu, place_va, mc, colliders[3], new_mat, 0, 1)
    common.check(_find_slot_state(emu, colliders[3])[2] == 0, "Failed to deactivate colliders[3]")
    _write_sprite(emu, colliders[8], [0.0, 0.0, 1.0, 0.0, 0.0, 1.0], [0] * 8)
    _call_place(emu, place_va, mc, colliders[8], new_mat, 0, 0)
    st8 = _find_slot_state(emu, colliders[8])
    common.check(st8 is not None and st8[1] == 3 and st8[2] == 1, f"Expected reuse of slot 3, got {st8}")

    # With all 8 slots active, inserting colliders[3] again must evict probe slot 0 (colliders[0]) cleanly
    _call_place(emu, place_va, mc, colliders[3], new_mat, 0, 0)
    common.check(_find_slot_state(emu, colliders[0]) is None, "Expected probe slot 0 (colliders[0]) to be evicted")
    st3 = _find_slot_state(emu, colliders[3])
    common.check(st3 is not None and st3[1] == 0 and st3[2] == 1, f"Expected colliders[3] in evicted slot 0, got {st3}")
    for sp in colliders[1:3] + colliders[4:]:
        common.check(_find_slot_state(emu, sp)[2] == 1, f"Survivor sprite 0x{sp:X} was corrupted by eviction")
    print("[TEST-EMU] Hash-collision probing, inactive reuse & slot-0 eviction: PASS")


def _test_no_vwf_helper():
    blob, patches = common.get_elf_no_vwf_helper()
    common.check(len(patches) == 5, f"Expected 5 no-VWF callsites, got {len(patches)}")
    for va, orig_w, new_w, label in patches:
        tgt = (new_w & 0x03FFFFFF) << 2
        common.check(
            (new_w >> 26) == 3 and tgt == common.ELF_NO_VWF_HELPER_VADDR,
            f"Bad no-VWF jal @ 0x{va:08X} ({label}): 0x{new_w:08X} -> 0x{tgt:08X}",
        )
        common.check(orig_w == 0x0C0C23B8, f"Unexpected orig word @ 0x{va:08X}: 0x{orig_w:08X}")

    create_text_va = 0x00308EE0
    mock_obj = 0x00805000
    emu = MiniMipsEE()
    emu.map_region(common.ELF_NO_VWF_HELPER_VADDR, 0x1000, blob)
    emu.map_region(0x007FF000, 0x1000)
    emu.map_region(0x00800000, 0x10000)
    emu.regs[jp.SP] = 0x007FFF00
    captured = []
    return_val = [mock_obj]

    def stub_create_text(e: MiniMipsEE):
        captured.append((e.regs[jp.A0], e.regs[jp.A1], e.regs[jp.A2], e.regs[jp.A3], e.regs[jp.T0]))
        if return_val[0]:
            e.write_u32(return_val[0] + 384, 0x88000000)
        e.regs[jp.V0] = return_val[0]

    emu.stubs[create_text_va] = stub_create_text

    # Non-NULL path: clears VWF bit 31 while preserving DropShadow bit 27 and forwarding args
    args = (0x11111111, 0x22222222, 0x33333333, 0x44444444, 0xFFFFFFFF)
    emu.regs[jp.A0], emu.regs[jp.A1], emu.regs[jp.A2], emu.regs[jp.A3], emu.regs[jp.T0] = args
    sp0 = emu.regs[jp.SP]
    emu.call(common.ELF_NO_VWF_HELPER_VADDR)
    common.check(captured[-1] == args, f"Args not forwarded unchanged: {captured[-1]} != {args}")
    common.check(emu.regs[jp.V0] == mock_obj, f"Unexpected v0: 0x{emu.regs[jp.V0]:X}")
    common.check(emu.read_u32(mock_obj + 384) == 0x08000000, f"Bad flags: 0x{emu.read_u32(mock_obj + 384):08X}")
    common.check(emu.regs[jp.SP] == sp0, f"SP clobbered: 0x{sp0:X} -> 0x{emu.regs[jp.SP]:X}")

    # NULL path: returns 0 cleanly without dereferencing NULL
    return_val[0] = 0
    emu.call(common.ELF_NO_VWF_HELPER_VADDR)
    common.check(emu.regs[jp.V0] == 0, f"Expected NULL return, got 0x{emu.regs[jp.V0]:X}")
    common.check(emu.regs[jp.SP] == sp0, f"SP clobbered on NULL path: 0x{sp0:X} -> 0x{emu.regs[jp.SP]:X}")
    print("[TEST-EMU] create_text_no_vwf wrapper & 5 callsites: PASS")


def _test_name14_patch():
    blob, patches = n14.build_name14_blob()
    n14._self_test_structure(blob, patches)
    unpack_va, pack_va = n14.get_entry_vaddrs()

    # Build a bijective 95-entry ASCII->glyph table matching SLPM_656.80 (space -> 0x0000)
    ascii_tbl = [0x0000] + [0x0001 + i for i in range(94)]
    ch_to_g = {chr(0x20 + i): ascii_tbl[i] for i in range(95)}
    tbl_bytes = struct.pack("<95H", *ascii_tbl)

    emu = MiniMipsEE()
    emu.map_region(n14.CODE_VADDR, n14.CODE_MAX_BYTES, blob)
    emu.map_region(common.ASCII_TABLE_VADDR, len(tbl_bytes), tbl_bytes)
    emu.map_region(0x007FF000, 0x1000)
    emu.map_region(0x00800000, 0x10000)
    emu.regs[jp.SP] = 0x007FFF00
    sp0 = emu.regs[jp.SP]

    assigned = []

    def stub_assign(e: MiniMipsEE):
        obj_p, src_p = e.regs[jp.A0], e.regs[jp.A1]
        out = []
        for i in range(32):
            g = e.read_u16(src_p + i * 2)
            if g == 0x7FFF:
                break
            out.append(g)
        assigned.append((obj_p, out))

    emu.stubs[n14.MYSTR_ASSIGN_U16] = stub_assign

    def write_u16_str(addr: int, glyphs):
        for i, g in enumerate(glyphs):
            emu.write_u16(addr + i * 2, g)
        emu.write_u16(addr + len(glyphs) * 2, 0x7FFF)

    def read_u16_raw(addr: int, count: int):
        return [emu.read_u16(addr + i * 2) for i in range(count)]

    src_addr, dst_addr = 0x00801000, 0x00802000

    def round_trip(glyphs, label: str):
        # Fill 20-byte dst with 0xAA guard pattern (offset 18..19 must stay untouched!)
        for k in range(20):
            emu.write_u8(dst_addr + k, 0xAA)
        write_u16_str(src_addr, glyphs)
        emu.regs[jp.A0] = dst_addr
        emu.regs[jp.A1] = src_addr
        emu.call(pack_va)
        common.check(emu.regs[jp.SP] == sp0, f"{label}: SP clobbered on pack")
        common.check(
            emu.read_u8(dst_addr + 18) == 0xAA and emu.read_u8(dst_addr + 19) == 0xAA,
            f"{label}: pack overwrote past 18-byte slot!",
        )
        emu.regs[jp.A0] = 0x12345678
        emu.regs[jp.A1] = dst_addr
        emu.call(unpack_va)
        common.check(emu.regs[jp.SP] == sp0, f"{label}: SP clobbered on unpack")
        common.check(assigned[-1][0] == 0x12345678, f"{label}: a0 not preserved to MyString assign")
        return assigned[-1][1]

    # 1. <= 8 chars -> native uint16_t format (no 0x7FFE sentinel)
    g7 = [ch_to_g[c] for c in "TeamEch"]
    out7 = round_trip(g7, "len7")
    common.check(emu.read_u16(dst_addr) == g7[0], "len7 should use native glyph encoding")
    common.check(out7 == g7, f"len7 mismatch: {out7} != {g7}")

    # 2. 11-char ASCII -> packed 0x7FFE + zero-padded bytes + 0x7FFF
    g11 = [ch_to_g[c] for c in "TeamEchizen"]
    out11 = round_trip(g11, "len11")
    common.check(emu.read_u16(dst_addr) == 0x7FFE and emu.read_u16(dst_addr + 16) == 0x7FFF, "len11 framing bad")
    common.check(bytes(emu.read_u8(dst_addr + 2 + i) for i in range(14)) == b"TeamEchizen\x00\x00\x00", "len11 bytes bad")
    common.check(out11 == g11, f"len11 mismatch: {out11} != {g11}")

    # 3. 14-char ASCII with space (0x20 <-> 0x0000) -> full packed slot
    g14 = [ch_to_g[c] for c in "Team Echizen!!"]
    out14 = round_trip(g14, "len14")
    common.check(emu.read_u16(dst_addr) == 0x7FFE and emu.read_u16(dst_addr + 16) == 0x7FFF, "len14 framing bad")
    common.check(bytes(emu.read_u8(dst_addr + 2 + i) for i in range(14)) == b"Team Echizen!!", "len14 bytes bad")
    common.check(out14 == g14, f"len14 mismatch: {out14} != {g14}")

    # 4. 10-char mixed JP+ASCII -> safely falls back to 8 native glyphs + 0x7FFF
    g_mix = [ch_to_g[c] for c in "Team"] + [0x0300] + [ch_to_g[c] for c in "ABCDE"]
    out_mix = round_trip(g_mix, "mixed10")
    common.check(read_u16_raw(dst_addr, 9) == g_mix[:8] + [0x7FFF], "mixed10 did not fall back to 8 native glyphs")
    common.check(out_mix == g_mix[:8], f"mixed10 mismatch: {out_mix} != {g_mix[:8]}")

    # 5. Cursor X = slot * 22 patch snippet executed directly
    cursor_va = 0x00820000
    cursor_words = [w for va, _, w, _ in patches if 0x0031B294 <= va <= 0x0031B2A0] + [0x03E00008, 0x00000000]
    common.check(len(cursor_words) == 6, f"Unexpected cursor snippet length: {len(cursor_words)}")
    emu.map_region(cursor_va, 64, struct.pack(f"<{len(cursor_words)}I", *cursor_words))
    for slot in range(14):
        emu.regs[jp.A0] = slot
        emu.call(cursor_va)
        common.check(emu.regs[jp.V1] == slot * 22, f"Cursor X bad for slot {slot}: {emu.regs[jp.V1]}")

    print("[TEST-EMU] name14 pack/unpack (7, 11, 14, mixed JP fallback) & cursor*22: PASS")


def main():
    _test_interp_math_and_fallback()
    _test_guards_and_linked_list()
    _test_collision_reuse_and_eviction()
    _test_no_vwf_helper()
    _test_name14_patch()
    print("[TEST-EMU] ALL MIPS INTERPOLATOR EMULATOR TESTS PASSED!")


if __name__ == "__main__":
    main()
