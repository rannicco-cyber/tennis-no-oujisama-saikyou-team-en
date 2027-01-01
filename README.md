# Tennis no Oujisama - Saikyou Team o Kessei seyo! (EN Translation)

English translation and visual/animation polish for the PS2 game *Tennis no Oujisama - Saikyou Team o Kessei seyo!* (`SLPM_656.80`, Japan, v2.01).

> **Note:** This project—including its reverse engineering, tooling, English translation, graphics rendering, and engine patches—was created with the help of AI, with human direction, review, and PCSX2 testing.

## Implemented Features
- **Text Translation (100% LLM-localized, zero Google Translate)**:
  - `1,214/1,214` `SLPM_656.80` Shift-JIS strings (natural English UI/labels/database entries; `ELF_0420` autosave screen and 4 intentional particle/suffix entries preserved)
  - `2,041/2,041` pointer-referenced `u16` ELF glyph strings (including `40` Cinema/DVD movie titles and `55/55` Scout Menu bios) relocated into repurposed `PH[1]` (`0x005C0000`, heap shifted to `0x00640000`)
  - `185/185` `KSTS` scripts (`24,917/24,917` unique dialogue lines, all `<= 4` explicit `\n`-delimited lines and `<= 390 px` per-line VWF advance width per `translation/en_font_glyphs.json`, max `377 px`, plus `180` translated `sec[1]` dialogue choices; exact `sec[4]` VM bytecode walker verifies all `277` `0x03xxxxxx` line refs)
  - Canonical move/skill names unified across `translation/gfx/moves.json`, `translation/gfx/ui_jpfl.json`, and `translation/elf_u16_translations.json` (all `96` prior inconsistencies reconciled, enforced by CI)
- **Graphics Translation & UI Fixes**:
  - `1,200` rendered textures across `642 TXDT` + `43 JPFL` files
  - Leader Select, Options, Scout Menu, Bowling Result (`○ Next`), and Status screen alignment fixes (`J2287[10]` row-aligned profile labels, centered `TXDT_949` names, enlarged bold `TXDT_951` school labels shifted via `JPFL_790` matrix `0x1584C`, all 6 `512x448` Status watermark panels, 3 rotated vertical side-tabs, and profile card copy fixes)
  - Original Konami title-screen `最強` flame mask CLUT bug fix (`0x7F -> 0x80` alpha entries in `J459[19]` and `J728[19]`)
- **Font Engine & Animation Patches**:
  - 9 MIPS font-engine patches (default VWF + drop shadow, `1 px` tracking, `21 px` row height, `EN_SPACE_WIDTH = 9`)
  - Pre-rendered **Segoe UI Semibold** 94-glyph printable ASCII font (`0x0061A000..0x0061C000`, narrowed `-`, distinct `,` vs `.`)
  - 14-char save-compatible Name Entry expansion (`tools/name14_patch.py`) and `0.85×` Scout bio scaling helper
  - Runtime 60 FPS `JPFL` sub-frame interpolator (`tools/jpfl_interp_patch.py`): `1,584 B` MIPS R5900 code cave @ `0x00610000` + `32 KB` static sprite table @ `0x00612000` (`<= 8`-probe cap) with 13 hooks covering `Sprite`, `MovieClip`, and `Button` (`PlaceObject` + `BuildMat`)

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
- `tools/validate_translations.py` — standalone repo-only translation QA (no ISO needed); checks coverage, non-empty values, format-specifier parity, explicit `\n`-delimited KSTS line counts (`<= 4`), per-line VWF advance widths (`<= 390 px` using `translation/en_font_glyphs.json`; not a full in-game auto-wrap simulation), cross-source move-name consistency, and graphics JSON schemas; writes `build/translation_report.json` and exits nonzero on any failure
- `tools/verify_iso.py` — verifies ISO9660 tree, UDF 1.02 CRCs/checksums, source hashes, ELF/PH[1] pointers & hooks, strict zero Japanese leftovers across ELF SJIS / `u16` / `KSTS`, all patched graphics, and SHA-256 identity of all untouched files
- `tools/test_pipeline.py` — offline synthetic unit tests for ELF SJIS relocation (8-byte slot cap, `data_ptrs`, shared `lui`), `parse_ksts`/`rebuild_ksts` (exact `sec[4]` VM `0x03xxxxxx` walker, 8- and 9-offset formats, decoy rejection), and `parse_project_bin`
- `tools/test_jpfl_interp.py` — offline MIPS R5900 emulator unit tests exercising the real assembled 60 FPS `JPFL` interpolator (step/lerp math, guards, linked-list walk, hash-collision probing, slot reuse/eviction, ABI preservation)
- `tools/run_tests.py` — single-command test runner invoking all **6 offline CI checks** (`validate_translations.py`, `jpfl_interp_patch.py --no-iso`, `name14_patch.py --no-iso`, `gfx_codec.py --no-iso`, `test_pipeline.py`, `test_jpfl_interp.py`) unconditionally, plus the **2 ISO checks** (`jpfl_interp_patch.py`, `verify_iso.py`) when ISOs are present (pass `--offline` to skip ISO checks or `--require-iso` to enforce them)
- `tools/make_xdelta.py` — builds (verifying the full source ISO SHA-256 by default) and zero-flag round-trip verifies an `xdelta3` release patch + `SHA256SUMS.txt`
- [`docs/PCSX2_TEST_REPORT.md`](docs/PCSX2_TEST_REPORT.md) — PCSX2 gameplay/visual test report, static `PH[1]`/`.bss`/heap/probe safety audit, and cross-platform compatibility matrix (PCSX2, NetherSX2/ARMSX2, real PS2 + OPL)

