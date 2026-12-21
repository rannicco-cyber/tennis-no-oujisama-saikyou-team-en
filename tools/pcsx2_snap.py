import argparse
import ctypes
import ctypes.wintypes as wt
import os
import re
import shutil
import subprocess
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import common

_PCSX2_CFG = common.CONFIG.get("pcsx2", {})
PCSX2_EXE = (
    os.environ.get("PCSX2_EXE")
    or _PCSX2_CFG.get("exe")
    or shutil.which("pcsx2-qt")
    or os.path.join(os.environ.get("ProgramFiles", ""), "PCSX2", "pcsx2-qt.exe")
)
ORIG_PCSX2_DIR = (
    os.environ.get("PCSX2_HOME")
    or _PCSX2_CFG.get("home")
    or os.path.expanduser(os.path.join("~", "Documents", "PCSX2"))
)
ORIG_INI = os.path.join(ORIG_PCSX2_DIR, "inis", "PCSX2.ini")
DEFAULT_DATAPATH = os.path.join(common.WORK_DIR, "pcsx2_test")

user32 = ctypes.windll.user32
kernel32 = ctypes.windll.kernel32

VK_MAP = {
    "Z": 0x5A,
    "X": 0x58,
    "A": 0x41,
    "S": 0x53,
    "RETURN": 0x0D,
    "ENTER": 0x0D,
    "BACKSPACE": 0x08,
    "UP": 0x26,
    "DOWN": 0x28,
    "LEFT": 0x25,
    "RIGHT": 0x27,
    "F8": 0x77,
}
KEYEVENTF_EXTENDEDKEY = 0x0001
KEYEVENTF_KEYUP = 0x0002
EXTENDED_VKS = {0x25, 0x26, 0x27, 0x28}


def press_key(name: str, hold: float = 0.12) -> None:
    vk = VK_MAP[name.upper()]
    scan = user32.MapVirtualKeyW(vk, 0)
    flags = KEYEVENTF_EXTENDEDKEY if vk in EXTENDED_VKS else 0
    user32.keybd_event(vk, scan, flags, 0)
    time.sleep(hold)
    user32.keybd_event(vk, scan, flags | KEYEVENTF_KEYUP, 0)


def find_hwnd_for_pid(pid: int):
    found = []

    @ctypes.WINFUNCTYPE(wt.BOOL, wt.HWND, wt.LPARAM)
    def enum_cb(hwnd, lparam):
        if not user32.IsWindowVisible(hwnd):
            return True
        proc_id = wt.DWORD()
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(proc_id))
        if proc_id.value == pid:
            length = user32.GetWindowTextLengthW(hwnd)
            if length > 0:
                buf = ctypes.create_unicode_buffer(length + 1)
                user32.GetWindowTextW(hwnd, buf, length + 1)
                found.append((hwnd, buf.value))
        return True

    user32.EnumWindows(enum_cb, 0)
    if not found:
        return None
    # Prefer window with game title / PCSX2
    return found[0][0]


def focus_pid_window(pid: int) -> bool:
    hwnd = find_hwnd_for_pid(pid)
    if not hwnd:
        return False
    # Allow foreground switch
    fg_hwnd = user32.GetForegroundWindow()
    fg_tid = user32.GetWindowThreadProcessId(fg_hwnd, None)
    cur_tid = kernel32.GetCurrentThreadId()
    user32.AttachThreadInput(fg_tid, cur_tid, True)
    user32.ShowWindow(hwnd, 9)  # SW_RESTORE
    user32.SetForegroundWindow(hwnd)
    user32.SetFocus(hwnd)
    user32.AttachThreadInput(fg_tid, cur_tid, False)
    return True


def update_ini_text(ini_text: str, updates: dict) -> str:
    """Update INI sections/keys cleanly preserving formatting and untouched settings."""
    lines = ini_text.splitlines()
    out = []
    cur_sec = None
    applied = {s: set() for s in updates}

    def flush_missing(sec):
        if sec in updates:
            for k, v in updates[sec].items():
                if k not in applied[sec]:
                    out.append(f"{k} = {v}")
                    applied[sec].add(k)

    for ln in lines:
        m = re.match(r"^\s*\[([^\]]+)\]\s*$", ln)
        if m:
            if cur_sec is not None:
                flush_missing(cur_sec)
            cur_sec = m.group(1)
            out.append(ln)
            continue
        if cur_sec in updates:
            km = re.match(r"^\s*([^=]+?)\s*=", ln)
            if km and km.group(1) in updates[cur_sec]:
                k = km.group(1)
                out.append(f"{k} = {updates[cur_sec][k]}")
                applied[cur_sec].add(k)
                continue
        out.append(ln)
    if cur_sec is not None:
        flush_missing(cur_sec)
    for sec, kv in updates.items():
        missing = [f"{k} = {v}" for k, v in kv.items() if k not in applied[sec]]
        if missing:
            out.append("")
            out.append(f"[{sec}]")
            out.extend(missing)
    return "\n".join(out) + "\n"


