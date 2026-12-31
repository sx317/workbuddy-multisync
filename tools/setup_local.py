#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""One-command reproducible build, test, and install for WorkBuddy MultiSync (enhanced edition).

Usage (from a normal Windows terminal / Explorer):
    python tools/setup_local.py
    # or double-click setup.bat

Optional flags:
    --index-url URL     PyPI index URL to try first (e.g. a corporate mirror)
    --skip-tests        Skip running the synthetic and regression test suites
    --force-config      Overwrite existing config.json with config.recommended.json
                        (default: only create config.json if missing, otherwise fill in
                        new keys while preserving your existing toggles)

What it guarantees for reproducibility on ANY Windows PC:
1. Clears leaked TCL_LIBRARY / TK_LIBRARY environment variables (WorkBuddy itself is a
   PyInstaller app; running build commands from a terminal inside WorkBuddy otherwise
   causes PyInstaller to drop tkinter and produce a GUI that won't open).
2. Selects a real Python >= 3.10 interpreter that actually passes `tkinter.Tcl()`.
3. Installs build dependencies ONLY into the repo-local isolated folder `.build-deps/`
   (never into global site-packages).
4. Runs `tests/test_synthetic.py` and `tests/test_proc_and_fork.py` before building.
5. Builds the single-file GUI exe and verifies tkinter and custom modules are bundled.
6. Installs exe + app_src + recover_wbms.py + guides to
   `%LOCALAPPDATA%/Programs/WorkBuddyMultiSync` and creates all shortcuts.
7. Writes safe manual-sync config defaults (never touches the Windows startup registry key).
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

# Strip PyInstaller parent-process leakage BEFORE doing anything else.
os.environ.pop("TCL_LIBRARY", None)
os.environ.pop("TK_LIBRARY", None)

ROOT = Path(__file__).resolve().parent.parent


def clean_env() -> dict:
    env = dict(os.environ)
    for k in ("TCL_LIBRARY", "TK_LIBRARY", "PYTHONPATH"):
        env.pop(k, None)
    env["PYTHONIOENCODING"] = "utf-8"
    env["PYTHONUTF8"] = "1"
    return env


def _probe_python(exe: str) -> bool:
    try:
        r = subprocess.run(
            [exe, "-c", "import sys, tkinter, sqlite3; assert sys.version_info >= (3, 10); tkinter.Tcl(); print('ok')"],
            env=clean_env(), capture_output=True, text=True, timeout=20,
        )
        return r.returncode == 0 and "ok" in (r.stdout or "")
    except Exception:
        return False


def find_python_with_tk() -> str:
    candidates: list[str] = [sys.executable, shutil.which("python.exe") or "", shutil.which("python3.exe") or ""]
    py_launcher = shutil.which("py.exe")
    local_appdata = Path(os.environ.get("LOCALAPPDATA", str(Path.home() / "AppData" / "Local")))
    for minor in ("313", "312", "311"):
        candidates.append(str(local_appdata / "Programs" / "Python" / f"Python{minor}" / "python.exe"))
        candidates.append(f"D:\\python3.{minor[-1]}\\python.exe")
        candidates.append(f"C:\\Python{minor}\\python.exe")
    candidates.extend([r"D:\python3.13\python.exe", r"D:\python3.12\python.exe"])

    seen = set()
    for c in candidates:
        if not c:
            continue
        key = os.path.normcase(os.path.abspath(c))
        if key in seen or not os.path.isfile(c):
            continue
        seen.add(key)
        if _probe_python(c):
            print(f"[Python] Using interpreter with working tkinter: {c}")
            return c

    if py_launcher:
        for flag in ("-3.13", "-3.12", "-3.11", "-3"):
            r = subprocess.run([py_launcher, flag, "-c", "import sys; print(sys.executable)"],
                               env=clean_env(), capture_output=True, text=True, timeout=15)
            exe = (r.stdout or "").strip().splitlines()[-1] if r.returncode == 0 and r.stdout.strip() else ""
            if exe and exe not in seen and _probe_python(exe):
                print(f"[Python] Found via py launcher ({flag}): {exe}")
                return exe

    raise SystemExit(
        "[ERROR] No Python >= 3.10 with tkinter found.\n"
        "Please install 64-bit Python 3.12 or 3.13 from https://www.python.org/downloads/windows/\n"
        "and make sure BOTH checkboxes are enabled in the installer:\n"
        "  [x] Add python.exe to PATH\n"
        "  [x] tcl/tk and IDLE\n"
        "Then re-run setup.bat (or: <your-python.exe> tools/setup_local.py)."
    )


def install_deps(py_exe: str, user_index_url: str) -> None:
    indexes: list[str | None] = []
    if user_index_url:
        indexes.append(user_index_url)
    # Official PyPI first (always carries pyinstaller/Pillow/pystray), then pip's own configured
    # index, then Tsinghua HTTPS mirror as a fallback for networks that cannot reach pypi.org.
    indexes.extend(["https://pypi.org/simple", None, "https://pypi.tuna.tsinghua.edu.cn/simple"])

    tried = set()
    for idx in indexes:
        tag = idx or "<pip-config-default>"
        if tag in tried:
            continue
        tried.add(tag)
        cmd = [
            py_exe, "-m", "pip", "install",
            "--upgrade", "--target", str(ROOT / ".build-deps"),
            "-r", str(ROOT / "requirements.txt"),
            "--retries", "1", "--timeout", "25",
        ]
        if idx:
            cmd += ["-i", idx]
        print(f"\n[Deps] Installing isolated build deps via {tag} ...", flush=True)
        r = subprocess.run(cmd, cwd=str(ROOT), env=clean_env())
        if r.returncode == 0:
            print(f"[Deps] OK (source: {tag})")
            return
        print(f"[Deps] Source {tag} failed, trying next...")
    raise SystemExit("[ERROR] Could not install requirements.txt from any PyPI source. Check network / proxy.")


def run_tests(py_exe: str, skip_tests: bool) -> None:
    if skip_tests:
        print("[Tests] Skipped (--skip-tests).")
        return
    for script in ("tests/test_synthetic.py", "tests/test_proc_and_fork.py"):
        p = ROOT / script
        if not p.is_file():
            raise SystemExit(f"[ERROR] Missing test script: {p}")
        print(f"\n[Tests] Running {script} ...", flush=True)
        r = subprocess.run([py_exe, str(p)], cwd=str(ROOT), env=clean_env())
        if r.returncode != 0:
            raise SystemExit(f"[ERROR] Test suite failed: {script} (exit code {r.returncode}). Aborting build.")


def build_and_install(py_exe: str) -> None:
    print("\n[Build] Building single-file GUI exe ...", flush=True)
    r = subprocess.run([py_exe, str(ROOT / "tools" / "build_exe.py")], cwd=str(ROOT), env=clean_env())
    if r.returncode != 0:
        raise SystemExit(f"[ERROR] Build failed (exit code {r.returncode}).")

    print("\n[Install] Installing to %LOCALAPPDATA%\\Programs\\WorkBuddyMultiSync ...", flush=True)
    r = subprocess.run(
        [py_exe, str(ROOT / "tools" / "install_release.py"), "--python-exe", py_exe],
        cwd=str(ROOT), env=clean_env(),
    )
    if r.returncode != 0:
        raise SystemExit(f"[ERROR] Install failed (exit code {r.returncode}).")


def apply_config(force_config: bool) -> None:
    local_appdata = Path(os.environ.get("LOCALAPPDATA", str(Path.home() / "AppData" / "Local")))
    home = local_appdata / "WorkBuddyMultiSync"
    home.mkdir(parents=True, exist_ok=True)
    cfg_path = home / "config.json"
    recommended = json.loads((ROOT / "config.recommended.json").read_text(encoding="utf-8"))

    if not cfg_path.is_file() or force_config:
        cfg_path.write_text(json.dumps(recommended, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"[Config] Wrote fresh safe config to {cfg_path}")
    else:
        try:
            existing = json.loads(cfg_path.read_text(encoding="utf-8"))
        except Exception:
            existing = {}
        added = [k for k in recommended if k not in existing]
        for k in added:
            existing[k] = recommended[k]
        cfg_path.write_text(json.dumps(existing, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"[Config] Existing config.json preserved; filled in {len(added)} missing new keys ({', '.join(added) or 'none'}).")
    print("[Config] Note: Windows startup (HKCU Run) is NOT modified — the manager only runs when you open it.")


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Reproducible build & install for WorkBuddy MultiSync")
    ap.add_argument("--index-url", default="", help="Preferred PyPI index URL")
    ap.add_argument("--skip-tests", action="store_true", help="Skip synthetic & regression tests")
    ap.add_argument("--force-config", action="store_true", help="Overwrite existing config.json with recommended config")
    args = ap.parse_args(argv)

    t0 = time.time()
    print("=" * 68)
    print(" WorkBuddy MultiSync (Enhanced v1.3.0) - Reproducible Setup")
    print("=" * 68)
    py_exe = find_python_with_tk()
    install_deps(py_exe, args.index_url)
    run_tests(py_exe, args.skip_tests)
    build_and_install(py_exe)
    apply_config(args.force_config)

    install_dir = Path(os.environ.get("LOCALAPPDATA", str(Path.home() / "AppData" / "Local"))) / "Programs" / "WorkBuddyMultiSync"
    print("\n" + "=" * 68)
    print(f" ALL DONE in {time.time() - t0:.0f}s!")
    print(f" Install dir: {install_dir}")
    print(" Next steps:")
    print("  1. Double-click desktop shortcut 'WorkBuddy 分身管家' to open the manager.")
    print("     (On first launch, if SmartScreen appears, click 'More info' -> 'Run anyway'.)")
    print("  2. Sync is MANUAL by default: click '立即同步' when you want to sync.")
    print("  3. Desktop shortcut 'WorkBuddy 找回与体检工具' recovers missing/deleted sessions.")
    print("=" * 68)
    return 0


if __name__ == "__main__":
    sys.exit(main())
