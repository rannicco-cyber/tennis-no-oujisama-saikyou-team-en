import hashlib
import json
import os
import re
import struct
from typing import Dict, List, Optional, Tuple

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CONFIG_PATH = os.path.join(PROJECT_ROOT, "config.json")


def _load_config() -> dict:
    if os.path.exists(CONFIG_PATH):
        with open(CONFIG_PATH, "r", encoding="utf-8") as f:
            return json.load(f)
    return {}


CONFIG = _load_config()

WORKSPACE = os.environ.get("TENNIS_PROJECT_ROOT", PROJECT_ROOT)
ORIG_ISO_NAME = CONFIG.get("orig_iso_name", "Tennis no Oujisama - Saikyou Team o Kessei seyo! (Japan) (v2.01).iso")
EN_ISO_NAME = CONFIG.get("en_iso_name", "Tennis no Oujisama - Saikyou Team o Kessei seyo! (Japan) (v2.01) [EN].iso")
ORIG_ISO = os.environ.get("TENNIS_ORIG_ISO", os.path.join(WORKSPACE, ORIG_ISO_NAME))
EN_ISO = os.environ.get("TENNIS_EN_ISO", os.path.join(WORKSPACE, EN_ISO_NAME))

TOOLS_DIR = os.path.join(PROJECT_ROOT, "tools")
TRANS_DIR = os.path.join(PROJECT_ROOT, "translation")
WORK_DIR = os.environ.get("TENNIS_WORK_DIR", os.path.join(WORKSPACE, CONFIG.get("work_dir", "build")))

# Canonical original disc identification constants (Japan v2.01)
ORIG_ISO_SIZE = 1452834816
ORIG_DISC_SERIAL = "SLPM_656.80"
ORIG_DISC_VER = "2.01"
ORIG_ISO_SHA256 = "1efc5d4188f0a2f52dd1c9f2e610fad375b46d58f9a5cbf65f56e94a29d3b556"
ORIG_ELF_SHA256 = "49a751642af579495a65279ab936ca92afaa8bc3cc3e76151eba44eee63d18ed"
ORIG_PBIN_SIZE = 233314304
ORIG_PBIN_SHA256 = "4eb0f8bb3651f873e50c3986afb0c12cc8ea8dd329ef8cc069b53e5300cd2791"

JP_ALLOWLIST_PATH = os.path.join(TRANS_DIR, "jp_allowlist.json")

# Verified ELF layout constants for SLPM_656.80
ELF_BASE_VADDR = 0x00100000
ELF_LOAD_FILE_OFF = 0x80
ELF_LOAD_FILESZ = 0x3E9F00
ELF_EXPECTED_SIZE = 4106204

ASCII_TABLE_VADDR = 0x0041CA90
SJIS_TBL_81_VADDR = 0x0041C9D0
SJIS_TBL_E0_VADDR = 0x0041CA50
VWF_TABLE_VADDR = 0x0048EBC0

# Space width & font-engine VWF patch targets
SPACE_GLYPH = 0x0000
ORIG_SPACE_WIDTH = 20
EN_SPACE_WIDTH = 9          # VWF space advance = (2.0 * 9 / 3.0) + 1.0 = 7.0 px
VWF_TRACK_FLOAT_HI = 0x3F80 # 1.0f (original: 0x4040 = 3.0f)
VWF_TRACK_PX = 1
EN_SPACE_ADVANCE_PX = 7
ORIG_ROW_HEIGHT = 24
EN_ROW_HEIGHT = 21          # Safe >= 20 (matches 0x0036CD3C's 20+1=21)

# Verified MIPS patches for SLPM_656.80 text engine (vaddr, orig_word, new_word, label)
def get_elf_font_patches():
    return [
        (0x003090D4, 0x0200202D, 0x3C038800, "ctor default VWF+DropShadow: lui v1, 0x8800"),
        (0x003090D8, 0x24050001, 0xAE030180, "ctor default VWF+DropShadow: sw v1, 384(s0)"),
        (0x003090DC, 0x0C0C2F3C, 0x00000000, "ctor default VWF+DropShadow: nop"),
        (0x003090E0, 0xAE000180, 0x00000000, "ctor default VWF+DropShadow: nop"),
        (0x00309B8C, 0x3C034040, 0x3C030000 | VWF_TRACK_FLOAT_HI, "VWF tracking draw"),
        (0x0030B100, 0x3C024040, 0x3C020000 | VWF_TRACK_FLOAT_HI, "VWF tracking measure1"),
        (0x0030B4D0, 0x3C024040, 0x3C020000 | VWF_TRACK_FLOAT_HI, "VWF tracking measure2"),
        (0x0030B8A4, 0x3C034040, 0x3C030000 | VWF_TRACK_FLOAT_HI, "VWF tracking measure3"),
        (0x003092C8, 0x24020018, 0x24020000 | EN_ROW_HEIGHT, f"default row height {ORIG_ROW_HEIGHT}->{EN_ROW_HEIGHT}"),
    ]

# Special control glyphs
GLYPH_TERM = 0x7FFF
GLYPH_NEWLINE = 0x8000
GLYPH_COLOR = 0x8001
GLYPH_HALF_ON = 0x8003
GLYPH_HALF_OFF = 0x8004

# ELF u16 relocated segment (repurposed PH[1]) and shifted heap start
ELF_U16_SEG_VADDR = 0x005C0000
ELF_U16_SEG_MAX_SIZE = 0x80000
ELF_NEW_HEAP_START = 0x00640000
ELF_JPFL_CODE_VADDR = 0x00610000
ELF_NO_VWF_HELPER_VADDR = 0x00611000
ELF_NAME14_CODE_VADDR = 0x00611080
ELF_SCOUT_BIO_HELPER_VADDR = 0x00611480
ELF_JPFL_TBL_VADDR = 0x00612000
ELF_JPFL_SEG_END_VADDR = 0x0061A000
ELF_FONT_GLYPH_PATCH_VADDR = 0x0061A000
ELF_PH1_END_VADDR = 0x0061C000
NAME14_MAX_CHARS = 14

# Embedded 20x20 4bpp RLE-compressed font table & data base in SLPM_656.80
FONT_GLYPH_TBL_VADDR = 0x0041CCC4
FONT_GLYPH_DATA_VADDR = 0x00420604
EN_FONT_GLYPHS_PATH = os.path.join(TRANS_DIR, "en_font_glyphs.json")


def _rows_to_font_bmp(rows: List[str]) -> bytes:
    """Convert 20 rows of 20 hex-or-'.' characters to 200-byte 4bpp LE-nibble glyph bitmap."""
    check(len(rows) == 20, f"Expected 20 glyph rows, got {len(rows)}", ValueError)
    out = bytearray(200)
    for y, row in enumerate(rows):
        check(len(row) == 20, f"Row {y} length {len(row)} != 20", ValueError)
        for bx in range(10):
            c_lo = row[bx * 2]
            c_hi = row[bx * 2 + 1]
            lo = 0 if c_lo == "." else int(c_lo, 16)
            hi = 0 if c_hi == "." else int(c_hi, 16)
            out[y * 10 + bx] = (hi << 4) | lo
    return bytes(out)


def decode_font_glyph(raw: bytes) -> bytes:
    """Decode a SLPM_656.80 compressed 20x20 4bpp glyph (matches 0x0030A5C0)."""
    check(len(raw) >= 1, "Empty compressed glyph data", ValueError)
    n_mask = raw[0]
    check(1 + n_mask <= len(raw), "Truncated glyph bitmask", ValueError)
    mask = raw[1:1 + n_mask]
    cmd = raw[1 + n_mask:]
    ci = mi = bit = 0
    rem = [0] * 10
    val = [0] * 10
    out = bytearray(200)
    oi = 0
    for _y in range(20):
        for x in range(10):
            if rem[x] > 0:
                out[oi] = val[x]
                rem[x] -= 1
            else:
                b = (mask[mi] >> (7 - bit)) & 1 if mi < len(mask) else 0
                bit += 1
                if bit == 8:
                    bit = 0
                    mi += 1
                if b:
                    check(ci + 2 <= len(cmd), "Truncated glyph rect command", ValueError)
                    wh = cmd[ci]
                    v = cmd[ci + 1]
                    ci += 2
                    w = (wh >> 4) or 16
                    h = (wh & 0xF) or 16
                    check(x + w <= 10, f"Glyph rect width overflow at x={x}, w={w}", ValueError)
                    for dx in range(w):
                        rem[x + dx] = h
                        val[x + dx] = v
                    out[oi] = val[x]
                    rem[x] -= 1
                else:
                    check(ci + 1 <= len(cmd), "Truncated glyph literal command", ValueError)
                    out[oi] = cmd[ci]
                    ci += 1
            oi += 1
    check(ci == len(cmd), f"Trailing glyph command bytes: used {ci} of {len(cmd)}", ValueError)
    return bytes(out)