def prepare_test_profile(datapath: str, out_dir: str) -> None:
    # PCSX2 v2.8 appends "\PCSX2" inside -datapath on Windows!
    eff_root = os.path.join(datapath, "PCSX2")
    os.makedirs(os.path.join(eff_root, "inis"), exist_ok=True)
    for sub in ("memcards", "sstates", "logs", "cache", "cheats", "patches", "resources", "textures", "inputprofiles", "videos", "snaps"):
        os.makedirs(os.path.join(eff_root, sub), exist_ok=True)
    os.makedirs(out_dir, exist_ok=True)
    for fn in os.listdir(out_dir):
        if fn.lower().endswith(".png"):
            os.remove(os.path.join(out_dir, fn))

    with open(ORIG_INI, "r", encoding="utf-8", errors="replace") as f:
        orig = f.read()

    updates = {
        "UI": {
            "ConfirmShutdown": "false",
            "StartFullscreen": "false",
            "StartPaused": "false",
            "PauseOnFocusLoss": "false",
            "DisableWindowResize": "false",
            "SetupWizardIncomplete": "false",
            "HideMainWindowWhenRunning": "false",
        },
        "Folders": {
            "Bios": os.path.join(ORIG_PCSX2_DIR, "bios"),
            "Snapshots": out_dir,
            "MemoryCards": os.path.join(eff_root, "memcards"),
            "Savestates": os.path.join(eff_root, "sstates"),
            "Logs": os.path.join(eff_root, "logs"),
            "Cache": os.path.join(eff_root, "cache"),
        },
        "EmuCore": {
            "EnableFastBoot": "true",
            "WarnAboutUnsafeSettings": "false",
        },
        "EmuCore/GS": {
            "ScreenshotFormat": "0",
            "OrganizeScreenshotsByGame": "false",
        },
        "InputSources": {
            "Keyboard": "true",
        },
        "Hotkeys": {
            "Screenshot": "Keyboard/F8",
        },
        "Pad1": {
            "Type": "DualShock2",
            "Up": "Keyboard/Up",
            "Down": "Keyboard/Down",
            "Left": "Keyboard/Left",
            "Right": "Keyboard/Right",
            "Circle": "Keyboard/X",
            "Cross": "Keyboard/Z",
            "Square": "Keyboard/A",
            "Triangle": "Keyboard/S",
            "Start": "Keyboard/Return",
            "Select": "Keyboard/Backspace",
        },
    }
    new_ini = update_ini_text(orig, updates)
    with open(os.path.join(eff_root, "inis", "PCSX2.ini"), "w", encoding="utf-8") as f:
        f.write(new_ini)


def parse_actions(spec: str):
    """Parse comma-separated actions like 'w5,snap:boot,X,w2,snap:menu,DOWN,X,w3,snap:dlg'."""
    actions = []
    for tok in spec.split(","):
        tok = tok.strip()
        if not tok:
            continue
        if tok.startswith("w"):
            actions.append(("wait", float(tok[1:])))
        elif tok.startswith("snap:"):
            actions.append(("snap", tok[5:]))
        elif tok == "snap":
            actions.append(("snap", ""))
        elif tok.startswith("rep:"):
            # rep:COUNT:KEY:DELAY
            _, cnt, key, dly = tok.split(":")
            for _ in range(int(cnt)):
                actions.append(("key", key))
                actions.append(("wait", float(dly)))
        else:
            actions.append(("key", tok))
    return actions


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("iso_path")
    ap.add_argument("out_dir")
    ap.add_argument("--datapath", default=DEFAULT_DATAPATH)
    ap.add_argument(
        "--seq",
        default="w7,snap:01_boot,w4,snap:02_autosave,X,w4,snap:03_after_x,RETURN,w4,snap:04_after_start,X,w3,snap:05_menu,X,w4,snap:06_next,X,w4,snap:07_next2",
    )
    args = ap.parse_args()

    prepare_test_profile(args.datapath, args.out_dir)
    actions = parse_actions(args.seq)

    cmd = [
        PCSX2_EXE,
        "-batch",
        "-fastboot",
        "-datapath", args.datapath,
        "--", args.iso_path,
    ]
    print(f"[SNAP] Launching: {' '.join(cmd)}")
    proc = subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    snap_idx = 0
    try:
        # Wait up to 8s for PCSX2 window to appear
        for _ in range(16):
            time.sleep(0.5)
            if proc.poll() is not None:
                raise RuntimeError(f"PCSX2 exited prematurely with code {proc.returncode}")
            if find_hwnd_for_pid(proc.pid):
                break
        focus_pid_window(proc.pid)

        for kind, val in actions:
            if proc.poll() is not None:
                raise RuntimeError(f"PCSX2 exited prematurely with code {proc.returncode}")
            if kind == "wait":
                time.sleep(val)
            elif kind == "key":
                focus_pid_window(proc.pid)
                time.sleep(0.08)
                press_key(val)
                print(f"[SNAP] key {val}")
            elif kind == "snap":
                before = set(f for f in os.listdir(args.out_dir) if f.lower().endswith(".png"))
                focus_pid_window(proc.pid)
                time.sleep(0.1)
                press_key("F8", hold=0.15)
                # Wait up to 2.5s for new PNG to appear
                new_file = None
                for _ in range(25):
                    time.sleep(0.1)
                    after = set(f for f in os.listdir(args.out_dir) if f.lower().endswith(".png"))
                    diff = sorted(after - before)
                    if diff:
                        new_file = diff[-1]
                        break
                snap_idx += 1
                if new_file:
                    src = os.path.join(args.out_dir, new_file)
                    if val:
                        dst = os.path.join(args.out_dir, f"{val}.png")
                        if os.path.exists(dst):
                            os.remove(dst)
                        # Retry briefly while PCSX2 finishes closing the PNG handle
                        for _r in range(20):
                            try:
                                os.replace(src, dst)
                                break
                            except PermissionError:
                                time.sleep(0.1)
                        print(f"[SNAP] captured {dst}")
                    else:
                        print(f"[SNAP] captured {src}")
                else:
                    print(f"[SNAP] WARNING: no PNG written for snap '{val}' (#{snap_idx})")
    finally:
        if proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=5)
        print("[SNAP] PCSX2 closed cleanly.")

    pngs = sorted(f for f in os.listdir(args.out_dir) if f.lower().endswith(".png"))
    print(f"[SNAP] Total screenshots in {args.out_dir}: {len(pngs)} -> {pngs}")


if __name__ == "__main__":
    main()
