# Tennis no Oujisama - Saikyou Team o Kessei seyo! (EN Translation)

English translation and visual/animation polish for the PS2 game *Tennis no Oujisama - Saikyou Team o Kessei seyo!* (`SLPM_656.80`, Japan, v2.01).

> **Note:** This project—including its reverse engineering, tooling, English translation, graphics rendering, and engine patches—was created with the help of AI, with human direction, review, and PCSX2 testing.

## Implemented Features
- **Text Translation (100% LLM-localized, zero Google Translate)**:
  - `1,214/1,214` `SLPM_656.80` Shift-JIS strings (natural English UI/labels/database entries; `ELF_0420` autosave screen and 4 intentional particle/suffix entries preserved)
  - `2,001/2,001` pointer-referenced `u16` ELF glyph strings relocated into repurposed `PH[1]` (`0x005C0000`, heap shifted to `0x00640000`)
  - `185/185` `KSTS` scripts (`24,917/24,917` unique dialogue lines, `0` MT artifacts like `Temee`/`da-ne`/`Thank you for your hard work`, `99.96%` fitting `<= 4` VWF rows)
- **Graphics Translation & UI Fixes**:
  - `1,197` rendered textures across `642 TXDT` + `42 JPFL` files
  - Leader Select, Options, and Status screen alignment fixes (`J2287[10]` row-aligned profile labels, all 6 `512x448` Status watermark panels, 3 rotated vertical side-tabs, and profile card copy fixes)
  - Original Konami title-screen `最強` flame mask CLUT bug fix (`0x7F -> 0x80` alpha entries in `J459[19]` and `J728[19]`)
- **Font Engine & Animation Patches**:
  - 9 MIPS font-engine patches (default VWF + drop shadow, `1 px` tracking, `21 px` row height, `EN_SPACE_WIDTH = 9`)
  - Runtime 60 FPS `JPFL` sub-frame interpolator (`tools/jpfl_interp_patch.py`): `1,584 B` MIPS R5900 code cave @ `0x00610000` + `32 KB` sprite table @ `0x00612000` with 13 hooks covering `Sprite`, `MovieClip`, and `Button` (`PlaceObject` + `BuildMat`)

## Supported Source Image
Place your unmodified Japan v2.01 ISO in the repo root (or pass `--orig-iso` / set `TENNIS_ORIG_ISO`). Both `tools/build_iso.py` and `tools/verify_iso.py` validate these exact identifiers before building:

- **Serial / Version**: `SLPM_656.80` / `2.01` (`NTSC`)
- **Original ISO Size**: `1,452,834,816` bytes (`709,392` sectors)
- **Original ISO SHA-256**: `1efc5d4188f0a2f52dd1c9f2e610fad375b46d58f9a5cbf65f56e94a29d3b556`
- **Original `SLPM_656.80` SHA-256**: `49a751642af579495a65279ab936ca92afaa8bc3cc3e76151eba44eee63d18ed`
- **Original `PROJECT.BIN` SHA-256**: `4eb0f8bb3651f873e50c3986afb0c12cc8ea8dd329ef8cc069b53e5300cd2791`

## Setup & Configuration
Requires **Python 3.9** (compatible with 3.9–3.10 for the pinned `Pillow==8.4.0` and `numpy==1.21.5` wheels; PCSX2-tested builds were produced with Python `3.9.9`, `Pillow==8.4.0`, and `numpy==1.21.5`, matching CI on `ubuntu-24.04` + Python `3.9`).

Install pinned Python dependencies (exact Pillow/NumPy versions ensure reproducible texture rendering):
```powershell
pip install -r requirements.txt
```

Paths, font fallback lists, and optional PCSX2 locations are configured in [`config.json`](config.json). No machine-specific paths are hardcoded; you can override locations via environment variables:
- `TENNIS_PROJECT_ROOT` — base directory containing source/output ISOs and `build/` (defaults to repo root)
- `TENNIS_ORIG_ISO` — path to original Japanese v2.01 ISO
- `TENNIS_EN_ISO` — output path for rebuilt English ISO
- `TENNIS_WORK_DIR` — scratch/report directory (defaults to `build/`)
- `TENNIS_FONT_DIR` — custom directory searched first for TTF fonts in `gfx_render.py`
- `PCSX2_EXE` / `PCSX2_HOME` — optional overrides for `tools/pcsx2_snap.py`

## 3-Stage Architecture

