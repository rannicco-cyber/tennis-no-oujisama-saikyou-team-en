# Tennis no Oujisama - Saikyou Team o Kessei seyo! (EN Translation)

English translation and visual/animation polish for the PS2 game *Tennis no Oujisama - Saikyou Team o Kessei seyo!* (`SLPM_656.80`, Japan, v2.01).

## Implemented Progress
- **Text Translation**:
  - `1,214/1,214` `SLPM_656.80` Shift-JIS strings
  - `2,001/2,001` pointer-referenced `u16` ELF glyph strings relocated into repurposed `PH[1]` (`0x005C0000`, heap shifted to `0x00640000`)
  - `185/185` `KSTS` scripts (`24,917` unique lines)
- **Graphics Translation & UI Fixes**:
  - `1,197` rendered textures across `642 TXDT` + `42 JPFL` files
  - Leader Select, Options, and Status screen alignment fixes (including `J2287[10]` row-aligned profile labels, all 6 `512x448` Status watermark panels, 3 rotated vertical side-tabs, and profile card copy fixes)
  - Original Konami title-screen `最強` flame mask CLUT bug fix (`0x7F -> 0x80` alpha entries in `J459[19]` and `J728[19]`)
- **Font Engine & Animation Patches**:
  - 9 MIPS font-engine patches (default VWF + drop shadow, `1 px` tracking, `21 px` row height, `EN_SPACE_WIDTH = 9`)
  - Runtime 60 FPS `JPFL` sub-frame interpolator (`tools/jpfl_interp_patch.py`): `1,584 B` MIPS R5900 code cave @ `0x00610000` + `32 KB` sprite table @ `0x00612000` with 13 hooks covering `Sprite`, `MovieClip`, and `Button` (`PlaceObject` + `BuildMat`)

## Requirements
- Original untouched ISO in the project root: `Tennis no Oujisama - Saikyou Team o Kessei seyo! (Japan) (v2.01).iso`
- Python 3 with `Pillow` and `numpy`

## Build & Verify
```powershell
py tools\gfx_render.py
py tools\jpfl_interp_patch.py
py tools\build_iso.py
py tools\verify_iso.py
```

The build writes `Tennis no Oujisama - Saikyou Team o Kessei seyo! (Japan) (v2.01) [EN].iso` and leaves the original ISO untouched. Both ISOs and generated `translation/gfx_patched/*.bin` outputs are excluded by `.gitignore`.