def encode_font_glyph(bmp: bytes) -> bytes:
    """Encode a 200-byte 20x20 4bpp glyph into SLPM_656.80 format (0x0030A5C0)."""
    check(len(bmp) == 200, f"Expected 200-byte glyph bitmap, got {len(bmp)}", ValueError)
    rem = [0] * 10
    val = [0] * 10
    bits: List[int] = []
    cmd = bytearray()
    for y in range(20):
        for x in range(10):
            if rem[x] > 0:
                rem[x] -= 1
                continue
            v = bmp[y * 10 + x]
            max_w = 0
            while x + max_w < 10 and rem[x + max_w] == 0 and bmp[y * 10 + x + max_w] == v:
                max_w += 1
            best_area = 1
            best_w = 1
            best_h = 1
            h_limit = min(16, 20 - y)
            for w in range(1, max_w + 1):
                h = 1
                while h < h_limit and all(bmp[(y + h) * 10 + x + dx] == v for dx in range(w)):
                    h += 1
                area = w * h
                if area > best_area:
                    best_area = area
                    best_w = w
                    best_h = h
            if best_area >= 3 or best_h >= 2 or (best_w >= 3):
                bits.append(1)
                cmd.append(((best_w & 0xF) << 4) | (best_h & 0xF))
                cmd.append(v)
                for dx in range(best_w):
                    rem[x + dx] = best_h
                    val[x + dx] = v
                rem[x] -= 1
            else:
                bits.append(0)
                cmd.append(v)
    n_mask = (len(bits) + 7) // 8
    mask = bytearray(n_mask)
    for i, b in enumerate(bits):
        if b:
            mask[i >> 3] |= 1 << (7 - (i & 7))
    encoded = bytes([n_mask]) + bytes(mask) + bytes(cmd)
    check(decode_font_glyph(encoded) == bmp, "Font glyph encode/decode round-trip failed", ValueError)
    return encoded


def get_elf_font_glyph_patches() -> Tuple[bytes, List[Tuple[int, int, int, str]], List[Tuple[int, bytes, bytes, str]]]:
    """Load pre-rendered 94 ASCII glyphs from EN_FONT_GLYPHS_PATH for ELF_FONT_GLYPH_PATCH_VADDR."""
    check(os.path.isfile(EN_FONT_GLYPHS_PATH), f"Missing font glyph file: {EN_FONT_GLYPHS_PATH}", FileNotFoundError)
    with open(EN_FONT_GLYPHS_PATH, "r", encoding="utf-8") as f:
        data = json.load(f)
    records = data["glyphs"]
    check(len(records) == 94, f"Expected 94 ASCII glyphs in {EN_FONT_GLYPHS_PATH}, got {len(records)}", ValueError)

    blob = bytearray()
    tbl_patches: List[Tuple[int, int, int, str]] = []
    vwf_patches: List[Tuple[int, bytes, bytes, str]] = []
    for rec in records:
        ch = rec["char"]
        gid = int(rec["glyph_id"])
        orig_tbl_off = int(rec["orig_tbl_off"])
        orig_vwf = bytes(rec["orig_vwf"])
        new_vwf = bytes(rec["new_vwf"])
        enc = bytes.fromhex(rec["enc_hex"])
        glyph_va = ELF_FONT_GLYPH_PATCH_VADDR + len(blob)
        blob.extend(enc)
        while len(blob) % 4 != 0:
            blob.append(0)
        tbl_patches.append((FONT_GLYPH_TBL_VADDR + gid * 4, orig_tbl_off, glyph_va - FONT_GLYPH_DATA_VADDR, f"glyph {gid} ({ch!r}) offset"))
        vwf_patches.append((VWF_TABLE_VADDR + gid * 2, orig_vwf, new_vwf, f"glyph {gid} ({ch!r}) VWF"))

    budget = ELF_PH1_END_VADDR - ELF_FONT_GLYPH_PATCH_VADDR
    check(len(blob) <= budget, f"Font glyph blob {len(blob)} B exceeds budget {budget} B", ValueError)
    return bytes(blob), tbl_patches, vwf_patches


def get_elf_scout_bio_helper() -> Tuple[bytes, List[Tuple[int, int, int, str]]]:
    """Return MIPS R5900 helper at ELF_SCOUT_BIO_HELPER_VADDR scaling Scout bio MyText to 0.85x."""
    words = [
        0x27BDFFE0,  # addiu sp, sp, -32
        0xFFBF0010,  # sd    ra, 16(sp)
        0xFFB00000,  # sd    s0, 0(sp)
        0x0080802D,  # daddu s0, a0, zero
        0x0C0C2EC8,  # jal   0x0030BB20 (SetMaxWidth(bio, 27))
        0x00000000,  # nop
        0x3C023F59,  # lui   v0, 0x3F59
        0x3442999A,  # ori   v0, v0, 0x999A (0.85f)
        0x3C033F80,  # lui   v1, 0x3F80     (1.0f)
        0xAE0200D0,  # sw    v0, 0xD0(s0)   (scale.x = 0.85f)
        0xAE0200D4,  # sw    v0, 0xD4(s0)   (scale.y = 0.85f)
        0xAE0300D8,  # sw    v1, 0xD8(s0)   (scale.z = 1.0f)
        0xAE0300DC,  # sw    v1, 0xDC(s0)   (scale.w = 1.0f)
        0x3C024000,  # lui   v0, 0x4000     (+2.0f)
        0xAE0200B4,  # sw    v0, 0xB4(s0)   (pos.y = +2.0f)
        0xDFBF0010,  # ld    ra, 16(sp)
        0xDFB00000,  # ld    s0, 0(sp)
        0x03E00008,  # jr    ra
        0x27BD0020,  # addiu sp, sp, 32
    ]
    blob = struct.pack(f"<{len(words)}I", *words)
    jal_helper = (3 << 26) | ((ELF_SCOUT_BIO_HELPER_VADDR >> 2) & 0x03FFFFFF)
    patches = [
        (0x00321F08, 0x0C0C2EC8, jal_helper, "Scout bio scale+pos helper"),
        (0x00321F0C, 0x24050017, 0x2405001B, "Scout bio max_width 23->27"),
        (0x00321F84, 0x3C03C250, 0x3C03C260, "Scout status pos.y -52->-56"),
    ]
    return blob, patches


def get_elf_no_vwf_helper() -> Tuple[bytes, List[Tuple[int, int, int, str]]]:
    """Return MIPS R5900 create_text_no_vwf wrapper blob at ELF_NO_VWF_HELPER_VADDR and 5 callsite patches."""
    words = [
        0x27BDFFF0,  # 0x00611000: addiu sp, sp, -16
        0xFFBF0000,  # 0x00611004: sd    ra, 0(sp)
        0x0C0C23B8,  # 0x00611008: jal   0x00308EE0 (create_text)
        0x00000000,  # 0x0061100C: nop
        0x10400006,  # 0x00611010: beq   v0, zero, 0x0061102C
        0xDFBF0000,  # 0x00611014: ld    ra, 0(sp) (delay slot)
        0x8C430180,  # 0x00611018: lw    v1, 384(v0)
        0x3C017FFF,  # 0x0061101C: lui   at, 0x7FFF
        0x3421FFFF,  # 0x00611020: ori   at, at, 0xFFFF
        0x00611824,  # 0x00611024: and   v1, v1, at (clear VWF bit 31)
        0xAC430180,  # 0x00611028: sw    v1, 384(v0)
        0x03E00008,  # 0x0061102C: jr    ra
        0x27BD0010,  # 0x00611030: addiu sp, sp, 16 (delay slot)
    ]
    blob = struct.pack(f"<{len(words)}I", *words)
    jal_helper = (3 << 26) | ((ELF_NO_VWF_HELPER_VADDR >> 2) & 0x03FFFFFF)
    patches = [
        (0x003197F8, 0x0C0C23B8, jal_helper, "Name Entry grid text no-VWF"),
        (0x00319980, 0x0C0C23B8, jal_helper, "Name Entry name-slot text no-VWF"),
        (0x0033D7A8, 0x0C0C23B8, jal_helper, "Password Entry grid text no-VWF"),
        (0x0033D858, 0x0C0C23B8, jal_helper, "Password Entry slot text no-VWF"),
        (0x0033F000, 0x0C0C23B8, jal_helper, "Password Entry extra grid text no-VWF"),
    ]
    return blob, patches
