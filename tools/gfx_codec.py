import os
import struct
import sys
from collections import Counter
from typing import Dict, List, Optional, Tuple

import numpy as np
from PIL import Image

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import common


def decode_encd(buf: bytes) -> bytes:
    """Decode ENCD RLE stream (verified against SLPM_656.80 @ 0x0030DFA0)."""
    if buf[:4] != b"ENCD":
        raise ValueError(f"Expected ENCD magic, got {buf[:4]!r}")
    decomp_sz, comp_sz = struct.unpack_from("<II", buf, 4)
    b_mode3 = buf[12]
    b_mode1 = buf[13]
    src = buf[16:16 + comp_sz]
    out = bytearray()
    i = 0
    n = len(src)
    while i < n:
        c = src[i]
        mode = c >> 6
        cnt = c & 0x3F
        i += 1
        if mode == 0:
            out.extend(bytes([src[i]]) * cnt)
            i += 1
        elif mode == 1:
            out.extend(bytes([b_mode1]) * cnt)
        elif mode == 2:
            out.extend(src[i:i + cnt])
            i += cnt
        else:
            out.extend(bytes([b_mode3]) * cnt)
    if len(out) != decomp_sz:
        raise ValueError(f"ENCD decomp length mismatch: {len(out)} != {decomp_sz}")
    return bytes(out)


def encode_encd(raw: bytes) -> bytes:
    """Encode raw bytes into ENCD RLE format matching SLPM_656.80 @ 0x0030DFA0."""
    n = len(raw)
    if n == 0:
        return struct.pack("<4sIIBBBB", b"ENCD", 0, 0, 0, 0, 0, 0)

    # Pick top 2 most frequent bytes as b_mode3 and b_mode1
    arr = np.frombuffer(raw, dtype=np.uint8)
    counts = np.bincount(arr, minlength=256)
    top2 = np.argsort(counts)[-2:][::-1]
    b_mode3 = int(top2[0])
    b_mode1 = int(top2[1])

    out = bytearray()
    i = 0
    lit = bytearray()

    def flush_lit():
        nonlocal lit
        pos = 0
        ln = len(lit)
        while pos < ln:
            chunk = min(63, ln - pos)
            out.append((2 << 6) | chunk)
            out.extend(lit[pos:pos + chunk])
            pos += chunk
        lit = bytearray()

    while i < n:
        b = raw[i]
        # Measure run length of b
        run = 1
        limit = min(n, i + 63)
        while i + run < limit and raw[i + run] == b:
            run += 1

        if b == b_mode3 and run >= 2:
            flush_lit()
            out.append((3 << 6) | run)
            i += run
        elif b == b_mode1 and run >= 2:
            flush_lit()
            out.append((1 << 6) | run)
            i += run
        elif run >= 3:
            flush_lit()
            out.append(run)  # mode 0
            out.append(b)
            i += run
        else:
            lit.append(b)
            i += 1
            if len(lit) == 63:
                flush_lit()

    flush_lit()
    hdr = struct.pack("<4sIIBBBB", b"ENCD", n, len(out), b_mode3, b_mode1, 0, 0)
    enc = hdr + bytes(out)
    # Pad to 16-byte alignment when placed in container (caller aligns container)
    return enc


def encd_total_size(buf: bytes) -> int:
    """Return raw byte length of an ENCD block (header + comp_sz)."""
    _, comp_sz = struct.unpack_from("<II", buf, 4)
    return 16 + comp_sz


def csm1_swizzle(pal_256: np.ndarray) -> np.ndarray:
    """PS2 CSM1 256-entry CLUT swizzle (involution: swaps [8..15] <-> [16..23] per 32)."""
    out = pal_256.copy()
    for b in range(0, 256, 32):
        out[b + 8:b + 16] = pal_256[b + 16:b + 24]
        out[b + 16:b + 24] = pal_256[b + 8:b + 16]
    return out


def alpha_ps2_to_pc(a: np.ndarray) -> np.ndarray:
    return np.minimum(255, a.astype(np.uint16) * 2).astype(np.uint8)


