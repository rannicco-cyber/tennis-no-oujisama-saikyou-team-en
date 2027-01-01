# Gameplay, Visual & Hardware Test Report

- **Target Disc**: *Tennis no Oujisama - Saikyou Team o Kessei seyo!* (`SLPM_656.80`, Japan, v2.01)
- **Verification Mode**: Fresh ISO boot for every run (no pre-patch savestates loaded)

## Verified Screens & Quantitative Results (PCSX2 v2.8.2)

- **Environment**: PCSX2 v2.8.2 (Windows, Direct3D 12, fast boot, scratch profile isolated from user config)

| Area | Check | Result |
| --- | --- | --- |
| Title Screen (`JPFL 459` / `728`) | Konami `最強` flame mask CLUT alpha fix (`0x7F -> 0x80` on 2 entries) | PASS — moving fire pixels rose from `66.7%` to `76.5%` (`t1..t3`: `73.2% -> 80.5%`), static deep-red holes eliminated |
| Title Screen animation | 60 FPS `JPFL` sub-frame interpolator (`Sprite` + `MovieClip`) at `SlomoScalar = 0.01` | PASS — original moved `3/7` steps (`4` frozen), patched moved **`7/7`** consecutive steps (`76.9%–79.0%` moved) |
| Main Menu scroll-in | 60 FPS `JPFL` `Button::Update` hook (`0x00302A24`) at `SlomoScalar = 0.01`, `0.50 s` interval | PASS — original moved `4/9` pairs (`52–53 px` jumps), patched moved **`9/9`** pairs (`21 px` / 2-tick steps + `11 px` 1-tick settle; `MAIN MENU` header `+60 px` / `+30 px`) |
| Main Menu navigation | Cursor `NEW GAME -> LOAD GAME -> SAVE -> OPTION` + help bar | PASS — crisp highlight switch and exact resting alignment |
| Option Screen | Difficulty (`Easy / Normal / Hard`), toggles, sliders, Defaults | PASS — clean alignment and readable text |
| Leader Select | `54/54` Leader Skills (`<= 3` lines, VWF `1 px` tracking, `21 px` row height), panels, headers, `Team Power %` bars | PASS — verified live across multiple leaders (Ryoma, Tezuka, Fuji, Kawamura, Inui, Tachibana, Mizuki) |
| Name Entry | 14-char save-compatible expansion (`tools/name14_patch.py`), aligned character grid, cleaned page tabs | PASS — verified live across pages and Hub display (`Team Echizen`) |
| Font Engine (`v0.45`) | Pre-rendered **Segoe UI Semibold** 94-glyph ASCII block (`0x0061A000..0x0061C000`), narrowed `-`, distinct `,` vs `.` | PASS — verified live on Hub & Scout Menu (`Tezuka`, `Kawamura`, `Inui`) |
| Scout Menu (`v0.45.1`) | `55/55` bios at `0.85×`, centered `TXDT_949` names, enlarged bold `TXDT_951` school labels shifted via `JPFL_790` matrix `0x1584C` | PASS — Name box `182..316` (`cx=249.0`) vs `Yoshirou Akazawa` `198..301` (`cx=249.5`); School box `318..373` (`cx=345.5`) vs `St. Rudolph` `321..369` (`cx=345.0`); bios sit cleanly above `"Haven't met yet"` |
| Bowling Result (`v0.45`) | `JPFL_2162[4]` `○ Next` prompt | PASS — translated and cleanly aligned |
| Status Screen | Profile (`J2287[10]` + `T2334`), Stats (`J2286`), Moves (`J2289`), Abilities (`J2281`) | PASS — all 11 cyan Profile labels centered in `x = 0..86` matching value rows, Tezuka row 10 complete (`"Tries their best at everything"`), vertical side-tabs (`Parameter`, `Skill List`, `Ability List`) rotated 90° CW, watermark panels restored cleanly |
| Runtime stability | PCSX2 `emulog.txt` scan across all runs | PASS — **`0` `TLB Miss`** errors, clean process exit |

