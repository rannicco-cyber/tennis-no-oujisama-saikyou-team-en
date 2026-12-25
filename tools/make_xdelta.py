"""Create and round-trip verify an xdelta3 release patch from original JP ISO -> rebuilt EN ISO.

Stores SHA-256 checksums in SHA256SUMS.txt alongside the output .xdelta file.
"""
import argparse
import os
import shutil
import subprocess
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import common


def resolve_xdelta(explicit: str = "") -> str:
    candidates = []
    if explicit:
        candidates.append(explicit)
    env_exe = os.environ.get("XDELTA3_EXE")
    if env_exe:
        candidates.append(env_exe)
    which_exe = shutil.which("xdelta3")
    if which_exe:
        candidates.append(which_exe)
    tools_dir = os.path.join(common.WORK_DIR, "tools")
    candidates.extend([
        os.path.join(tools_dir, "xdelta3.exe"),
        os.path.join(tools_dir, "xdelta3-3.1.0-x86_64.exe"),
        os.path.join(tools_dir, "xdelta3"),
    ])
    for c in candidates:
        if c and os.path.isfile(c):
            return c
    raise FileNotFoundError(
        "Could not find xdelta3 executable. Pass --xdelta, set XDELTA3_EXE, install xdelta3 on PATH, "
        f"or place it under {tools_dir}."
    )


def main():
    ap = argparse.ArgumentParser(description="Create and round-trip verify an xdelta3 patch for release.")
    ap.add_argument("--orig-iso", default=common.ORIG_ISO, help="Path to original Japanese v2.01 ISO")
    ap.add_argument("--en-iso", default=common.EN_ISO, help="Path to rebuilt English ISO")
    ap.add_argument(
        "--out",
        default=os.path.join(common.WORK_DIR, "release", "Tennis_no_Oujisama_Saikyou_Team_v2.01_EN_v0.1.xdelta"),
        help="Output .xdelta patch path",
    )
    ap.add_argument("--xdelta", default="", help="Explicit path to xdelta3 executable")
    ap.add_argument(
        "--src-window",
        type=int,
        default=1610612736,
        help="xdelta3 source window size (-B bytes, default 1.5 GiB; pass 0 for xdelta3 default)",
    )
    ap.add_argument("--level", type=int, default=9, help="xdelta3 compression level (0-9, default 9)")
    ap.add_argument("--skip-orig-sha", action="store_true", help="Skip full 1.45 GB original ISO SHA-256 verification (default: verify)")
    ap.add_argument("--verify-orig-sha", action="store_true", help=argparse.SUPPRESS)
    ap.add_argument("--skip-roundtrip", action="store_true", help="Skip zero-flag decode round-trip verification")
    args = ap.parse_args()

    xdelta_exe = resolve_xdelta(args.xdelta)
    orig_iso = os.path.abspath(args.orig_iso)
    en_iso = os.path.abspath(args.en_iso)
    out_patch = os.path.abspath(args.out)

    common.check(os.path.isfile(en_iso), f"Missing rebuilt English ISO: {en_iso}", FileNotFoundError)
    print(f"[XDELTA] Using xdelta3: {xdelta_exe}")
    print(f"[XDELTA] Verifying source ISO identity: {orig_iso} ...")
    verify_full_orig = not args.skip_orig_sha
    orig_info = common.verify_original_iso(orig_iso, check_full_iso_sha=verify_full_orig)

    os.makedirs(os.path.dirname(out_patch), exist_ok=True)
    enc_cmd = [xdelta_exe, "-e", "-f", f"-{args.level}"]
    if args.src_window > 0:
        enc_cmd.extend(["-B", str(args.src_window)])
    enc_cmd.extend(["-s", orig_iso, en_iso, out_patch])

    print(f"[XDELTA] Encoding: {' '.join(enc_cmd)}")
    rc = subprocess.call(enc_cmd)
    if rc != 0:
        raise RuntimeError(f"xdelta3 encode failed with exit code {rc}")

    patch_size = os.path.getsize(out_patch)
    patch_sha = common.sha256_file(out_patch)
    en_size = os.path.getsize(en_iso)
    en_sha = common.sha256_file(en_iso)
    print(f"[XDELTA] Wrote {out_patch} ({patch_size:,} bytes, {patch_size / (1024 * 1024):.2f} MiB, sha256={patch_sha})")

    if not args.skip_roundtrip:
        tmp_decoded = out_patch + ".decoded.iso.tmp"
        try:
            # Zero extra flags on decode so standard xdelta3 / Delta Patcher GUIs match bit-for-bit!
            dec_cmd = [xdelta_exe, "-d", "-f", "-s", orig_iso, out_patch, tmp_decoded]
            print(f"[XDELTA] Zero-flag round-trip decode: {' '.join(dec_cmd)}")
            rc = subprocess.call(dec_cmd)
            if rc != 0:
                raise RuntimeError(f"xdelta3 zero-flag decode failed with exit code {rc}")
            dec_size = os.path.getsize(tmp_decoded)
            dec_sha = common.sha256_file(tmp_decoded)
            common.check(dec_size == en_size, f"Decoded size mismatch: {dec_size} != {en_size}")
            common.check(dec_sha == en_sha, f"Decoded SHA-256 mismatch: {dec_sha} != {en_sha}")
            print(f"[XDELTA] Round-trip PASS! Decoded SHA-256 matches EN ISO bit-for-bit ({dec_sha})")
        finally:
            if os.path.exists(tmp_decoded):
                os.remove(tmp_decoded)

    sums_path = os.path.join(os.path.dirname(out_patch), "SHA256SUMS.txt")
    with open(sums_path, "w", encoding="utf-8") as sf:
        sf.write(f"{patch_sha}  {os.path.basename(out_patch)}\n")
        if orig_info["iso_sha256"] is not None:
            sf.write(f"{orig_info['iso_sha256']}  {os.path.basename(orig_iso)} (required source)\n")
        else:
            sf.write(f"# skipped full source ISO SHA-256 (--skip-orig-sha)  {os.path.basename(orig_iso)}\n")
        sf.write(f"{en_sha}  {os.path.basename(en_iso)} (expected output)\n")
    print(f"[XDELTA] Wrote checksums -> {sums_path}")


if __name__ == "__main__":
    main()
