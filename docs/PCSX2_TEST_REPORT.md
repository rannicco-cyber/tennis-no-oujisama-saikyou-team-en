# PCSX2 Gameplay & Visual Test Report

- **Emulator**: PCSX2 v2.8.2 (Windows, Direct3D 12, fast boot, scratch profile isolated from user config)
- **Target Disc**: *Tennis no Oujisama - Saikyou Team o Kessei seyo!* (`SLPM_656.80`, Japan, v2.01)
- **Verification Mode**: Fresh ISO boot for every run (no pre-patch savestates loaded)

## Verified Screens & Quantitative Results

| Area | Check | Result |
| --- | --- | --- |
| Title Screen (`JPFL 459` / `728`) | Konami `最強` flame mask CLUT alpha fix (`0x7F -> 0x80` on 2 entries) | PASS — moving fire pixels rose from `66.7%` to `76.5%` (`t1..t3`: `73.2% -> 80.5%`), static deep-red holes eliminated |
| Title Screen animation | 60 FPS `JPFL` sub-frame interpolator (`Sprite` + `MovieClip`) at `SlomoScalar = 0.01` | PASS — original moved `3/7` steps (`4` frozen), patched moved **`7/7`** consecutive steps (`76.9%–79.0%` moved) |
| Main Menu scroll-in | 60 FPS `JPFL` `Button::Update` hook (`0x00302A24`) at `SlomoScalar = 0.01`, `0.50 s` interval | PASS — original moved `4/9` pairs (`52–53 px` jumps), patched moved **`9/9`** pairs (`21 px` / 2-tick steps + `11 px` 1-tick settle; `MAIN MENU` header `+60 px` / `+30 px`) |
| Main Menu navigation | Cursor `NEW GAME -> LOAD GAME -> SAVE -> OPTION` + help bar | PASS — crisp highlight switch and exact resting alignment |
| Option Screen | Difficulty (`Easy / Normal / Hard`), toggles, sliders, Defaults | PASS — clean alignment and readable text |
| Leader Select | `54/54` Leader Skills (`<= 3` lines, VWF `1 px` tracking, `21 px` row height), panels, headers, `Team Power %` bars | PASS — verified live across multiple leaders (Ryoma, Tezuka, Fuji, Kawamura, Inui, Tachibana, Mizuki) |
| Status Screen | Profile (`J2287[10]` + `T2334`), Stats (`J2286`), Moves (`J2289`), Abilities (`J2281`) | PASS — all 11 cyan Profile labels centered in `x = 0..86` matching value rows, Tezuka row 10 complete (`"Tries their best at everything"`), vertical side-tabs (`Parameter`, `Skill List`, `Ability List`) rotated 90° CW, watermark panels restored cleanly |
| Runtime stability | PCSX2 `emulog.txt` scan across all runs | PASS — **`0` `TLB Miss`** errors, clean process exit |

## Notes
- Status tabs `Friendship` (`J2282[14]`) and `Progress` (`J2288[18]`) are locked on Leader Select and were verified via decoded texture inspection rather than live gameplay traversal.
- Additional late-game modes (match play, ending credits, bonus modes) have been structurally verified via `tools/verify_iso.py` and remain open for future manual playthrough testing.