## Static Hardware & ARM64 Dynarec Safety Audit (`SLPM_656.80`)

| Check | Original | Patched | Hardware / Dynarec Safety Assessment |
| --- | --- | --- | --- |
| `PH[0]` (code/data/`.bss`) | `off=0x80`, `va=0x00100000..0x005BF900`, `filesz=0x3E9F00`, `memsz=0x4BF900`, `.bss=0xD5A00`, `align=0x80` | **Untouched** | Zero shift to original game code, data, or `.bss` layout |
| `PH[1]` (repurposed segment) | `off=0x3E9F80`, `va=0x005BF900`, `filesz=0x0`, `memsz=0x0`, `align=0x10` | `off=0x3EA800`, `va=0x005C0000..0x0061C000`, `filesz=memsz=0x5C000`, `.bss=0x0`, `flags=RWX`, `align=0x80` | Placed `0x700` B above `PH[0]` `.bss` end so CRT0 `.bss` zeroing never overlaps `PH[1]`; `128`-byte aligned for `LoadExecPS2`/OPL ELF loaders |
| Heap anchors (`CRT0 SetupHeap @ 0x250/0x258`, `Allocator init @ 0x95644/0x9564C`, `libkernl _end @ 0x3C6FC4`) | `0x005BF900` | `0x00640000` | `144 KB` guard margin above `PH[1]` end (`0x0061C000`); leaves ~`25.75 MB` of `32 MB` EE RAM |
| `JPFL` 60 FPS sprite table (`tools/jpfl_interp_patch.py`) | N/A | Static `32 KB` table @ `0x00612000` (`512` slots × `64 B`, zero heap allocations) | Hard linear-probe cap of **`<= 8` probes** (`slti v1, t3, 8`) with slot-0 eviction fallback guarantees bounded `O(1)` EE cycle cost per sprite under both real EE and ARM64 dynarec |

## Cross-Platform Compatibility Matrix

| Platform / Emulator | Status | Notes / Verification Checklist |
| --- | --- | --- |
| **PCSX2 v2.8.2** (Windows, Direct3D 12) | **PASS** | Automated & visual verification detailed above; `0` `TLB Miss` errors |
| **NetherSX2 / ARMSX2** (Android ARM64, e.g. Tank 4 Pro, **Fast CDVD OFF**) | **Pending user run** | 1. Cold-boot patched ISO with **Fast CDVD OFF**.<br>2. Confirm `PH[1]`/heap shift boots past Konami logo without freeze.<br>3. Check Title flames & Main Menu 60 FPS `JPFL` scroll-in pacing.<br>4. Verify 14-char Name Entry save/load, Scout Menu layout, and match cut-ins (`TXDT`/`JPFL` banners).<br>5. Confirm audio/FMV streaming from appended `PROJECT.BIN` (LBA `709,392`). |
| **Real PS2 + OPL** (EE hardware, SMB / HDD / MX4SIO) | **Pending user run** | 1. Confirm OPL loads `PH[1]` (`va=0x005C0000`, `filesz=0x5C000`, `align=0x80`) cleanly.<br>2. Confirm `.bss` zeroing & heap shift to `0x00640000` hold steady across multi-week runs and matches.<br>3. Check 60 FPS `JPFL` menu smoothness and `<= 8`-probe cost on real EE hardware (watch for frame drops on crowded menus).<br>4. Verify streaming stability for appended `PROJECT.BIN` at LBA `709,392` and `SLPM_656.80` at LBA `825,147`. |

## Notes
- Status tabs `Friendship` (`J2282[14]`) and `Progress` (`J2288[18]`) are locked on Leader Select and were verified via decoded texture inspection rather than live gameplay traversal.
- Additional late-game modes (match play, ending credits, bonus modes) have been structurally verified via `tools/verify_iso.py` and remain open for future manual playthrough testing.
- When testing new patches in any emulator, boot fresh from ISO or a memory-card save rather than pre-patch savestates (which cache old ELF/RAM data).