def alpha_pc_to_ps2(a: np.ndarray) -> np.ndarray:
    return np.minimum(128, (a.astype(np.uint16) + 1) // 2).astype(np.uint8)


def _median_cut_rgba(pixels: np.ndarray, max_colors: int) -> np.ndarray:
    """Fast 4D (R,G,B,A) median-cut quantization preserving semi-transparent alpha glows."""
    # pixels: (N, 4) uint8
    # Deduplicate weighted by frequency for speed & accuracy
    packed = (
        pixels[:, 0].astype(np.uint32)
        | (pixels[:, 1].astype(np.uint32) << 8)
        | (pixels[:, 2].astype(np.uint32) << 16)
        | (pixels[:, 3].astype(np.uint32) << 24)
    )
    uniq_p, counts = np.unique(packed, return_counts=True)
    if len(uniq_p) <= max_colors:
        pal = np.zeros((max_colors, 4), dtype=np.uint8)
        pal[:len(uniq_p), 0] = uniq_p & 0xFF
        pal[:len(uniq_p), 1] = (uniq_p >> 8) & 0xFF
        pal[:len(uniq_p), 2] = (uniq_p >> 16) & 0xFF
        pal[:len(uniq_p), 3] = (uniq_p >> 24) & 0xFF
        return pal

    uniq = np.stack([
        uniq_p & 0xFF,
        (uniq_p >> 8) & 0xFF,
        (uniq_p >> 16) & 0xFF,
        (uniq_p >> 24) & 0xFF,
    ], axis=1).astype(np.float32)
    weights = counts.astype(np.float32)

    # Weight alpha slightly higher so alpha-glow gradients get dedicated palette slots
    def box_score(idxs):
        if len(idxs) <= 1:
            return (-1.0, 0)
        pts = uniq[idxs]
        spans = pts.max(axis=0) - pts.min(axis=0)
        spans_w = spans.copy()
        spans_w[3] *= 1.5
        ch = int(np.argmax(spans_w))
        return (float(spans_w[ch]) * float(np.sqrt(weights[idxs].sum())), ch)

    boxes = [np.arange(len(uniq), dtype=np.int32)]
    scores = [box_score(boxes[0])]

    while len(boxes) < max_colors:
        best_i = -1
        best_s = -1.0
        best_ch = 0
        for bi, (sc, ch) in enumerate(scores):
            if sc > best_s:
                best_s = sc
                best_i = bi
                best_ch = ch
        if best_i < 0 or best_s <= 0:
            break
        idxs = boxes[best_i]
        order = np.argsort(uniq[idxs, best_ch])
        idxs = idxs[order]
        w = weights[idxs]
        cum = np.cumsum(w)
        split = int(np.searchsorted(cum, cum[-1] * 0.5))
        split = max(1, min(len(idxs) - 1, split))
        b1, b2 = idxs[:split], idxs[split:]
        boxes[best_i] = b1
        scores[best_i] = box_score(b1)
        boxes.append(b2)
        scores.append(box_score(b2))

    pal = np.zeros((max_colors, 4), dtype=np.uint8)
    for bi, idxs in enumerate(boxes):
        w = weights[idxs][:, None]
        mean = (uniq[idxs] * w).sum(axis=0) / max(1.0, w.sum())
        pal[bi] = np.clip(np.round(mean), 0, 255).astype(np.uint8)
    return pal


def quantize_rgba(img: Image.Image, max_colors: int = 256) -> Tuple[np.ndarray, np.ndarray]:
    """Quantize PIL RGBA image to (indices[H,W] uint8, palette[max_colors,4] uint8 RGBA)."""
    rgba = np.asarray(img.convert("RGBA"), dtype=np.uint8)
    h, w, _ = rgba.shape
    flat = rgba.reshape(-1, 4)

    # Zero RGB on fully transparent pixels so transparent pixels collapse into 1 palette slot
    flat_clean = flat.copy()
    trans_mask = flat_clean[:, 3] == 0
    if np.any(trans_mask):
        flat_clean[trans_mask] = 0

    packed = (
        flat_clean[:, 0].astype(np.uint32)
        | (flat_clean[:, 1].astype(np.uint32) << 8)
        | (flat_clean[:, 2].astype(np.uint32) << 16)
        | (flat_clean[:, 3].astype(np.uint32) << 24)
    )
    uniq_p, inv = np.unique(packed, return_inverse=True)
    if len(uniq_p) <= max_colors:
        pal = np.zeros((max_colors, 4), dtype=np.uint8)
        pal[:len(uniq_p), 0] = uniq_p & 0xFF
        pal[:len(uniq_p), 1] = (uniq_p >> 8) & 0xFF
        pal[:len(uniq_p), 2] = (uniq_p >> 16) & 0xFF
        pal[:len(uniq_p), 3] = (uniq_p >> 24) & 0xFF
        return inv.astype(np.uint8).reshape((h, w)), pal

    # Use our exact 4D RGBA median-cut so anti-aliased glows never lose alpha!
    pal = _median_cut_rgba(flat_clean, max_colors)
    # Assign every unique color to nearest palette entry (weighted alpha distance)
    uniq_rgba = np.stack([
        uniq_p & 0xFF,
        (uniq_p >> 8) & 0xFF,
        (uniq_p >> 16) & 0xFF,
        (uniq_p >> 24) & 0xFF,
    ], axis=1).astype(np.float32)
    pal_f = pal.astype(np.float32)
    # Compute distances in chunks to keep memory tiny
    u_to_idx = np.empty(len(uniq_rgba), dtype=np.uint8)
    alpha_scale = 2.0
    step = 1024
    # Pre-scale alpha coordinate
    pal_s = pal_f.copy()
    pal_s[:, 3] *= alpha_scale
    for s in range(0, len(uniq_rgba), step):
        u_s = uniq_rgba[s:s + step].copy()
        u_s[:, 3] *= alpha_scale
        diff = u_s[:, None, :] - pal_s[None, :, :]
        dist2 = (diff * diff).sum(axis=2)
        u_to_idx[s:s + step] = np.argmin(dist2, axis=1).astype(np.uint8)

    indices = u_to_idx[inv].reshape((h, w))
    return indices, pal


def decode_block_raw(data: bytes, off: int) -> Tuple[bytes, bool, int]:
    """Return (uncompressed_block, was_encd, raw_byte_span)."""
    if data[off:off + 4] == b"ENCD":
        sz = encd_total_size(data[off:])
        return decode_encd(data[off:off + sz]), True, sz
    pw, ph, _, _, psm = struct.unpack_from("<HHHBb", data, off)
    if psm == 19:
        pix_sz = pw * ph
    elif psm == 20:
        pix_sz = (pw * ph) // 2
    elif psm == 0:
        pix_sz = pw * ph * 4
    else:
        raise ValueError(f"Unsupported PS2 PSM={psm} at offset 0x{off:X}")
    total = 0x30 + pix_sz
    return data[off:off + total], False, total


def decode_ps2_tex(pblk_raw: bytes, cblk_raw: bytes, w: Optional[int] = None, h: Optional[int] = None) -> Tuple[Image.Image, dict]:
    pw, ph, _, _, psm = struct.unpack_from("<HHHBb", pblk_raw, 0)
    cw, ch, _, _, cpsm = struct.unpack_from("<HHHBb", cblk_raw, 0)
    if psm == 19 and cpsm == 0:
        pix = np.frombuffer(pblk_raw[0x30:0x30 + pw * ph], dtype=np.uint8).reshape((ph, pw))
        raw_c = np.frombuffer(cblk_raw[0x30:0x30 + 1024], dtype=np.uint8).reshape((256, 4)).copy()
        raw_c[:, 3] = alpha_ps2_to_pc(raw_c[:, 3])
        pal = csm1_swizzle(raw_c)
        rgba = pal[pix]
    elif psm == 20 and cpsm == 0:
        raw = np.frombuffer(pblk_raw[0x30:0x30 + (pw * ph) // 2], dtype=np.uint8)
        pix = np.empty(pw * ph, dtype=np.uint8)
        pix[0::2] = raw & 0x0F
        pix[1::2] = raw >> 4
        pix = pix.reshape((ph, pw))
        raw_c = np.frombuffer(cblk_raw[0x30:0x30 + 64], dtype=np.uint8).reshape((16, 4)).copy()
        raw_c[:, 3] = alpha_ps2_to_pc(raw_c[:, 3])
        rgba = raw_c[pix]
    else:
        raise ValueError(f"Unsupported PSM/CPSM: {psm}/{cpsm}")

    if w is not None and h is not None:
        rgba = rgba[:h, :w]
    return Image.fromarray(rgba, mode="RGBA"), {"pw": pw, "ph": ph, "psm": psm, "cw": cw, "ch": ch, "cpsm": cpsm}


def encode_ps2_tex(
    img_rgba: Image.Image,
    orig_pblk_raw: bytes,
    orig_cblk_raw: bytes,
    p_was_encd: bool = True,
    c_was_encd: bool = True,
) -> Tuple[bytes, bytes]:
    """Encode PIL RGBA image back into matching PS2 pixel & CLUT blocks (preserving 0x30 headers)."""
    pw, ph, _, _, psm = struct.unpack_from("<HHHBb", orig_pblk_raw, 0)
    cw, ch, _, _, cpsm = struct.unpack_from("<HHHBb", orig_cblk_raw, 0)
    common.check(cpsm == 0, f"Unexpected CLUT PSM {cpsm}")

    # Pad into exact (pw, ph) canvas (if img is cropped to w x h)
    canvas = Image.new("RGBA", (pw, ph), (0, 0, 0, 0))
    if img_rgba.size[0] > pw or img_rgba.size[1] > ph:
        raise ValueError(f"Image {img_rgba.size} exceeds texture buffer ({pw}, {ph})")
    canvas.paste(img_rgba.convert("RGBA"), (0, 0))

    if psm == 19:
        indices, pal_pc = quantize_rgba(canvas, max_colors=256)
        pal_ps2 = pal_pc.copy()
        pal_ps2[:, 3] = alpha_pc_to_ps2(pal_ps2[:, 3])
        pal_swiz = csm1_swizzle(pal_ps2)
        p_raw = orig_pblk_raw[:0x30] + indices.tobytes()
        c_raw = orig_cblk_raw[:0x30] + pal_swiz.tobytes()
    elif psm == 20:
        indices, pal_pc = quantize_rgba(canvas, max_colors=16)
        pal_ps2 = pal_pc.copy()
        pal_ps2[:, 3] = alpha_pc_to_ps2(pal_ps2[:, 3])
        flat = indices.reshape(-1)
        packed = (flat[0::2] & 0x0F) | ((flat[1::2] & 0x0F) << 4)
        p_raw = orig_pblk_raw[:0x30] + packed.astype(np.uint8).tobytes()
        c_raw = orig_cblk_raw[:0x30] + pal_ps2.tobytes()
    else:
        raise ValueError(f"Unsupported PSM {psm}")

    p_out = encode_encd(p_raw) if p_was_encd else p_raw
    c_out = encode_encd(c_raw) if c_was_encd else c_raw
    return p_out, c_out


def _pad16(buf: bytearray) -> None:
    rem = len(buf) % 16
    if rem:
        buf.extend(b"\x00" * (16 - rem))


def parse_txdt(data: bytes) -> dict:
    if data[:4] != b"TXDT":
        raise ValueError(f"Not a TXDT file: {data[:4]!r}")
    n_sub = struct.unpack_from("<I", data, 4)[0]
    subs = []
    min_blk = len(data)
    for si in range(n_sub):
        w, h, us, vs, poff_r, coff_r = struct.unpack_from("<IIffII", data, 8 + si * 24)
        poff = poff_r & 0x7FFFFFFF
        coff = coff_r & 0x7FFFFFFF
        p_raw, p_encd, p_span = decode_block_raw(data, poff)
        c_raw, c_encd, c_span = decode_block_raw(data, coff)
        min_blk = min(min_blk, poff, coff)
        subs.append({
            "index": si,
            "w": w, "h": h, "us": us, "vs": vs,
            "poff": poff, "coff": coff,
            "poff_flag": poff_r & 0x80000000, "coff_flag": coff_r & 0x80000000,
            "p_raw": p_raw, "p_encd": p_encd, "p_span": p_span,
            "c_raw": c_raw, "c_encd": c_encd, "c_span": c_span,
        })
    desc_end = 8 + n_sub * 24
    hdr_extra = data[desc_end:min_blk]
    return {"n_sub": n_sub, "subs": subs, "hdr_extra": hdr_extra, "raw": data}


def rebuild_txdt(parsed: dict, replacements: Dict[int, Image.Image]) -> bytes:
    """Rebuild TXDT replacing sub-textures specified in {sub_idx: PIL.Image RGBA}."""
    raw = parsed["raw"]
    n_sub = parsed["n_sub"]
    out = bytearray()
    out.extend(struct.pack("<4sI", b"TXDT", n_sub))
    out.extend(b"\x00" * (n_sub * 24))
    out.extend(parsed["hdr_extra"])
    _pad16(out)

    # Deduplicate unchanged raw blocks by original offset
    placed_orig: Dict[int, int] = {}

    def place_orig(orig_off: int, span: int) -> int:
        if orig_off in placed_orig:
            return placed_orig[orig_off]
        new_off = len(out)
        out.extend(raw[orig_off:orig_off + span])
        _pad16(out)
        placed_orig[orig_off] = new_off
        return new_off

    for s in parsed["subs"]:
        si = s["index"]
        if si in replacements:
            p_out, c_out = encode_ps2_tex(
                replacements[si], s["p_raw"], s["c_raw"],
                p_was_encd=s["p_encd"], c_was_encd=s["c_encd"],
            )
            new_poff = len(out)
            out.extend(p_out)
            _pad16(out)
            new_coff = len(out)
            out.extend(c_out)
            _pad16(out)
        else:
            new_poff = place_orig(s["poff"], s["p_span"])
            new_coff = place_orig(s["coff"], s["c_span"])
        struct.pack_into(
            "<IIffII", out, 8 + si * 24,
            s["w"], s["h"], s["us"], s["vs"],
            new_poff | s["poff_flag"], new_coff | s["coff_flag"],
        )
    return bytes(out)


def parse_jpfl(data: bytes) -> dict:
    if data[:4] != b"JPFL":
        raise ValueError(f"Not a JPFL file: {data[:4]!r}")
    n_tex = struct.unpack_from("<I", data, 8)[0]
    ptrs = list(struct.unpack_from("<7I", data, 0x20))
    tbl_off = ptrs[2] & 0x7FFFFFFF
    common.check(tbl_off == 0x40, f"Unexpected JPFL tbl_off 0x{tbl_off:X}")
    tex_end = min((p & 0x7FFFFFFF) for p in (ptrs[0], ptrs[1], ptrs[3], ptrs[4]) if (p & 0x80000000))

    subs = []
    min_blk = tex_end
    for ti in range(n_tex):
        pr, cr = struct.unpack_from("<II", data, 0x40 + ti * 8)
        poff = 0x40 + (pr & 0x7FFFFFFF)
        coff = 0x40 + (cr & 0x7FFFFFFF)
        p_raw, p_encd, p_span = decode_block_raw(data, poff)
        c_raw, c_encd, c_span = decode_block_raw(data, coff)
        min_blk = min(min_blk, poff, coff)
        pw, ph, _, _, psm = struct.unpack_from("<HHHBb", p_raw, 0)
        subs.append({
            "index": ti,
            "w": pw, "h": ph, "psm": psm,
            "poff": poff, "coff": coff,
            "poff_flag": pr & 0x80000000, "coff_flag": cr & 0x80000000,
            "p_raw": p_raw, "p_encd": p_encd, "p_span": p_span,
            "c_raw": c_raw, "c_encd": c_encd, "c_span": c_span,
        })
    desc_end = 0x40 + n_tex * 8
    tbl_extra = data[desc_end:min_blk]
    tail = data[tex_end:]
    return {
        "hdr": data[:0x40],
        "n_tex": n_tex,
        "ptrs": ptrs,
        "tex_end": tex_end,
        "tbl_extra": tbl_extra,
        "subs": subs,
        "tail": tail,
        "raw": data,
    }


def rebuild_jpfl(
    parsed: dict,
    replacements: Dict[int, Image.Image],
    raw_clut_overrides: Optional[Dict[int, bytes]] = None,
) -> bytes:
    """Rebuild JPFL replacing sub-textures specified in {tex_idx: PIL.Image RGBA}."""
    raw = parsed["raw"]
    n_tex = parsed["n_tex"]
    hdr = bytearray(parsed["hdr"])
    out = bytearray(hdr)
    out.extend(b"\x00" * (n_tex * 8))
    out.extend(parsed["tbl_extra"])
    _pad16(out)

    placed_orig: Dict[int, int] = {}

    def place_orig(orig_off: int, span: int) -> int:
        if orig_off in placed_orig:
            return placed_orig[orig_off]
        new_off = len(out)
        out.extend(raw[orig_off:orig_off + span])
        _pad16(out)
        placed_orig[orig_off] = new_off
        return new_off

    for s in parsed["subs"]:
        ti = s["index"]
        if ti in replacements:
            p_out, c_out = encode_ps2_tex(
                replacements[ti], s["p_raw"], s["c_raw"],
                p_was_encd=s["p_encd"], c_was_encd=s["c_encd"],
            )
            new_poff = len(out)
            out.extend(p_out)
            _pad16(out)
            new_coff = len(out)
            out.extend(c_out)
            _pad16(out)
        elif raw_clut_overrides and ti in raw_clut_overrides:
            new_poff = place_orig(s["poff"], s["p_span"])
            c_raw = raw_clut_overrides[ti]
            c_out = encode_encd(c_raw) if s["c_encd"] else c_raw
            new_coff = len(out)
            out.extend(c_out)
            _pad16(out)
        else:
            new_poff = place_orig(s["poff"], s["p_span"])
            new_coff = place_orig(s["coff"], s["c_span"])
        struct.pack_into(
            "<II", out, 0x40 + ti * 8,
            (new_poff - 0x40) | s["poff_flag"],
            (new_coff - 0x40) | s["coff_flag"],
        )

    new_tex_end = len(out)
    old_tex_end = parsed["tex_end"]
    delta = new_tex_end - old_tex_end
    for pi, p in enumerate(parsed["ptrs"]):
        if (p & 0x80000000) and ((p & 0x7FFFFFFF) >= old_tex_end):
            struct.pack_into("<I", out, 0x20 + pi * 4, ((p & 0x7FFFFFFF) + delta) | 0x80000000)

    out.extend(parsed["tail"])
    return bytes(out)


def _self_test_synthetic() -> None:
    """Offline codec round-trip test requiring no PS2 ISO."""
    rng = np.random.default_rng(42)
    # 1. ENCD round-trip across edge cases
    for label, sample in (
        ("empty", b""),
        ("uniform", b"\x5A" * 500),
        ("alternating", b"\x00\xFF" * 200),
        ("long_runs", bytes([1]) * 300 + bytes([2]) * 1 + bytes([3]) * 127 + bytes(range(100))),
        ("random", rng.integers(0, 256, size=1024, dtype=np.uint8).tobytes()),
    ):
        enc = encode_encd(sample)
        dec = decode_encd(enc)
        common.check(dec == sample, f"ENCD round-trip failed for {label}")

    # 2. CSM1 swizzle involution
    pal = np.arange(256 * 4, dtype=np.uint8).reshape((256, 4))
    common.check(np.array_equal(csm1_swizzle(csm1_swizzle(pal)), pal), "CSM1 swizzle is not an involution")

    # 3. Synthetic 8-bit (PSM=19) and 4-bit (PSM=20) texture encode/decode + TXDT/JPFL containers
    grad = np.zeros((32, 32, 4), dtype=np.uint8)
    for y in range(32):
        for x in range(32):
            grad[y, x] = (x * 8, y * 8, (x + y) * 4, 0 if (x + y) < 8 else min(255, y * 8 + 7))
    im_syn = Image.fromarray(grad, mode="RGBA")

    def make_hdr(w: int, h: int, psm: int) -> bytes:
        return struct.pack("<HHHBb", w, h, 0, 0, psm) + b"\x00" * (0x30 - 8)

    p8_hdr = make_hdr(32, 32, 19)
    c8_hdr = make_hdr(16, 16, 0)
    p8_raw = p8_hdr + bytes(32 * 32)
    c8_raw = c8_hdr + bytes(256 * 4)
    p8_enc, c8_enc = encode_ps2_tex(im_syn, p8_raw, c8_raw, p_was_encd=True, c_was_encd=True)
    im8, meta8 = decode_ps2_tex(decode_encd(p8_enc), decode_encd(c8_enc), 32, 32)
    common.check(meta8["psm"] == 19 and im8.size == (32, 32), f"PSM19 decode mismatch: {meta8}")
    err8 = np.abs(np.asarray(im_syn, dtype=np.int16) - np.asarray(im8, dtype=np.int16)).mean()
    common.check(err8 < 8.0, f"PSM19 round-trip mean error too high: {err8:.2f}")

    p4_hdr = make_hdr(32, 32, 20)
    c4_hdr = make_hdr(16, 1, 0)
    p4_raw = p4_hdr + bytes((32 * 32) // 2)
    c4_raw = c4_hdr + bytes(16 * 4)
    p4_enc, c4_enc = encode_ps2_tex(im_syn, p4_raw, c4_raw, p_was_encd=True, c_was_encd=True)
    im4, meta4 = decode_ps2_tex(decode_encd(p4_enc), decode_encd(c4_enc), 32, 32)
    common.check(meta4["psm"] == 20 and im4.size == (32, 32), f"PSM20 decode mismatch: {meta4}")

    # Synthetic TXDT container (1 sub-texture)
    txdt = bytearray(struct.pack("<4sI", b"TXDT", 1))
    txdt.extend(b"\x00" * 24)
    _pad16(txdt)
    poff = len(txdt)
    txdt.extend(p8_enc)
    _pad16(txdt)
    coff = len(txdt)
    txdt.extend(c8_enc)
    _pad16(txdt)
    struct.pack_into("<IIffII", txdt, 8, 32, 32, 1.0, 1.0, poff, coff)
    pt = parse_txdt(bytes(txdt))
    rt_txdt = rebuild_txdt(pt, {0: im_syn})
    pt2 = parse_txdt(rt_txdt)
    common.check(pt2["n_sub"] == 1 and pt2["subs"][0]["w"] == 32, "Synthetic TXDT round-trip failed")

    # Synthetic JPFL container (1 sub-texture + tail pointer + raw_clut_overrides)
    jpfl = bytearray(0x40)
    struct.pack_into("<4sII", jpfl, 0, b"JPFL", 0, 1)
    jpfl.extend(b"\x00" * 8)
    _pad16(jpfl)
    jp_poff = len(jpfl)
    jpfl.extend(p4_enc)
    _pad16(jpfl)
    jp_coff = len(jpfl)
    jpfl.extend(c4_enc)
    _pad16(jpfl)
    tex_end = len(jpfl)
    tail = b"TAIL1234"
    jpfl.extend(tail)
    struct.pack_into("<II", jpfl, 0x40, jp_poff - 0x40, jp_coff - 0x40)
    struct.pack_into("<7I", jpfl, 0x20, tex_end | 0x80000000, 0, 0x40, 0, 0, 0, 0)
    pj = parse_jpfl(bytes(jpfl))
    rt_jpfl = rebuild_jpfl(pj, {0: im_syn})
    pj2 = parse_jpfl(rt_jpfl)
    common.check(pj2["n_tex"] == 1 and pj2["tail"] == tail, "Synthetic JPFL replace round-trip failed")
    override_clut = bytearray(decode_encd(c4_enc))
    override_clut[0x33] = 0x80
    rt_jpfl_ov = rebuild_jpfl(pj, {}, raw_clut_overrides={0: bytes(override_clut)})
    pj3 = parse_jpfl(rt_jpfl_ov)
    common.check(pj3["subs"][0]["c_raw"][0x33] == 0x80 and pj3["tail"] == tail, "Synthetic JPFL raw_clut_overrides failed")
    print(f"[CODEC] Synthetic self-tests PASS (ENCD, CSM1, PSM19 err={err8:.2f}, PSM20, TXDT, JPFL)!")


def _self_test():
    scratch = os.path.join(common.WORK_DIR, "codec_test")
    os.makedirs(scratch, exist_ok=True)
    entries = common.get_iso_entries(common.ORIG_ISO)
    pb_base = entries["/PROJECT.BIN;1"]["lba"] * common.SECTOR_SIZE

    with open(common.ORIG_ISO, "rb") as f:
        f.seek(pb_base)
        pb = common.parse_project_bin(f.read(common.PB_DATA_START))
        order = dict(pb["order_pairs"])

        txdt_ok = 0
        jpfl_ok = 0
        encd_checked = 0
        for fid, sec in pb["order_pairs"]:
            sz = pb["recs"][fid][6]
            f.seek(pb_base + common.PB_DATA_START + sec * common.SECTOR_SIZE)
            m = f.read(4)
            if m not in (b"TXDT", b"JPFL"):
                continue
            f.seek(pb_base + common.PB_DATA_START + sec * common.SECTOR_SIZE)
            data = f.read(sz)
            if m == b"TXDT":
                p = parse_txdt(data)
                rebuilt = rebuild_txdt(p, {})
                p2 = parse_txdt(rebuilt)
                common.check(p2["n_sub"] == p["n_sub"], f"TXDT fid={fid} n_sub mismatch")
                txdt_ok += 1
            else:
                p = parse_jpfl(data)
                rebuilt = rebuild_jpfl(p, {})
                p2 = parse_jpfl(rebuilt)
                common.check(p2["n_tex"] == p["n_tex"], f"JPFL fid={fid} n_tex mismatch")
                common.check(p2["tail"] == p["tail"], f"JPFL fid={fid} tail mismatch")
                jpfl_ok += 1

        print(f"[CODEC] Null-op round-trip: TXDT {txdt_ok}/2072 OK, JPFL {jpfl_ok}/76 OK!")

        # Test ENCD encode->decode + RGBA alpha-glow quantize round-trip on fid=1616 (move glow) & fid=896 (teal nameplate)
        for fid in (1616, 896):
            f.seek(pb_base + common.PB_DATA_START + order[fid] * common.SECTOR_SIZE)
            data = f.read(pb["recs"][fid][6])
            p = parse_txdt(data)
            s = p["subs"][0]
            # Exact ENCD re-encode test
            common.check(decode_encd(encode_encd(s["p_raw"])) == s["p_raw"], f"ENCD p_raw mismatch fid={fid}")
            common.check(decode_encd(encode_encd(s["c_raw"])) == s["c_raw"], f"ENCD c_raw mismatch fid={fid}")
            encd_checked += 1

            orig_im, _ = decode_ps2_tex(s["p_raw"], s["c_raw"], s["w"], s["h"])
            rebuilt = rebuild_txdt(p, {0: orig_im})
            p2 = parse_txdt(rebuilt)
            s2 = p2["subs"][0]
            rt_im, _ = decode_ps2_tex(s2["p_raw"], s2["c_raw"], s2["w"], s2["h"])

            a1 = np.asarray(orig_im, dtype=np.int16)
            a2 = np.asarray(rt_im, dtype=np.int16)
            diff = np.abs(a1 - a2)
            print(f"[CODEC] fid={fid} RGBA round-trip: max_err={diff.max()}, mean_err={diff.mean():.3f}, size {len(data)}->{len(rebuilt)}")
            # Save side-by-side PNG
            cmp_im = Image.new("RGBA", (orig_im.width, orig_im.height * 2 + 4), (30, 35, 45, 255))
            cmp_im.paste(orig_im, (0, 0), orig_im)
            cmp_im.paste(rt_im, (0, orig_im.height + 4), rt_im)
            cmp_im.save(os.path.join(scratch, f"rt_test_{fid}.png"))

        # Test JPFL replace round-trip on fid=459 sub 17 ("PRESS START" glow!)
        f.seek(pb_base + common.PB_DATA_START + order[459] * common.SECTOR_SIZE)
        data = f.read(pb["recs"][459][6])
        p = parse_jpfl(data)
        s = p["subs"][17]
        orig_im, _ = decode_ps2_tex(s["p_raw"], s["c_raw"], s["w"], s["h"])
        rebuilt = rebuild_jpfl(p, {17: orig_im})
        p2 = parse_jpfl(rebuilt)
        common.check(p2["tail"] == p["tail"], "JPFL fid=459 tail mismatch")
        rt_im, _ = decode_ps2_tex(p2["subs"][17]["p_raw"], p2["subs"][17]["c_raw"])
        diff = np.abs(np.asarray(orig_im, dtype=np.int16) - np.asarray(rt_im, dtype=np.int16))
        print(f"[CODEC] JPFL fid=459[17] round-trip: max_err={diff.max()}, mean_err={diff.mean():.3f}, size {len(data)}->{len(rebuilt)}")
        cmp_im = Image.new("RGBA", (orig_im.width, orig_im.height * 2 + 4), (30, 35, 45, 255))
        cmp_im.paste(orig_im, (0, 0), orig_im)
        cmp_im.paste(rt_im, (0, orig_im.height + 4), rt_im)
        cmp_im.save(os.path.join(scratch, "rt_test_jpfl_459_17.png"))

        print("[CODEC] ALL SELF-TESTS PASSED!")


if __name__ == "__main__":
    import argparse
    ap = argparse.ArgumentParser(description="Run PS2 TXDT/JPFL/ENCD codec round-trip self-tests.")
    ap.add_argument("--no-iso", action="store_true", help="Run only synthetic offline self-tests without reading the ISO")
    args = ap.parse_args()
    _self_test_synthetic()
    if not args.no_iso:
        _self_test()
