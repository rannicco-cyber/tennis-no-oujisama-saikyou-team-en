# Archived Legacy & One-Off Tools

These scripts were used during initial extraction, legacy translation, merging, and retranslation of the committed JSON files under `translation/`. They are **not** imported or executed by the build, rendering, verification, or CI pipelines (`tools/gfx_render.py`, `tools/build_iso.py`, `tools/verify_iso.py`, `tools/run_tests.py`, `tools/make_xdelta.py`).

- **Extraction**: `extract.py`, `extract_elf_u16.py`, `gfx_catalog.py`
- **Legacy translation / glossary**: `glossary.py`, `translate_elf.py`, `translate_ksts.py`, `fix_elf_translations.py`
- **Shard merging / wrapping**: `merge_elf_u16.py`, `split_rem_ksts.py`, `merge_rem_ksts.py`, `merge_llm_retrans.py`, `rewrap_ksts.py`
- **Agent-harness workflow**: `retranslate_llm_workflow.py` (requires the Antigravity `run_workflow` harness; not runnable as plain Python)
