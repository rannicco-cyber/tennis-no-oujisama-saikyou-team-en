"""One-command automated validation runner.

Stage 3 verification entry point (matches GitHub Actions offline CI checks):
  1. validate_translations       (no ISO required)
  2. jpfl_interp_patch --no-iso  (no ISO required)
  3. name14_patch --no-iso       (no ISO required)
  4. gfx_codec --no-iso          (no ISO required)
  5. test_pipeline               (no ISO required)
  6. test_jpfl_interp            (no ISO required)
  7. jpfl_interp_patch (ISO)     (when original ISO is present or --require-iso is set, unless --offline)
  8. verify_iso                  (when both ISOs are present or --require-iso is set, unless --offline)
"""
import argparse
import os
import subprocess
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import common


def run_step(label: str, cmd: list) -> bool:
    print(f"\n=== [{label}] {' '.join(cmd)} ===")
    rc = subprocess.call(cmd, cwd=common.PROJECT_ROOT)
    status = "PASS" if rc == 0 else f"FAIL (exit {rc})"
    print(f"=== [{label}] {status} ===")
    return rc == 0


def main():
    ap = argparse.ArgumentParser(description="Run all repository validation checks.")
    ap.add_argument("--orig-iso", default=common.ORIG_ISO, help="Path to original Japanese v2.01 ISO")
    ap.add_argument("--en-iso", default=common.EN_ISO, help="Path to rebuilt English ISO")
    ap.add_argument("--offline", action="store_true", help="Skip ISO-dependent checks even if ISOs are present")
    ap.add_argument("--require-iso", action="store_true", help="Fail if original or rebuilt ISO is missing")
    ap.add_argument("--skip-orig-sha", action="store_true", help="Skip full 1.45 GB original ISO SHA-256 during verify_iso")
    args = ap.parse_args()

    if args.offline and args.require_iso:
        ap.error("--offline and --require-iso are mutually exclusive")

    py_cmd = [sys.executable, "-O"] if sys.flags.optimize > 0 else [sys.executable]
    tools = common.TOOLS_DIR
    results = []

    offline_checks = [
        ("validate_translations", [os.path.join(tools, "validate_translations.py")]),
        ("jpfl_interp_patch_offline", [os.path.join(tools, "jpfl_interp_patch.py"), "--no-iso"]),
        ("name14_patch_offline", [os.path.join(tools, "name14_patch.py"), "--no-iso"]),
        ("gfx_codec_offline", [os.path.join(tools, "gfx_codec.py"), "--no-iso"]),
        ("test_pipeline", [os.path.join(tools, "test_pipeline.py")]),
        ("test_jpfl_interp", [os.path.join(tools, "test_jpfl_interp.py")]),
    ]
    total_steps = len(offline_checks) + 2

    for idx, (name, script_args) in enumerate(offline_checks, start=1):
        ok = run_step(f"{idx}/{total_steps} {name}", py_cmd + script_args)
        results.append((name, "PASS" if ok else "FAIL", ""))

    has_orig = os.path.isfile(args.orig_iso)
    has_en = os.path.isfile(args.en_iso)

    step_jpfl_iso = len(offline_checks) + 1
    if args.offline:
        reason = "--offline specified"
        print(f"\n=== [{step_jpfl_iso}/{total_steps} jpfl_interp_patch_iso] SKIP ({reason}) ===")
        results.append(("jpfl_interp_patch_iso", "SKIP", reason))
    elif has_orig:
        old_env = os.environ.get("TENNIS_ORIG_ISO")
        os.environ["TENNIS_ORIG_ISO"] = os.path.abspath(args.orig_iso)
        try:
            ok_jpfl = run_step(
                f"{step_jpfl_iso}/{total_steps} jpfl_interp_patch_iso",
                py_cmd + [os.path.join(tools, "jpfl_interp_patch.py")],
            )
            results.append(("jpfl_interp_patch_iso", "PASS" if ok_jpfl else "FAIL", ""))
        finally:
            if old_env is None:
                os.environ.pop("TENNIS_ORIG_ISO", None)
            else:
                os.environ["TENNIS_ORIG_ISO"] = old_env
    elif args.require_iso:
        print(f"[FAIL] Missing required original ISO: {args.orig_iso}")
        results.append(("jpfl_interp_patch_iso", "FAIL", "missing original ISO"))
    else:
        reason = f"original ISO not found: {args.orig_iso}"
        print(f"\n=== [{step_jpfl_iso}/{total_steps} jpfl_interp_patch_iso] SKIP ({reason}) ===")
        results.append(("jpfl_interp_patch_iso", "SKIP", reason))

    step_ver = len(offline_checks) + 2
    if args.offline:
        reason = "--offline specified"
        print(f"\n=== [{step_ver}/{total_steps} verify_iso] SKIP ({reason}) ===")
        results.append(("verify_iso", "SKIP", reason))
    elif has_orig and has_en:
        vcmd = py_cmd + [os.path.join(tools, "verify_iso.py"), "--orig-iso", args.orig_iso, "--en-iso", args.en_iso]
        if args.skip_orig_sha:
            vcmd.append("--skip-orig-sha")
        ok_ver = run_step(f"{step_ver}/{total_steps} verify_iso", vcmd)
        results.append(("verify_iso", "PASS" if ok_ver else "FAIL", ""))
    elif args.require_iso:
        print(f"[FAIL] Missing required ISO(s): orig={has_orig} ({args.orig_iso}), en={has_en} ({args.en_iso})")
        results.append(("verify_iso", "FAIL", f"orig={has_orig}, en={has_en}"))
    else:
        reason = f"orig={has_orig}, en={has_en}"
        print(f"\n=== [{step_ver}/{total_steps} verify_iso] SKIP ({reason}) ===")
        results.append(("verify_iso", "SKIP", reason))

    print("\n=== TEST SUMMARY ===")
    n_pass = sum(1 for _, st, _ in results if st == "PASS")
    n_fail = sum(1 for _, st, _ in results if st == "FAIL")
    n_skip = sum(1 for _, st, _ in results if st == "SKIP")
    for name, st, reason in results:
        suffix = f" ({reason})" if reason else ""
        print(f"  {name:26s}: {st}{suffix}")

    if n_fail > 0:
        print(f"\n[TEST SUITE FAILED: {n_pass}/{len(results)} passed, {n_fail} failed, {n_skip} skipped]")
        sys.exit(1)
    if n_skip > 0:
        print(f"\n[PARTIAL PASS: {n_pass}/{len(results)} passed, {n_skip} skipped (pass --require-iso to enforce ISO checks)]")
    else:
        print("\n[ALL TEST SUITES PASSED]")


if __name__ == "__main__":
    main()
