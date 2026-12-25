"""One-command automated validation runner.

Stage 3 verification entry point:
  1. Always runs translation JSON validation (no ISO required).
  2. When original ISO is present (or --require-iso is set), runs jpfl_interp_patch self-test.
  3. When rebuilt EN ISO is also present (or --require-iso is set), runs verify_iso.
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
    ap.add_argument("--require-iso", action="store_true", help="Fail if original or rebuilt ISO is missing")
    ap.add_argument("--skip-orig-sha", action="store_true", help="Skip full 1.45 GB original ISO SHA-256 during verify_iso")
    args = ap.parse_args()

    py = sys.executable
    tools = common.TOOLS_DIR
    results = []

    ok_tr = run_step(
        "1/3 validate_translations",
        [py, os.path.join(tools, "validate_translations.py")],
    )
    results.append(("validate_translations", "PASS" if ok_tr else "FAIL", ""))

    has_orig = os.path.isfile(args.orig_iso)
    has_en = os.path.isfile(args.en_iso)

    if has_orig:
        env_cmd = [py, os.path.join(tools, "jpfl_interp_patch.py")]
        old_env = os.environ.get("TENNIS_ORIG_ISO")
        os.environ["TENNIS_ORIG_ISO"] = os.path.abspath(args.orig_iso)
        try:
            ok_jpfl = run_step("2/3 jpfl_interp_patch", env_cmd)
            results.append(("jpfl_interp_patch", "PASS" if ok_jpfl else "FAIL", ""))
        finally:
            if old_env is None:
                os.environ.pop("TENNIS_ORIG_ISO", None)
            else:
                os.environ["TENNIS_ORIG_ISO"] = old_env
    elif args.require_iso:
        print(f"[FAIL] Missing required original ISO: {args.orig_iso}")
        results.append(("jpfl_interp_patch", "FAIL", "missing original ISO"))
    else:
        reason = f"original ISO not found: {args.orig_iso}"
        print(f"\n=== [2/3 jpfl_interp_patch] SKIP ({reason}) ===")
        results.append(("jpfl_interp_patch", "SKIP", reason))

    if has_orig and has_en:
        vcmd = [py, os.path.join(tools, "verify_iso.py"), "--orig-iso", args.orig_iso, "--en-iso", args.en_iso]
        if args.skip_orig_sha:
            vcmd.append("--skip-orig-sha")
        ok_ver = run_step("3/3 verify_iso", vcmd)
        results.append(("verify_iso", "PASS" if ok_ver else "FAIL", ""))
    elif args.require_iso:
        print(f"[FAIL] Missing required ISO(s): orig={has_orig} ({args.orig_iso}), en={has_en} ({args.en_iso})")
        results.append(("verify_iso", "FAIL", f"orig={has_orig}, en={has_en}"))
    else:
        reason = f"orig={has_orig}, en={has_en}"
        print(f"\n=== [3/3 verify_iso] SKIP ({reason}) ===")
        results.append(("verify_iso", "SKIP", reason))

    print("\n=== TEST SUMMARY ===")
    n_pass = sum(1 for _, st, _ in results if st == "PASS")
    n_fail = sum(1 for _, st, _ in results if st == "FAIL")
    n_skip = sum(1 for _, st, _ in results if st == "SKIP")
    for name, st, reason in results:
        suffix = f" ({reason})" if reason else ""
        print(f"  {name:24s}: {st}{suffix}")

    if n_fail > 0:
        print(f"\n[TEST SUITE FAILED: {n_pass}/{len(results)} passed, {n_fail} failed, {n_skip} skipped]")
        sys.exit(1)
    if n_skip > 0:
        print(f"\n[PARTIAL PASS: {n_pass}/{len(results)} passed, {n_skip} skipped (pass --require-iso to enforce ISO checks)]")
    else:
        print("\n[ALL TEST SUITES PASSED]")


if __name__ == "__main__":
    main()
