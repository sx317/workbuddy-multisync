"""Build single-file GUI exe with PyInstaller (deps isolated in .build-deps).

IMPORTANT: PyInstaller must run with a clean Tcl/Tk environment. If this script is
launched from a terminal inside a PyInstaller-packaged app (e.g. WorkBuddy itself),
the parent process leaks TCL_LIBRARY / TK_LIBRARY pointing into its temporary
_MEIxxxx folder, which makes PyInstaller's tcl_tk hook falsely report
"tkinter installation is broken. It will be excluded from the application" and
produces a GUI exe that cannot open its window. We strip both variables here so
rebuilding is deterministic regardless of the calling terminal.
"""
import os

os.environ.pop("TCL_LIBRARY", None)
os.environ.pop("TK_LIBRARY", None)

import shutil
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DEPS = ROOT / ".build-deps"
SRC = ROOT / "app_src"
ASSETS = ROOT / "assets"
DIST = ROOT / "dist"
BUILD = ROOT / "build"

sys.path.insert(0, str(DEPS))
sys.path.insert(0, str(SRC))

EXE_NAME = "WorkBuddy分身管家"


def main():
    import PyInstaller.__main__

    # clean previous
    for d in (BUILD, DIST):
        if d.exists():
            shutil.rmtree(d, ignore_errors=True)
    args = [
        str(SRC / "main.py"),
        "--noconfirm",
        "--clean",
        "--onefile",
        "--windowed",
        "--name",
        EXE_NAME,
        "--icon",
        str(ASSETS / "manager.ico"),
        "--add-data",
        f"{ASSETS};assets",
        "--paths",
        str(DEPS),
        "--paths",
        str(SRC),
        "--distpath",
        str(DIST),
        "--workpath",
        str(BUILD),
        "--specpath",
        str(BUILD),
        "--hidden-import",
        "wbms.proc_tree",
        "--hidden-import",
        "wbms.fork_split",
        "--hidden-import",
        "wbms.cleanup",
        "--hidden-import",
        "pystray._win32",
        "--hidden-import",
        "pystray._util.win32",
        "--hidden-import",
        "PIL._tkinter_finder",
        "--hidden-import",
        "PIL.ImageTk",
        "--collect-submodules",
        "pystray",
        "--exclude-module",
        "numpy",
        "--exclude-module",
        "pandas",
        "--exclude-module",
        "matplotlib",
        "--exclude-module",
        "scipy",
        "--exclude-module",
        "torch",
        "--exclude-module",
        "pygame",
        "--log-level",
        "WARN",
    ]
    t0 = time.time()
    print("Running PyInstaller...")
    PyInstaller.__main__.run(args)
    exe = DIST / f"{EXE_NAME}.exe"
    print(f"Built {exe} exists={exe.exists()} size={exe.stat().st_size if exe.exists() else 0} in {time.time()-t0:.1f}s")
    if not exe.is_file() or exe.stat().st_size < 5_000_000:
        raise SystemExit(f"ERROR: PyInstaller did not produce a valid exe at {exe}")

    # Refuse to emit a GUI build that silently dropped tkinter or our new submodules
    warn_files = list(BUILD.rglob("warn-*.txt"))
    warn_text = "\n".join(f.read_text(encoding="utf-8", errors="ignore") for f in warn_files)
    if "tkinter installation is broken" in warn_text:
        raise SystemExit(
            "ERROR: PyInstaller excluded tkinter ('tkinter installation is broken').\n"
            "Your Python interpreter may lack Tcl/Tk (install official python.org Windows build with tcl/tk),\n"
            "or TCL_LIBRARY/TK_LIBRARY pointed to a stale path. Run tools/setup_local.py for a clean build."
        )
    for mod in ("wbms.proc_tree", "wbms.fork_split", "wbms.cleanup"):
        if f"missing module named {mod}" in warn_text:
            raise SystemExit(f"ERROR: required submodule missing from build: {mod}")


if __name__ == "__main__":
    main()