## Applying a Release Patch (`.xdelta`)
Download the latest patch (`Tennis_no_Oujisama_Saikyou_Team_v2.01_EN_v0.5.1.xdelta`), `SHA256SUMS.txt`, and `build_manifest.json` directly from [GitHub Releases](https://github.com/rannicco-cyber/tennis-no-oujisama-saikyou-team-en/releases/latest).

Use [Delta Patcher](https://github.com/marco-calautti/DeltaPatcher) or `xdelta3`:
```powershell
xdelta3 -d -s "Tennis no Oujisama - Saikyou Team o Kessei seyo! (Japan) (v2.01).iso" Tennis_no_Oujisama_Saikyou_Team_v2.01_EN_v0.5.1.xdelta "Tennis no Oujisama - Saikyou Team o Kessei seyo! (Japan) (v2.01) [EN].iso"
```

## Docker (Deterministic Builds & Offline CI)
To avoid local Python 3.9 setup (pinned `Pillow==8.4.0` and `numpy==1.21.5`):
```powershell
docker build -t tennis-en .
# Run all 6 offline CI checks (translation, MIPS blobs, codec, pipeline, emulator; no ISO required):
docker run --rm tennis-en
# Build from local ISOs (mount optional Windows TTF fonts via TENNIS_FONT_DIR for byte-identical textures):
docker run --rm -v "${PWD}:/work" -e TENNIS_PROJECT_ROOT=/work tennis-en sh -c "python tools/gfx_render.py && python tools/build_iso.py"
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

## Contributing & Community Proofreading
No coding, Python, or ISO is required to submit phrasing, typo, character-voice, or glossary fixes! Every pull request is automatically checked by GitHub Actions CI (`tools/validate_translations.py`).

### Where Text Lives
| File | What It Controls |
| --- | --- |
| `translation/ksts_translations.json` | All dialogue lines (`24,917` entries; match original Japanese tone/voice) |
| `translation/ksts_choices.json` | On-screen dialogue choice prompts (`180` entries; single line only) |
| `translation/elf_u16_translations.json` | Move/skill names, skill descriptions, Leader Skills, Scout bios, DVD titles |
| `translation/elf_translations.json` | System messages, menus, labels, and default team names |
| `translation/gfx/moves.json` | In-match move banner graphics (must match `elf_u16_translations.json`) |
| `translation/gfx/characters.json` / `profiles.json` | Character nameplates, schools, and profile cards |
| `translation/gfx/ui_txdt.json` / `ui_jpfl.json` | UI buttons, headers, tabs, and overlays |

### How to Submit a Fix (Browser Only)
1. Open the file you want to edit on GitHub and click the **pencil icon** (*Edit this file*). GitHub automatically creates a fork for you if needed.
2. Search with `Ctrl+F` for the line or term to fix and edit **only** the English `"en"` value (or string value in `ksts_translations.json`).
3. Keep these rules so CI passes cleanly:
   - Keep line breaks written as `\n`, keep dialogue entries in `ksts_translations.json` at **`<= 4` explicit lines** and within the **`390 px` per-line VWF advance budget** (choices in `ksts_choices.json` must be `1` row with no `\n`). Note that CI checks explicit `\n`-delimited lines and per-line VWF advance widths from `en_font_glyphs.json`, not full in-game auto-wrapping.
   - Preserve formatting/control tags exactly (e.g., `%s`, `%d`, `$C:FFFF`, `$C:DEFF`, `<G:FFFF>`).
   - Keep move/skill names identical across `translation/gfx/moves.json`, `translation/gfx/ui_jpfl.json`, and `translation/elf_u16_translations.json` (CI checks this automatically).
   - Do not leave stray Japanese characters unless the ID is intentionally listed in `translation/jp_allowlist.json`.
4. Commit your edit to a new branch and click **Create pull request**. Wait for the green **Offline Validation** checkmark—if it turns red, open the job log to see the exact entry ID and reason.

## License
Repository tooling, patches, and English localization files are released under the [MIT License](LICENSE). No copyrighted game assets, ROMs, or ISOs are distributed in this repository.