UDF_ELF_FE_SEC = 312
# Words below this file offset are MIPS code (false-positive "pointers" are instruction encodings)
ELF_DATA_PTR_MIN_FOFF = 0x2BB000

# PROJECT.BIN layout constants
PB_HDR_SIZE = 0x800
PB_PTR_TBL_OFF = 0x800
PB_PTR_TBL_SIZE = 0x3800
PB_REC_TBL_OFF = 0x4000
PB_REC_TBL_END = 0x17000
PB_REC_SIZE = 28
PB_ORDER_TBL_OFF = 0x17000
PB_ORDER_TBL_END = 0x1C800
PB_DATA_START = 0x1C800
SECTOR_SIZE = 2048


def v2f(vaddr: int) -> int:
    return vaddr - ELF_BASE_VADDR + ELF_LOAD_FILE_OFF


def f2v(foff: int) -> int:
    return ELF_BASE_VADDR + foff - ELF_LOAD_FILE_OFF


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_file(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(4 * 1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def resolve_font_path(candidates: List[str]) -> str:
    search_dirs = []
    env_dir = os.environ.get("TENNIS_FONT_DIR")
    if env_dir:
        search_dirs.append(env_dir)
    windir = os.environ.get("WINDIR")
    if windir:
        search_dirs.append(os.path.join(windir, "Fonts"))
    search_dirs.extend([
        "/usr/share/fonts/truetype/dejavu",
        "/usr/share/fonts/truetype/liberation",
        "/usr/share/fonts/truetype/msttcorefonts",
        "/usr/share/fonts",
        os.path.expanduser("~/Library/Fonts"),
        "/Library/Fonts",
    ])
    for cand in candidates:
        if os.path.isabs(cand) and os.path.isfile(cand):
            return cand
        for d in search_dirs:
            p = os.path.join(d, cand)
            if os.path.isfile(p):
                return p
    raise FileNotFoundError(
        f"Could not find any font from {candidates} in {search_dirs}. "
        "Set TENNIS_FONT_DIR or update config.json."
    )


GFX_INPUT_JSONS = ("characters.json", "moves.json", "profiles.json", "ui_jpfl.json", "ui_txdt.json")
GFX_RENDER_SCRIPTS = ("gfx_render.py", "gfx_codec.py")
FONT_DEFAULTS = {
    "bold": ["segoeuib.ttf", "DejaVuSans-Bold.ttf", "LiberationSans-Bold.ttf"],
    "arial_bold": ["arialbd.ttf", "LiberationSans-Bold.ttf", "DejaVuSans-Bold.ttf"],
    "impact": ["impact.ttf", "DejaVuSans-Bold.ttf"],
    "condensed": ["bahnschrift.ttf", "DejaVuSansCondensed-Bold.ttf", "DejaVuSans-Bold.ttf"],
    "verdana_bold": ["verdanab.ttf", "DejaVuSans-Bold.ttf"],
}
RENDER_MANIFEST_NAME = "_render_manifest.json"


def compute_gfx_inputs_fingerprint(gfx_dir: Optional[str] = None) -> dict:
    """Fingerprint translation/gfx JSONs, renderer scripts, resolved font file hashes, and Pillow/NumPy versions."""
    gfx_dir = gfx_dir or os.path.join(TRANS_DIR, "gfx")
    gfx_json_sha256: Dict[str, str] = {}
    for fname in GFX_INPUT_JSONS:
        p = os.path.join(gfx_dir, fname)
        check(os.path.isfile(p), f"Missing graphics translation JSON: {p}", FileNotFoundError)
        gfx_json_sha256[fname] = sha256_file(p)

    gfx_code_sha256: Dict[str, str] = {}
    for fname in GFX_RENDER_SCRIPTS:
        p = os.path.join(TOOLS_DIR, fname)
        check(os.path.isfile(p), f"Missing graphics renderer script: {p}", FileNotFoundError)
        gfx_code_sha256[fname] = sha256_file(p)

    fonts_cfg = CONFIG.get("fonts", {})
    fonts: Dict[str, Dict[str, str]] = {}
    font_sha256_only: Dict[str, str] = {}
    for role, default_cands in FONT_DEFAULTS.items():
        p = resolve_font_path(fonts_cfg.get(role, default_cands))
        h = sha256_file(p)
        fonts[role] = {
            "filename": os.path.basename(p),
            "path": p,
            "sha256": h,
        }
        font_sha256_only[role] = h

    pil_ver: Optional[str]
    np_ver: Optional[str]
    try:
        import PIL
        pil_ver = PIL.__version__
    except Exception:
        pil_ver = None
    try:
        import numpy
        np_ver = numpy.__version__
    except Exception:
        np_ver = None

    packages = {"Pillow": pil_ver, "numpy": np_ver}
    canonical = json.dumps(
        {
            "gfx_json_sha256": gfx_json_sha256,
            "gfx_code_sha256": gfx_code_sha256,
            "font_sha256": font_sha256_only,
            "packages": packages,
        },
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    return {
        "combined_sha256": sha256_bytes(canonical),
        "gfx_json_sha256": gfx_json_sha256,
        "gfx_code_sha256": gfx_code_sha256,
        "fonts": fonts,
        "packages": packages,
    }


def verify_gfx_render_manifest(patched_dir: str, gfx_dir: Optional[str] = None) -> dict:
    """Verify patched graphics render manifest exists and matches current inputs/code/fonts/packages."""
    manifest_path = os.path.join(patched_dir, RENDER_MANIFEST_NAME)
    check(
        os.path.isfile(manifest_path),
        f"Missing graphics render manifest: {manifest_path}. Run: py tools\\gfx_render.py",
        RuntimeError,
    )
    with open(manifest_path, "r", encoding="utf-8") as f:
        rendered = json.load(f)
    current = compute_gfx_inputs_fingerprint(gfx_dir=gfx_dir)
    if rendered.get("combined_sha256") != current["combined_sha256"]:
        diffs: List[str] = []
        old_jsons = rendered.get("gfx_json_sha256", {})
        for fname, h in current["gfx_json_sha256"].items():
            if old_jsons.get(fname) != h:
                diffs.append(f"json:{fname}")
        old_code = rendered.get("gfx_code_sha256", {})
        for fname, h in current["gfx_code_sha256"].items():
            if old_code.get(fname) != h:
                diffs.append(f"code:{fname}")
        old_fonts = rendered.get("fonts", {})
        for role, info in current["fonts"].items():
            if old_fonts.get(role, {}).get("sha256") != info["sha256"]:
                diffs.append(f"font:{role} ({old_fonts.get(role, {}).get('filename')} -> {info['filename']})")
        old_pkgs = rendered.get("packages", {})
        for pkg, ver in current["packages"].items():
            if old_pkgs.get(pkg) != ver:
                diffs.append(f"pkg:{pkg} ({old_pkgs.get(pkg)} -> {ver})")
        detail = ", ".join(diffs) if diffs else "combined_sha256 mismatch"
        raise RuntimeError(
            f"Stale graphics in {patched_dir} ({detail}). Re-render with: py tools\\gfx_render.py"
        )
    return current


def load_jp_allowlist() -> Dict[str, set]:
    if not os.path.exists(JP_ALLOWLIST_PATH):
        return {"elf_sjis": set(), "elf_u16": set(), "ksts": set(), "ksts_choices": set()}
    with open(JP_ALLOWLIST_PATH, "r", encoding="utf-8") as f:
        data = json.load(f)
    return {
        "elf_sjis": set(data.get("elf_sjis", [])),
        "elf_u16": set(data.get("elf_u16", [])),
        "ksts": set(data.get("ksts", [])),
        "ksts_choices": set(data.get("ksts_choices", [])),
    }


def check(cond: bool, msg: str, exc_type=RuntimeError) -> None:
    """Explicit runtime guard that is never stripped by `python -O`."""
    if not cond:
        raise exc_type(msg)


def get_expected_gfx_fids(gfx_dir: Optional[str] = None) -> Dict[int, str]:
    """Return expected patched graphics file IDs mapped to kind ('TXDT' or 'JPFL')."""
    gfx_dir = gfx_dir or os.path.join(TRANS_DIR, "gfx")
    expected: Dict[int, str] = {}

    def add(fid: int, kind: str) -> None:
        prev = expected.get(fid)
        if prev is not None and prev != kind:
            raise ValueError(f"Conflicting graphics kind for fid={fid}: {prev} vs {kind}")
        expected[fid] = kind

    with open(os.path.join(gfx_dir, "moves.json"), "r", encoding="utf-8") as f:
        moves = json.load(f)
    for fid_s, v in moves.items():
        if not v.get("skip"):
            add(int(fid_s), "TXDT")

    with open(os.path.join(gfx_dir, "profiles.json"), "r", encoding="utf-8") as f:
        profiles = json.load(f)
    for fid_s in profiles:
        add(int(fid_s), "TXDT")

    with open(os.path.join(gfx_dir, "characters.json"), "r", encoding="utf-8") as f:
        chars = json.load(f)
    for fid_s in chars["names_856"]:
        add(int(fid_s), "TXDT")
    if chars.get("names_949"):
        add(949, "TXDT")
    if chars.get("names_2274"):
        add(2274, "TXDT")
    for grp in ("school_975", "gold_1557", "eyebar_1234"):
        for fid_s in chars[grp]:
            add(int(fid_s), "TXDT")

    with open(os.path.join(gfx_dir, "ui_txdt.json"), "r", encoding="utf-8") as f:
        ui_txdt = json.load(f)
    for e in ui_txdt:
        if e["fid"] == 954 and e["sub"] == 0:
            continue
        add(int(e["fid"]), "TXDT")

    with open(os.path.join(gfx_dir, "ui_jpfl.json"), "r", encoding="utf-8") as f:
        ui_jpfl = json.load(f)
    for e in ui_jpfl:
        add(int(e["fid"]), "JPFL")

    return expected


def verify_original_iso(iso_path: str, entries: Optional[dict] = None, check_full_iso_sha: bool = True) -> dict:
    check(os.path.exists(iso_path), f"Missing original ISO: {iso_path}", FileNotFoundError)
    iso_size = os.path.getsize(iso_path)
    check(iso_size == ORIG_ISO_SIZE, f"Original ISO size mismatch: {iso_size} != {ORIG_ISO_SIZE}", ValueError)
    if entries is None:
        entries = get_iso_entries(iso_path)
    sys_cnf = read_iso_file(iso_path, "/SYSTEM.CNF;1", entries).decode("ascii", "replace")
    check(f"{ORIG_DISC_SERIAL};1" in sys_cnf, f"Unexpected disc serial in SYSTEM.CNF:\n{sys_cnf}", ValueError)
    check(f"VER ={ORIG_DISC_VER}" in sys_cnf or f"VER={ORIG_DISC_VER}" in sys_cnf, f"Unexpected disc version in SYSTEM.CNF:\n{sys_cnf}", ValueError)
    elf_bytes = read_iso_file(iso_path, f"/{ORIG_DISC_SERIAL};1", entries)
    elf_sha = sha256_bytes(elf_bytes)
    check(len(elf_bytes) == ELF_EXPECTED_SIZE, f"Original ELF size mismatch: {len(elf_bytes)} != {ELF_EXPECTED_SIZE}", ValueError)
    check(elf_sha == ORIG_ELF_SHA256, f"Original ELF SHA-256 mismatch: {elf_sha} != {ORIG_ELF_SHA256}", ValueError)
    pb_bytes = read_iso_file(iso_path, "/PROJECT.BIN;1", entries)
    pb_sha = sha256_bytes(pb_bytes)
    check(len(pb_bytes) == ORIG_PBIN_SIZE, f"Original PROJECT.BIN size mismatch: {len(pb_bytes)} != {ORIG_PBIN_SIZE}", ValueError)
    check(pb_sha == ORIG_PBIN_SHA256, f"Original PROJECT.BIN SHA-256 mismatch: {pb_sha} != {ORIG_PBIN_SHA256}", ValueError)
    iso_sha = None
    if check_full_iso_sha:
        iso_sha = sha256_file(iso_path)
        check(iso_sha == ORIG_ISO_SHA256, f"Original ISO SHA-256 mismatch: {iso_sha} != {ORIG_ISO_SHA256}", ValueError)
    return {
        "iso_path": iso_path,
        "iso_size": iso_size,
        "iso_sha256": iso_sha,
        "iso_sha256_verified": bool(check_full_iso_sha),
        "disc_serial": ORIG_DISC_SERIAL,
        "disc_version": ORIG_DISC_VER,
        "elf_size": len(elf_bytes),
        "elf_sha256": elf_sha,
        "project_bin_size": len(pb_bytes),
        "project_bin_sha256": pb_sha,
    }


def get_iso_entries(iso_path: str) -> Dict[str, dict]:
    """Return mapping of uppercase ISO path (e.g. '/SLPM_656.80;1') -> entry dict."""
    entries: Dict[str, dict] = {}
    with open(iso_path, "rb") as f:
        f.seek(16 * SECTOR_SIZE)
        pvd = f.read(SECTOR_SIZE)
        if pvd[1:6] != b"CD001":
            raise ValueError(f"Invalid ISO9660 PVD signature: {pvd[1:6]!r}")
        vol_space = struct.unpack_from("<I", pvd, 80)[0]
        root_rec = pvd[156:190]
        root_lba = struct.unpack_from("<I", root_rec, 2)[0]
        root_len = struct.unpack_from("<I", root_rec, 10)[0]

        def walk(lba: int, size: int, path: str) -> None:
            f.seek(lba * SECTOR_SIZE)
            data = f.read(size)
            pos = 0
            while pos < len(data):
                rec_len = data[pos]
                if rec_len == 0:
                    pos = ((pos // SECTOR_SIZE) + 1) * SECTOR_SIZE
                    continue
                rec = data[pos:pos + rec_len]
                dir_lba = lba + (pos // SECTOR_SIZE)
                dir_off = pos % SECTOR_SIZE
                pos += rec_len
                flba = struct.unpack_from("<I", rec, 2)[0]
                fsize = struct.unpack_from("<I", rec, 10)[0]
                flags = rec[25]
                nlen = rec[32]
                name = rec[33:33 + nlen].decode("ascii", "replace")
                if name in ("\x00", "\x01"):
                    continue
                is_dir = bool(flags & 2)
                full = path + name
                entries[full] = {
                    "path": full,
                    "lba": flba,
                    "size": fsize,
                    "is_dir": is_dir,
                    "dir_lba": dir_lba,
                    "dir_off": dir_off,
                    "rec_len": rec_len,
                }
                if is_dir:
                    walk(flba, fsize, full + "/")

        entries["/"] = {
            "path": "/",
            "lba": root_lba,
            "size": root_len,
            "is_dir": True,
            "dir_lba": 16,
            "dir_off": 156,
            "rec_len": 34,
        }
        walk(root_lba, root_len, "/")
        entries["__pvd__"] = {"vol_space_sectors": vol_space, "root_lba": root_lba, "root_len": root_len}
    return entries


def read_iso_file(iso_path: str, entry_path: str, entries: Optional[Dict[str, dict]] = None) -> bytes:
    if entries is None:
        entries = get_iso_entries(iso_path)
    e = entries[entry_path]
    with open(iso_path, "rb") as f:
        f.seek(e["lba"] * SECTOR_SIZE)
        return f.read(e["size"])


def load_glyph_tables(elf: bytes) -> dict:
    """Load exact ASCII, Shift-JIS<->glyph, and VWF tables from SLPM_656.80."""
    ascii_to_glyph: Dict[str, int] = {}
    glyph_to_ascii: Dict[int, str] = {}
    ascii_off = v2f(ASCII_TABLE_VADDR)
    for c in range(0x20, 0x7F):
        g = struct.unpack_from("<H", elf, ascii_off + (c - 0x20) * 2)[0]
        ch = chr(c)
        ascii_to_glyph[ch] = g
        if g not in glyph_to_ascii:
            glyph_to_ascii[g] = ch

    glyph_to_sjis: Dict[int, str] = {}
    sjis_to_glyph: Dict[str, int] = {}
    all_sjis_pairs: Dict[int, Tuple[int, int, str]] = {}

    def load_sjis_range(tbl_vaddr: int, b0_start: int, count: int) -> None:
        tbl_off = v2f(tbl_vaddr)
        for i in range(count):
            b0 = b0_start + i
            ptr = struct.unpack_from("<I", elf, tbl_off + i * 4)[0]
            if ptr == 0 or ptr >= 0x004E9F80:
                continue
            sub_off = v2f(ptr)
            for b1 in range(0x40, 0xFD):
                if b1 == 0x7F:
                    continue
                g = struct.unpack_from("<H", elf, sub_off + (b1 - 0x40) * 2)[0]
                if g != 0 or (b0 == 0x81 and b1 == 0x40):
                    try:
                        ch = bytes([b0, b1]).decode("cp932")
                    except Exception:
                        continue
                    if g not in glyph_to_sjis:
                        glyph_to_sjis[g] = ch
                        all_sjis_pairs[g] = (b0, b1, ch)
                    if ch not in sjis_to_glyph:
                        sjis_to_glyph[ch] = g

    load_sjis_range(SJIS_TBL_81_VADDR, 0x81, 31)
    load_sjis_range(SJIS_TBL_E0_VADDR, 0xE0, 16)

    vwf_off = v2f(VWF_TABLE_VADDR)
    max_g = max(max(glyph_to_sjis.keys()), max(ascii_to_glyph.values()))
    vwf: List[Tuple[int, int]] = []
    for g in range(max_g + 16):
        lb = elf[vwf_off + g * 2]
        w = elf[vwf_off + g * 2 + 1]
        vwf.append((lb, w))

    return {
        "ascii_to_glyph": ascii_to_glyph,
        "glyph_to_ascii": glyph_to_ascii,
        "glyph_to_sjis": glyph_to_sjis,
        "sjis_to_glyph": sjis_to_glyph,
        "vwf": vwf,
    }


def decode_glyphs(glyphs: Tuple[int, ...], tables: dict) -> str:
    """Losslessly decode KSTS/ELF u16 glyph stream (excluding terminator 0x7FFF)."""
    g2s = tables["glyph_to_sjis"]
    out: List[str] = []
    i = 0
    n = len(glyphs)
    while i < n:
        g = glyphs[i]
        i += 1
        if g == GLYPH_TERM:
            break
        elif g == GLYPH_NEWLINE:
            out.append("\n")
        elif g == GLYPH_COLOR and i < n:
            col = glyphs[i]
            i += 1
            out.append(f"$C:{col:04X}")
        elif g == GLYPH_HALF_ON:
            out.append("$H")
        elif g == GLYPH_HALF_OFF:
            out.append("$h")
        elif g in g2s:
            ch = g2s[g]
            if ch == "$":
                out.append("$$")
            else:
                out.append(ch)
        else:
            out.append(f"<G:{g:04X}>")
    return "".join(out)


# Punctuation & Unicode -> game-supported character sanitization
UNICODE_REPLACEMENTS = {
    "\u2018": "'",   # ‘
    "\u2019": "'",   # ’
    "\u201a": ",",   # ‚
    "\u201b": "'",   # ‛
    "\u201c": '"',   # “
    "\u201d": '"',   # ”
    "\u201e": '"',   # „
    "\u201f": '"',   # ‟
    "\u2013": "-",   # –
    "\u2014": "-",   # —
    "\u2015": "-",   # ―
    "\u2212": "-",   # −
    "\u2026": "...", # …
    "\u2025": "..",  # ‥
    "\u00a0": " ",   # NBSP
    "\u3000": " ",   # fullwidth space
    "\u200b": "",    # zero-width space
    "\ufeff": "",    # BOM
    "\u00e9": "e",   # é
    "\u00e8": "e",   # è
    "\u00ea": "e",   # ê
    "\u00e0": "a",   # à
    "\u00e1": "a",   # á
    "\u00e2": "a",   # â
    "\u00e4": "a",   # ä
    "\u00f4": "o",   # ô
    "\u00f3": "o",   # ó
    "\u00f6": "o",   # ö
    "\u00fc": "u",   # ü
    "\u00fb": "u",   # û
    "\u00fa": "u",   # ú
    "\u00ee": "i",   # î
    "\u00ef": "i",   # ï
    "\u00ed": "i",   # í
    "\u00e7": "c",   # ç
    "\u00f1": "n",   # ñ
    "\u00c9": "E",   # É
    "\u00c0": "A",   # À
    "\u00d6": "O",   # Ö
    "\u00dc": "U",   # Ü
    "\u00b7": "-",   # middle dot
    "\u2022": "-",   # bullet
    "\u00d7": "x",   # ×
    "\u300c": '"',   # 「
    "\u300d": '"',   # 」
    "\u300e": '"',   # 『
    "\u300f": '"',   # 』
    "\u3001": ",",   # 、
    "\u3002": ".",   # 。
    "\uff01": "!",   # ！
    "\uff1f": "?",   # ？
    "\uff08": "(",   # （
    "\uff09": ")",   # ）
    "\uff1a": ":",   # ：
    "\uff1b": ";",   # ；
    "\uff0c": ",",   # ，
    "\uff0e": ".",   # ．
    "\uff0f": "/",   # ／
    "\uff05": "%",   # ％
    "\uff0b": "+",   # ＋
    "\uff0d": "-",   # －
    "\uff1d": "=",   # ＝
    "\uff06": "&",   # ＆
    "\uff03": "#",   # ＃
    "\uff20": "@",   # ＠
    "\uff5e": "~",   # ～
    "\u301c": "~",   # 〜
    "\u30fb": " ",   # ・
    "\uff3b": "[",   # ［
    "\uff3d": "]",   # ］
    "\u3010": "[",   # 【
    "\u3011": "]",   # 】
    "\u2661": "*",   # ♡ -> * (or keep if in font)
    "\u2665": "*",   # ♥ -> *
    "\u2606": "☆",
    "\u2605": "★",
    "\u266a": "♪",
    "\u2190": "←",
    "\u2192": "→",
    "\u2191": "↑",
    "\u2193": "↓",
    "\u30fc": "-",   # ー
    "\uff10": "0", "\uff11": "1", "\uff12": "2", "\uff13": "3", "\uff14": "4",
    "\uff15": "5", "\uff16": "6", "\uff17": "7", "\uff18": "8", "\uff19": "9",
    "\u2032": "'",   # ′
    "\u2033": '"',   # ″
    "\uff02": '"',   # ＂
    "\uff07": "'",   # ＇
    "\u2027": ".",   # ‧
    "\u2002": " ", "\u2003": " ", "\u2009": " ",
}

# Fullwidth A-Z / a-z to ASCII
for _i in range(26):
    UNICODE_REPLACEMENTS[chr(0xFF21 + _i)] = chr(ord("A") + _i)
    UNICODE_REPLACEMENTS[chr(0xFF41 + _i)] = chr(ord("a") + _i)

_CTRL_TOKEN_RE = re.compile(r"(\$C:[0-9A-Fa-f]{4}|<G:[0-9A-Fa-f]{4}>|\$H|\$h|\$\$|\n)")


def sanitize_text(text: str, tables: dict, preserve_jp: bool = False) -> str:
    """Normalize unsupported Unicode characters to characters present in the game's font."""
    a2g = tables["ascii_to_glyph"]
    s2g = tables["sjis_to_glyph"]
    if preserve_jp:
        return text
    parts = _CTRL_TOKEN_RE.split(text)
    out = []
    for p in parts:
        if not p:
            continue
        if _CTRL_TOKEN_RE.fullmatch(p):
            out.append(p)
            continue
        buf = []
        for ch in p:
            if ch == "\r":
                continue
            if ch in UNICODE_REPLACEMENTS:
                rep = UNICODE_REPLACEMENTS[ch]
                # keep symbol only if in font, else ASCII fallback
                if rep and (rep[0] in a2g or rep[0] in s2g):
                    buf.append(rep)
                elif ch == "☆" or ch == "★":
                    buf.append("*")
                elif ch == "♪":
                    buf.append("")
                elif rep:
                    buf.append(rep)
            elif ch in a2g:
                buf.append(ch)
            elif ch in ("☆", "★", "♪", "○", "●", "◎", "△", "▲", "▽", "▼", "□", "■", "◇", "◆", "※", "→", "←", "↑", "↓", "×", "÷", "°", "℃", "♂", "♀"):
                if ch in s2g:
                    buf.append(ch)
            elif ch in s2g and (0x20 <= ord(ch) <= 0x7E):
                buf.append(ch)
            else:
                # Try ASCII normalization for unexpected accented chars or drop unknown
                import unicodedata
                nf = unicodedata.normalize("NFKD", ch)
                ascii_only = "".join(c for c in nf if 0x20 <= ord(c) <= 0x7E)
                if ascii_only:
                    buf.append(ascii_only)
                elif ch in s2g:
                    # As last resort, keep if in font (e.g. symbols)
                    buf.append(ch)
                # else drop
        # Escape bare '$' that aren't part of $H/$h/$$
        seg = "".join(buf)
        seg = seg.replace("$", "$$")
        out.append(seg)
    return "".join(out)


def encode_text_to_glyphs(text: str, tables: dict, prefer_ascii: bool = True, add_term: bool = True) -> List[int]:
    """Encode string (with \\n, $H, $h, $$, <G:XXXX>) into u16 glyph list."""
    a2g = tables["ascii_to_glyph"]
    s2g = tables["sjis_to_glyph"]
    glyphs: List[int] = []
    i = 0
    n = len(text)
    while i < n:
        ch = text[i]
        if ch == "\n":
            glyphs.append(GLYPH_NEWLINE)
            i += 1
            continue
        if ch == "$" and i + 1 < n:
            nxt = text[i + 1]
            if nxt == "H":
                glyphs.append(GLYPH_HALF_ON)
                i += 2
                continue
            elif nxt == "h":
                glyphs.append(GLYPH_HALF_OFF)
                i += 2
                continue
            elif nxt == "$":
                glyphs.append(a2g["$"])
                i += 2
                continue
            elif nxt == "C" and i + 7 <= n and text[i + 2] == ":":
                col_s = text[i + 3:i + 7]
                glyphs.append(GLYPH_COLOR)
                glyphs.append(int(col_s, 16))
                i += 7
                continue
        if ch == "<" and text[i:i + 3] == "<G:" and i + 8 <= n and text[i + 7] == ">":
            hex_s = text[i + 3:i + 7]
            try:
                glyphs.append(int(hex_s, 16))
                i += 8
                continue
            except ValueError:
                pass
        if prefer_ascii and ch in a2g:
            glyphs.append(a2g[ch])
        elif ch in s2g:
            glyphs.append(s2g[ch])
        elif ch in a2g:
            glyphs.append(a2g[ch])
        else:
            raise ValueError(f"Unencodable character {ch!r} (U+{ord(ch):04X}) in text: {text!r}")
        i += 1
    if add_term:
        glyphs.append(GLYPH_TERM)
    return glyphs


def encode_elf_bytes(text: str, tables: dict) -> bytes:
    """Encode English/symbol string to null-free bytes suitable for SLPM_656.80."""
    # SLPM_656.80's 0x00305640 reads 0x20..0x7E (ASCII), 0x0A (\n), $H, $h, $$, and cp932 2-byte chars
    out = bytearray()
    i = 0
    n = len(text)
    while i < n:
        ch = text[i]
        if ch == "\n":
            out.append(0x0A)
            i += 1
        elif ch == "$" and i + 1 < n and text[i + 1] in ("H", "h", "$"):
            out.extend(text[i:i + 2].encode("ascii"))
            i += 2
        elif 0x20 <= ord(ch) <= 0x7E:
            if ch == "$":
                raise ValueError(f"Unescaped '$' in ELF text: {text!r}")
            out.append(ord(ch))
            i += 1
        else:
            b = ch.encode("cp932")
            if len(b) == 2 and (0x81 <= b[0] <= 0x9F or 0xE0 <= b[0] <= 0xEF):
                out.extend(b)
            else:
                raise ValueError(f"Unsupported ELF char {ch!r} (U+{ord(ch):04X}) in text: {text!r}")
            i += 1
    return bytes(out)


def glyph_advance(g: int, vwf: List[Tuple[int, int]], space_w: int = EN_SPACE_ADVANCE_PX, track: int = VWF_TRACK_PX) -> int:
    if g == SPACE_GLYPH:
        return space_w
    if g >= 0x7000 or g >= len(vwf):
        return 0
    # True PS2 VWF net advance: 0x00309A04 subtracts lb before drawing, 0x00309AE4 adds (w+lb), then +track
    return vwf[g][1] + track


def _glyph_list_px(gs: List[int], vwf: List[Tuple[int, int]], space_w: int, track: int) -> int:
    total = 0
    i = 0
    n = len(gs)
    while i < n:
        g = gs[i]
        if g == GLYPH_COLOR:
            i += 2
            continue
        total += glyph_advance(g, vwf, space_w=space_w, track=track)
        i += 1
    return total


def measure_vwf(text: str, tables: dict, space_w: int = EN_SPACE_ADVANCE_PX, track: int = VWF_TRACK_PX) -> int:
    """Measure pixel width of a single line (no newlines)."""
    vwf = tables["vwf"]
    gs = encode_text_to_glyphs(text, tables, prefer_ascii=True, add_term=False)
    return _glyph_list_px(gs, vwf, space_w=space_w, track=track)


def measure_max_line_px(text: str, tables: dict, space_w: int = EN_SPACE_ADVANCE_PX, track: int = VWF_TRACK_PX) -> int:
    if not text:
        return 0
    return max(measure_vwf(line, tables, space_w=space_w, track=track) for line in text.split("\n"))


def wrap_vwf(
    text: str,
    tables: dict,
    max_px: int = 375,
    max_lines: Optional[int] = None,
    space_w: int = EN_SPACE_ADVANCE_PX,
    track: int = VWF_TRACK_PX,
) -> str:
    """Word-wrap text using exact VWF pixel widths."""
    paragraphs = text.split("\n")
    wrapped_lines: List[str] = []
    vwf = tables["vwf"]
    space_px = space_w

    for para in paragraphs:
        if not para.strip():
            wrapped_lines.append("")
            continue
        words = para.split(" ")
        cur_line = ""
        cur_px = 0
        for w in words:
            if not w:
                continue
            w_gs = encode_text_to_glyphs(w, tables, prefer_ascii=True, add_term=False)
            w_px = _glyph_list_px(w_gs, vwf, space_w=space_w, track=track)
            if not cur_line:
                cur_line = w
                cur_px = w_px
            elif cur_px + space_px + w_px <= max_px:
                cur_line += " " + w
                cur_px += space_px + w_px
            else:
                wrapped_lines.append(cur_line)
                cur_line = w
                cur_px = w_px
        if cur_line:
            wrapped_lines.append(cur_line)

    # If max_lines is enforced and we exceeded slightly, do not drop text; caller logs it.
    return "\n".join(wrapped_lines)


def parse_project_bin(pb_path_or_bytes) -> dict:
    """Parse PROJECT.BIN header, 2742 records, and physical order table (2679 pairs)."""
    if isinstance(pb_path_or_bytes, (bytes, bytearray)):
        buf = pb_path_or_bytes
        hdr = buf[:PB_HDR_SIZE]
        ptr_tbl = buf[PB_PTR_TBL_OFF:PB_REC_TBL_OFF]
        rec_tbl = buf[PB_REC_TBL_OFF:PB_REC_TBL_END]
        order_tbl = buf[PB_ORDER_TBL_OFF:PB_ORDER_TBL_END]
    else:
        with open(pb_path_or_bytes, "rb") as f:
            hdr = f.read(PB_HDR_SIZE)
            ptr_tbl = f.read(PB_REC_TBL_OFF - PB_PTR_TBL_OFF)
            rec_tbl = f.read(PB_REC_TBL_END - PB_REC_TBL_OFF)
            order_tbl = f.read(PB_ORDER_TBL_END - PB_ORDER_TBL_OFF)

    hdr_u32 = list(struct.unpack("<16I", hdr[:64]))
    n_recs = hdr_u32[3] + 1  # 2742
    recs = [list(struct.unpack_from("<7I", rec_tbl, i * PB_REC_SIZE)) for i in range(n_recs)]
    n_order = struct.unpack_from("<I", order_tbl, 0)[0]
    order_pairs = [list(struct.unpack_from("<II", order_tbl, 8 + i * 8)) for i in range(n_order)]
    return {
        "hdr": hdr,
        "hdr_u32": hdr_u32,
        "ptr_tbl": ptr_tbl,
        "rec_tbl": rec_tbl,
        "order_tbl": order_tbl,
        "n_recs": n_recs,
        "recs": recs,
        "n_order": n_order,
        "order_pairs": order_pairs,
    }


def parse_ksts(data: bytes) -> dict:
    """Parse KSTS script container (supports both 9-offset and 8-offset formats)."""
    if data[:4] != b"KSTS":
        raise ValueError(f"Not a KSTS file: {data[:4]!r}")
    w0, w1, w2 = struct.unpack_from("<III", data, 0)
    offs: List[int] = []
    pos = 12
    while pos + 4 <= len(data):
        v = struct.unpack_from("<I", data, pos)[0]
        if v & 0x80000000:
            offs.append(v & 0x7FFFFFFF)
            pos += 4
        else:
            break
    n_offs = len(offs)
    if n_offs not in (8, 9):
        raise ValueError(f"Unexpected KSTS offset count: {n_offs}")

    # Header bytes between offset table and offs[0] (usually empty)
    hdr_extra = data[pos:offs[0]]
    pre_text = data[offs[0]:offs[5]]  # includes sec 0..1 and bytecode offs[2]..offs[5]

    # Parse text pool offs[5]..offs[6]
    tstart, tend = offs[5], offs[6]
    lines: List[Tuple[int, Tuple[int, ...]]] = []  # (orig_rel_off, glyphs_incl_term)
    tp = tstart
    while tp + 2 <= tend:
        ln = struct.unpack_from("<H", data, tp)[0]
        if ln == 0 or tp + 2 + ln * 2 > tend:
            break
        gs = struct.unpack_from(f"<{ln}H", data, tp + 2)
        if gs[-1] != GLYPH_TERM:
            raise ValueError(f"KSTS line at 0x{tp:X} missing 0x7FFF terminator")
        lines.append((tp - tstart, gs))
        tp += 2 + ln * 2
    text_pad = data[tp:tend]  # 0 or 2 padding bytes

    # Section 6..7 (copied verbatim)
    sec67 = data[offs[6]:offs[7]]

    # Section 7 (12-byte recs for n_offs==9, 8-byte recs for n_offs==8)
    s7_end = offs[8] if n_offs == 9 else len(data)
    sec7 = data[offs[7]:s7_end]
    rec_sz = 12 if n_offs == 9 else 8

    # Trailing section 8..EOF (lipsync data for n_offs==9)
    sec8_tail = data[offs[8]:] if n_offs == 9 else b""

    # Walk KSTS sec[4] VM bytecode for all 0x03xxxxxx operands referencing sec[5] lines
    valid_offs = {o for o, _ in lines}
    s4_rel = offs[4] - offs[0]
    bc_refs = [s4_rel + rel for rel in walk_ksts_sec4_sec5_refs(data[offs[4]:offs[5]], valid_offs)]

    return {
        "w0": w0,
        "w1": w1,
        "w2": w2,
        "offs": offs,
        "n_offs": n_offs,
        "hdr_extra": hdr_extra,
        "pre_text": pre_text,
        "lines": lines,
        "text_pad": text_pad,
        "sec67": sec67,
        "sec7": sec7,
        "rec_sz": rec_sz,
        "sec8_tail": sec8_tail,
        "bc_refs": bc_refs,
    }


def parse_ksts_sec1(sec1_bytes: bytes) -> List[Tuple[int, int, object]]:
    """Parse typed KSTS constant pool (sec[0] or sec[1]).

    Returns list of (rel_off, entry_type, payload), where payload is u32 for types 0/1/2
    and tuple of u16 glyphs (ending in GLYPH_TERM) for type 3.
    """
    entries: List[Tuple[int, int, object]] = []
    pos = 0
    total = len(sec1_bytes)
    while pos < total:
        check(pos + 6 <= total, f"Truncated KSTS sec[1] header at +0x{pos:X}", ValueError)
        t = struct.unpack_from("<I", sec1_bytes, pos)[0]
        if t in (0, 1, 2):
            check(pos + 8 <= total, f"Truncated KSTS sec[1] scalar entry at +0x{pos:X}", ValueError)
            val = struct.unpack_from("<I", sec1_bytes, pos + 4)[0]
            entries.append((pos, t, val))
            pos += 8
        elif t == 3:
            ln = struct.unpack_from("<H", sec1_bytes, pos + 4)[0]
            blen = 6 + ln * 2 + (2 if (6 + ln * 2) % 4 else 0)
            check(ln >= 1 and pos + blen <= total, f"Truncated/empty KSTS sec[1] string at +0x{pos:X} (ln={ln})", ValueError)
            gs = struct.unpack_from(f"<{ln}H", sec1_bytes, pos + 6)
            check(gs[-1] == GLYPH_TERM, f"KSTS sec[1] string at +0x{pos:X} missing 0x7FFF terminator", ValueError)
            entries.append((pos, 3, gs))
            pos += blen
        else:
            raise ValueError(f"Unknown KSTS sec[1] entry type {t} at +0x{pos:X}")
    check(pos == total, f"KSTS sec[1] walk ended at +0x{pos:X} != +0x{total:X}", ValueError)
    return entries


def walk_ksts_sec4_sec1_refs(sec4: bytes, valid_sec1_offs: set) -> List[int]:
    """Walk KSTS sec[4] VM bytecode and return byte offsets of all 0x01xxxxxx sec[1] refs."""
    refs: List[int] = []
    bp = 0
    total = len(sec4)
    while bp < total:
        check(bp + 4 <= total, f"Truncated KSTS VM opcode at bc+0x{bp:X}", ValueError)
        ins = struct.unpack_from("<I", sec4, bp)[0]
        op = ins & 0xFFFF
        hi = (ins >> 24) & 0xFF
        check(op < 39, f"Unexpected KSTS VM opcode 0x{op:X} at bc+0x{bp:X}", ValueError)
        argc = 0 if op == 0x17 else (1 if op == 0x18 else (2 if op == 0x0A else hi))
        check(bp + 4 * (1 + argc) <= total, f"Truncated KSTS VM instruction at bc+0x{bp:X}", ValueError)
        for k in range(argc):
            arg_off = bp + 4 * (k + 1)
            arg = struct.unpack_from("<I", sec4, arg_off)[0]
            if (arg >> 24) == 0x01:
                target = arg & 0x00FFFFFF
                check(target in valid_sec1_offs, f"KSTS sec[4] 0x01 ref 0x{target:X} not in sec[1]", ValueError)
                refs.append(arg_off)
        bp += 4 * (1 + argc)
    check(bp == total, f"KSTS sec[4] walk ended at +0x{bp:X} != +0x{total:X}", ValueError)
    return refs


def walk_ksts_sec4_sec5_refs(sec4: bytes, valid_sec5_offs: set) -> List[int]:
    """Walk KSTS sec[4] VM bytecode and return byte offsets of all 0x03xxxxxx sec[5] refs."""
    refs: List[int] = []
    bp = 0
    total = len(sec4)
    while bp < total:
        check(bp + 4 <= total, f"Truncated KSTS VM opcode at bc+0x{bp:X}", ValueError)
        ins = struct.unpack_from("<I", sec4, bp)[0]
        op = ins & 0xFFFF
        hi = (ins >> 24) & 0xFF
        check(op < 39, f"Unexpected KSTS VM opcode 0x{op:X} at bc+0x{bp:X}", ValueError)
        argc = 0 if op == 0x17 else (1 if op == 0x18 else (2 if op == 0x0A else hi))
        check(bp + 4 * (1 + argc) <= total, f"Truncated KSTS VM instruction at bc+0x{bp:X}", ValueError)
        for k in range(argc):
            arg_off = bp + 4 * (k + 1)
            arg = struct.unpack_from("<I", sec4, arg_off)[0]
            if (arg >> 24) == 0x03:
                target = arg & 0x00FFFFFF
                check(target in valid_sec5_offs, f"KSTS sec[4] 0x03 ref 0x{target:X} not in sec[5]", ValueError)
                refs.append(arg_off)
        bp += 4 * (1 + argc)
    check(bp == total, f"KSTS sec[4] walk ended at +0x{bp:X} != +0x{total:X}", ValueError)
    return refs


def walk_ksts_sec6_sec1_refs(sec6: bytes, valid_sec1_offs: set) -> List[int]:
    """Walk KSTS sec[6] choice blocks and return byte offsets of all 0x01xxxxxx sec[1] refs."""
    refs: List[int] = []
    p6 = 0
    total = len(sec6)
    while p6 < total:
        check(p6 + 4 <= total, "Truncated KSTS sec[6] block header", ValueError)
        cnt = struct.unpack_from("<I", sec6, p6)[0]
        check(p6 + 4 + cnt * 12 <= total, f"Truncated KSTS sec[6] choice block (cnt={cnt})", ValueError)
        for k in range(cnt):
            for foff in (p6 + 4 + k * 12, p6 + 8 + k * 12):
                w = struct.unpack_from("<I", sec6, foff)[0]
                if (w >> 24) == 0x01:
                    target = w & 0x00FFFFFF
                    check(target in valid_sec1_offs, f"KSTS sec[6] 0x01 ref 0x{target:X} not in sec[1]", ValueError)
                    refs.append(foff)
        p6 += 4 + cnt * 12
    check(p6 == total, f"KSTS sec[6] walk ended at +0x{p6:X} != +0x{total:X}", ValueError)
    return refs


def rebuild_ksts(
    parsed: dict,
    new_glyph_lines: List[Tuple[int, ...]],
    preserve_pad: Optional[bytes] = None,
    new_sec1_strings: Optional[Dict[int, Tuple[int, ...]]] = None,
) -> bytes:
    """Rebuild KSTS binary with replacement glyph sequences (each ending with 0x7FFF).

    new_glyph_lines corresponds 1-to-1 with parsed['lines'].
    When new_sec1_strings is provided, maps orig sec[1] rel_off -> replacement u16 glyph tuple
    and remaps all 0x01xxxxxx references in sec[4] and sec[6] plus header offsets.
    """
    lines = parsed["lines"]
    if len(new_glyph_lines) != len(lines):
        raise ValueError(f"Line count mismatch: got {len(new_glyph_lines)}, expected {len(lines)}")

    offs = parsed["offs"]
    n_offs = parsed["n_offs"]
    rec_sz = parsed["rec_sz"]

    # Build new text pool and offset map
    new_text = bytearray()
    off_map: Dict[int, int] = {}
    for (orig_rel_off, _), gs in zip(lines, new_glyph_lines):
        if not gs or gs[-1] != GLYPH_TERM:
            gs = tuple(gs) + (GLYPH_TERM,)
        off_map[orig_rel_off] = len(new_text)
        new_text.extend(struct.pack("<H", len(gs)))
        new_text.extend(struct.pack(f"<{len(gs)}H", *gs))

    # 4-byte align text pool end
    if preserve_pad is not None:
        new_text.extend(preserve_pad)
    else:
        rem = len(new_text) % 4
        if rem != 0:
            new_text.extend(b"\x00" * (4 - rem))

    old_text_len = offs[6] - offs[5]
    delta5 = len(new_text) - old_text_len

    # Remap bytecode 0x03xxxxxx operands first (relative to offs[0])
    pre_text = bytearray(parsed["pre_text"])
    for rel_bp in parsed["bc_refs"]:
        old_w = struct.unpack_from("<I", pre_text, rel_bp)[0]
        old_off = old_w & 0x00FFFFFF
        new_off = off_map[old_off]
        if new_off > 0x00FFFFFF:
            raise ValueError(f"KSTS text pool offset overflow: 0x{new_off:X}")
        struct.pack_into("<I", pre_text, rel_bp, 0x03000000 | new_off)

    # Remap Section 7 text offsets
    sec7 = bytearray(parsed["sec7"])
    pos = 0
    while pos + rec_sz <= len(sec7):
        a, b = struct.unpack_from("<II", sec7, pos)
        if a == 0xFFFFFFFF and b == 0xFFFFFFFF:
            break
        if b not in off_map:
            raise ValueError(f"Section 7 references unknown text offset 0x{b:X}")
        struct.pack_into("<I", sec7, pos + 4, off_map[b])
        pos += rec_sz

    if new_sec1_strings is None:
        new_offs = list(offs)
        for i in range(6, n_offs):
            new_offs[i] = offs[i] + delta5
        hdr = bytearray()
        hdr.extend(struct.pack("<III", parsed["w0"], parsed["w1"], parsed["w2"]))
        for o in new_offs:
            hdr.extend(struct.pack("<I", o | 0x80000000))
        hdr.extend(parsed["hdr_extra"])
        return bytes(hdr) + bytes(pre_text) + bytes(new_text) + parsed["sec67"] + bytes(sec7) + parsed["sec8_tail"]

    # Slice pre_text into sec[0], sec[1], sec[2..3], sec[4]
    s1_rel = offs[1] - offs[0]
    s2_rel = offs[2] - offs[0]
    s4_rel = offs[4] - offs[0]
    sec0 = bytes(pre_text[0:s1_rel])
    orig_sec1 = bytes(pre_text[s1_rel:s2_rel])
    sec23 = bytes(pre_text[s2_rel:s4_rel])
    sec4 = bytearray(pre_text[s4_rel:])

    sec1_entries = parse_ksts_sec1(orig_sec1)
    str_offs = {rel for rel, t, _ in sec1_entries if t == 3}
    bad_keys = sorted(set(new_sec1_strings) - str_offs)
    check(not bad_keys, f"new_sec1_strings keys not type-3 entries in sec[1]: {[hex(k) for k in bad_keys[:5]]}", ValueError)

    new_sec1 = bytearray()
    sec1_off_map: Dict[int, int] = {}
    for orig_rel, t, payload in sec1_entries:
        new_rel = len(new_sec1)
        if new_rel > 0x00FFFFFF:
            raise ValueError(f"KSTS sec[1] offset overflow: 0x{new_rel:X}")
        sec1_off_map[orig_rel] = new_rel
        if t in (0, 1, 2):
            new_sec1.extend(struct.pack("<II", t, payload))
        else:
            gs = new_sec1_strings.get(orig_rel, payload)
            if not gs or gs[-1] != GLYPH_TERM:
                gs = tuple(gs) + (GLYPH_TERM,)
            new_sec1.extend(struct.pack("<IH", 3, len(gs)))
            new_sec1.extend(struct.pack(f"<{len(gs)}H", *gs))
            if len(new_sec1) % 4 != 0:
                new_sec1.extend(b"\xff\x7f")

    valid_sec1_offs = set(sec1_off_map)
    for arg_off in walk_ksts_sec4_sec1_refs(bytes(sec4), valid_sec1_offs):
        old_w = struct.unpack_from("<I", sec4, arg_off)[0]
        old_off = old_w & 0x00FFFFFF
        struct.pack_into("<I", sec4, arg_off, 0x01000000 | sec1_off_map[old_off])

    sec6 = bytearray(parsed["sec67"])
    for foff in walk_ksts_sec6_sec1_refs(bytes(sec6), valid_sec1_offs):
        old_w = struct.unpack_from("<I", sec6, foff)[0]
        old_off = old_w & 0x00FFFFFF
        struct.pack_into("<I", sec6, foff, 0x01000000 | sec1_off_map[old_off])

    delta1 = len(new_sec1) - len(orig_sec1)
    new_offs = list(offs)
    for i in range(2, 6):
        new_offs[i] = offs[i] + delta1
    for i in range(6, n_offs):
        new_offs[i] = offs[i] + delta1 + delta5

    hdr = bytearray()
    hdr.extend(struct.pack("<III", parsed["w0"], parsed["w1"], parsed["w2"]))
    for o in new_offs:
        hdr.extend(struct.pack("<I", o | 0x80000000))
    hdr.extend(parsed["hdr_extra"])

    return bytes(hdr) + sec0 + bytes(new_sec1) + sec23 + bytes(sec4) + bytes(new_text) + bytes(sec6) + bytes(sec7) + parsed["sec8_tail"]