### Stage 1: Extraction & Translation (archived in `tools/legacy/`)
- All committed text and graphics JSONs under `translation/` are already generated; none of the scripts in `tools/legacy/` are needed to build or verify the ISO (see [`tools/legacy/README.md`](tools/legacy/README.md))
- `translation/jp_allowlist.json` — explicit allowlist of string IDs permitted to keep Japanese characters during strict validation
- `tools/gfx_render.py` — renders patched `TXDT` / `JPFL` textures atomically via `translation/gfx_patched.tmp/` (swapping in only after completion), reading data-driven strip overlays from `translation/gfx/ui_jpfl.json` and bar hints from `translation/gfx/ui_txdt.json`, and writes `_render_manifest.json` fingerprinting input JSONs, `tools/gfx_render.py` + `tools/gfx_codec.py`, font file SHA-256s, and Pillow/NumPy versions

### Stage 2: Reconstruction
- `tools/jpfl_interp_patch.py` — generates and self-tests the 60 FPS `JPFL` MIPS R5900 code cave & 13 hooks
- `tools/build_iso.py` — verifies original ISO identity, guards against overwriting the source ISO, checks that all expected graphics are present and up to date against `_render_manifest.json`, patches `SLPM_656.80` + `PROJECT.BIN`, writes generated relocation maps (`elf_reloc_map.json`, `elf_u16_reloc_map.json`) to `build/`, builds **transactionally** to `<output>.iso.tmp`, runs full structural verification on the temp image before atomic rename, and writes `build/build_manifest.json` (including renderer code hashes, resolved font hashes, and Pillow/NumPy versions)

### Stage 3: Verification & Release
- `tools/validate_translations.py` — standalone repo-only translation QA (no ISO needed); writes `build/translation_report.json` and exits nonzero on any missing, empty, format-mismatched, or non-allowlisted Japanese entries
- `tools/verify_iso.py` — verifies ISO9660 tree, UDF 1.02 CRCs/checksums, source hashes, ELF/PH[1] pointers & hooks, strict zero Japanese leftovers across ELF SJIS / `u16` / `KSTS`, all patched graphics, and SHA-256 identity of all untouched files
- `tools/test_pipeline.py` — offline synthetic unit tests for ELF SJIS relocation (8-byte slot cap, `data_ptrs`, shared `lui`), `parse_ksts`/`rebuild_ksts` (`0x03xxxxxx` bytecode ref heuristic, 8- and 9-offset formats), and `parse_project_bin`
- `tools/test_jpfl_interp.py` — offline MIPS R5900 emulator unit tests exercising the real assembled 60 FPS `JPFL` interpolator (step/lerp math, guards, linked-list walk, hash-collision probing, slot reuse/eviction, ABI preservation)
- `tools/run_tests.py` — single-command test runner invoking Stage 3 checks (GitHub Actions CI runs `validate_translations.py`, `jpfl_interp_patch.py --no-iso`, `gfx_codec.py --no-iso`, `test_pipeline.py`, `test_jpfl_interp.py`, and `run_tests.py` on every push/PR without requiring the ISO)
- `tools/make_xdelta.py` — builds (verifying the full source ISO SHA-256 by default) and zero-flag round-trip verifies an `xdelta3` release patch + `SHA256SUMS.txt`
- [`docs/PCSX2_TEST_REPORT.md`](docs/PCSX2_TEST_REPORT.md) — recorded PCSX2 gameplay and visual verification results

## Applying a Release Patch (`.xdelta`)
Use [Delta Patcher](https://github.com/marco-calautti/DeltaPatcher) or `xdelta3`:
```powershell
xdelta3 -d -s "Tennis no Oujisama - Saikyou Team o Kessei seyo! (Japan) (v2.01).iso" Tennis_no_Oujisama_Saikyou_Team_v2.01_EN_v0.2.xdelta "Tennis no Oujisama - Saikyou Team o Kessei seyo! (Japan) (v2.01) [EN].iso"
```

## Build & Verify
```powershell
# 1. Render graphics into translation/gfx_patched/ (required on a fresh checkout and after modifying translation/gfx/* or tools/gfx_render.py)
py tools\gfx_render.py
# Or with an explicit original ISO path:
py tools\gfx_render.py --orig-iso path\to\orig.iso

# 2. Transactional ISO build + built-in verification + build/build_manifest.json (+ build/elf*_reloc_map.json)
py tools\build_iso.py
# Or with explicit paths (output must differ from source):
py tools\build_iso.py --orig-iso path\to\orig.iso --en-iso path\to\out.iso

# 3. One-command validation suite (skipped stages are reported as SKIP; add --require-iso to enforce all ISO checks)
py tools\run_tests.py
py tools\run_tests.py --require-iso
```

The original ISO is never modified (`build_iso.py` rejects `--en-iso` if it resolves to the same file as `--orig-iso`). Generated relocation maps (`build/elf_reloc_map.json`, `build/elf_u16_reloc_map.json`), ISOs (`*.iso`, `*.iso.tmp`), release patches (`*.xdelta`), generated binaries (`translation/gfx_patched/`), and build reports/artifacts (`build/`) are excluded by `.gitignore`.
