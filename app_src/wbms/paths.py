"""Path resolution, atomic writes, Win32 helpers matching WorkBuddy internals."""
from __future__ import annotations

import contextlib
import ctypes
import hashlib
import json
import os
import re
import subprocess
import time
from ctypes import wintypes
from pathlib import Path

# Port of WorkBuddy main/node.js helpers (verified against app.asar).
_B36 = "0123456789abcdefghijklmnopqrstuvwxyz"


def normalize_workspace_path_base(p: str) -> str:
    s = re.sub(r"[/\\:]", "-", str(p))
    s = re.sub(r"^-+", "", s)
    s = re.sub(r"-+$", "", s)
    s = re.sub(r"-+", "-", s)
    return s


def _to_base36(n: int) -> str:
    if n == 0:
        return "0"
    out = []
    while n > 0:
        n, r = divmod(n, 36)
        out.append(_B36[r])
    return "".join(reversed(out))


def djb2_base36(s: str) -> str:
    b = s.encode("utf-8")
    n = 5381
    for byte in b:
        n = ((n * 33) ^ byte) & 0xFFFFFFFF
    return _to_base36(n)


def truncate_to_byte_limit(s: str, limit: int) -> str:
    used = 0
    out = []
    for ch in s:
        cb = len(ch.encode("utf-8"))
        if used + cb > limit:
            break
        used += cb
        out.append(ch)
    return "".join(out)


def compress_workspace_path_name(p: str) -> str:
    t = normalize_workspace_path_base(p)
    if len(t.encode("utf-8")) <= 255:
        return t
    return f"{truncate_to_byte_limit(t, 180)}-{djb2_base36(t)}"


def node_like_realpath(p: str) -> str:
    """Match Node fs.promises.realpath on Windows (preserves input drive-letter case)."""
    s = str(p)
    rp = os.path.realpath(s)
    m = re.match(r"^([a-zA-Z]:)[/\\]?", s)
    if m and re.match(r"^[a-zA-Z]:", rp):
        rp = m.group(1) + rp[2:]
    return rp


def workspace_key_candidates(cwd: str) -> list[str]:
    t = node_like_realpath(cwd)
    c1 = compress_workspace_path_name(t)
    c2 = compress_workspace_path_name(cwd)
    return [c1] if c1 == c2 else [c1, c2]


def assert_safe_segment(s: str, what: str = "segment") -> str:
    if not s or s != s.strip() or s in (".", "..") or "/" in s or "\\" in s or "\x00" in s:
        raise ValueError(f"invalid {what}: {s!r}")
    if len(s.encode("utf-8")) > 255:
        raise ValueError(f"{what} exceeds 255 bytes")
    return s


def atomic_write_bytes(path: str | os.PathLike, data: bytes, retries: int = 8) -> None:
    path = str(path)
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    tmp = os.path.join(
        os.path.dirname(path),
        f".wbms-{os.getpid()}-{time.time_ns()}.tmp",
    )
    try:
        with open(tmp, "wb") as f:
            f.write(data)
            f.flush()
            try:
                os.fsync(f.fileno())
            except OSError:
                pass
        last_err = None
        for i in range(retries):
            try:
                os.replace(tmp, path)
                return
            except OSError as e:
                last_err = e
                time.sleep(0.05 * (i + 1))
        raise last_err  # type: ignore[misc]
    finally:
        if os.path.exists(tmp):
            with contextlib.suppress(OSError):
                os.unlink(tmp)


def atomic_write_text(path: str | os.PathLike, text: str) -> None:
    atomic_write_bytes(path, text.encode("utf-8"))


def sha256_bytes(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


def sha256_file(path: str | os.PathLike, chunk: int = 1024 * 1024) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while True:
            buf = f.read(chunk)
            if not buf:
                break
            h.update(buf)
    return h.hexdigest()


def is_pid_alive(pid: int) -> bool:
    if not pid or pid <= 0:
        return False
    kernel32 = ctypes.windll.kernel32
    SYNCHRONIZE = 0x00100000
    h = kernel32.OpenProcess(SYNCHRONIZE, False, int(pid))
    if not h:
        return False
    try:
        # WaitForSingleObject returns 0 if signaled (process exited)
        res = kernel32.WaitForSingleObject(h, 0)
        return res == 0x00000102  # WAIT_TIMEOUT -> still running
    finally:
        kernel32.CloseHandle(h)


class NamedMutex:
    """Cross-process Win32 named mutex so concurrent sync passes never overlap."""

    def __init__(self, name: str = r"Local\WorkBuddyMultiSync_SyncMutex"):
        self.name = name
        self.handle = None

    def __enter__(self):
        k32 = ctypes.windll.kernel32
        self.handle = k32.CreateMutexW(None, False, self.name)
        if not self.handle:
            raise OSError("CreateMutexW failed")
        rc = k32.WaitForSingleObject(self.handle, 60000)  # up to 60s
        if rc not in (0x00000000, 0x00000080):  # WAIT_OBJECT_0, WAIT_ABANDONED
            k32.CloseHandle(self.handle)
            self.handle = None
            raise TimeoutError("获取同步互斥锁超时，可能有另一个同步任务正在执行")
        return self

    def __exit__(self, exc_type, exc, tb):
        if self.handle:
            k32 = ctypes.windll.kernel32
            k32.ReleaseMutex(self.handle)
            k32.CloseHandle(self.handle)
            self.handle = None


def norm_cmp(p: str) -> str:
    return os.path.normpath(os.path.abspath(str(p))).lower()


_PROC_CACHE: dict = {"ts": 0.0, "data": None}
_PROC_CACHE_TTL = 1.5


def list_workbuddy_processes(force: bool = False) -> list[dict]:
    """Return all WorkBuddy client processes (full tree including daemons and --type= children).

    Delegates to proc_tree so family-based attribution can see real parent-child links.
    """
    from .proc_tree import list_workbuddy_client_processes

    return list_workbuddy_client_processes(force=force)


def _list_workbuddy_processes_raw() -> list[dict]:
    """Return list of WorkBuddy main-process process dicts with attributed profile info.

    Uses a single CIM query; groups children to their main process so we know exactly
    which userData dir each running instance uses (main process itself omits --user-data-dir).
    """
    ps = (
        "$ps = Get-CimInstance Win32_Process | Where-Object { $_.Name -in @('WorkBuddy.exe','WorkBuddy-app.exe','WorkBuddyAI-app.exe','WorkBuddyAI.exe') }; "
        "$ps | Select-Object ProcessId,ParentProcessId,Name,ExecutablePath,CommandLine | ConvertTo-Json -Compress -Depth 3"
    )
    try:
        CREATE_NO_WINDOW = 0x08000000
        out = subprocess.run(
            ["powershell", "-NoProfile", "-NonInteractive", "-Command", ps],
            capture_output=True,
            text=True,
            timeout=15,
            creationflags=CREATE_NO_WINDOW,
        )
        txt = (out.stdout or "").strip()
        if not txt:
            return []
        data = json.loads(txt)
        if isinstance(data, dict):
            data = [data]
    except Exception:
        return []

    ud_re = re.compile(r'--user-data-dir=(?:"([^"]+)"|([^\s"]+))', re.I)
    proc_by_pid = {p["ProcessId"]: p for p in data if p.get("ProcessId")}
    ud_of_pid = {}
    for p in data:
        cmd = p.get("CommandLine") or ""
        m = ud_re.search(cmd)
        if m:
            ud_of_pid[p["ProcessId"]] = m.group(1) or m.group(2)

    def find_ud_for_main(main_pid: int) -> str | None:
        # direct descendants first (Electron child processes inherit user-data-dir)
        frontier = [main_pid]
        seen = {main_pid}
        while frontier:
            nxt = []
            for pid in list(proc_by_pid):
                if pid in seen:
                    continue
                ppid = proc_by_pid[pid].get("ParentProcessId")
                if ppid in frontier:
                    seen.add(pid)
                    if pid in ud_of_pid:
                        return ud_of_pid[pid]
                    nxt.append(pid)
            if not nxt and frontier == [main_pid]:
                break
            frontier = nxt
        return None

    results = []
    for p in data:
        cmd = p.get("CommandLine") or ""
        if "--type=" in cmd:
            continue  # only main / launcher processes
        exe = p.get("ExecutablePath") or ""
        name = (p.get("Name") or "").lower()
        if not exe and not name:
            continue
        if name == "workbuddyai.exe" and "versions" not in exe.lower():
            # launcher stub (may exit immediately after spawning WorkBuddyAI-app.exe)
            pass
        ud = ud_of_pid.get(p["ProcessId"]) or find_ud_for_main(p["ProcessId"])
        results.append(
            {
                "pid": p["ProcessId"],
                "ppid": p.get("ParentProcessId"),
                "name": p.get("Name"),
                "exe": exe,
                "cmdline": cmd,
                "user_data_dir": ud,
            }
        )
    return results


def close_process_tree_gracefully(pids: list[int], timeout_s: float = 8.0) -> bool:
    """Ask GUI processes to close (WM_CLOSE via CloseMainWindow), fallback taskkill /T."""
    if not pids:
        return True
    alive_str = ",".join(str(int(p)) for p in pids)
    ps = f"Get-Process -Id {alive_str} -ErrorAction SilentlyContinue | ForEach-Object {{ [void]$_.CloseMainWindow() }}"
    subprocess.run(
        ["powershell", "-NoProfile", "-NonInteractive", "-Command", ps],
        capture_output=True,
        creationflags=0x08000000,
        timeout=15,
    )
    deadline = time.time() + timeout_s
    while time.time() < deadline:
        remaining = [p for p in pids if is_pid_alive(p)]
        if not remaining:
            return True
        time.sleep(0.5)
    remaining = [p for p in pids if is_pid_alive(p)]
    for pid in remaining:
        subprocess.run(
            ["taskkill", "/PID", str(pid), "/T"],
            capture_output=True,
            creationflags=0x08000000,
            timeout=10,
        )
    time.sleep(1.2)
    remaining = [p for p in pids if is_pid_alive(p)]
    if remaining:
        # Explicit close action requested by user: final force fallback for tray-resident processes
        for pid in remaining:
            subprocess.run(
                ["taskkill", "/PID", str(pid), "/T", "/F"],
                capture_output=True,
                creationflags=0x08000000,
                timeout=10,
            )
        time.sleep(1.0)
    return not any(is_pid_alive(p) for p in pids)


def resource_dir() -> Path:
    """Directory holding bundled assets (works for PyInstaller onefile and source run)."""
    import sys

    if getattr(sys, "frozen", False):
        meipass = getattr(sys, "_MEIPASS", None)
        if meipass and (Path(meipass) / "assets").is_dir():
            return Path(meipass) / "assets"
        exe_assets = Path(sys.executable).resolve().parent / "assets"
        if exe_assets.is_dir():
            return exe_assets
    here = Path(__file__).resolve().parent
    for cand in (here.parent.parent / "assets", Path(sys.executable).resolve().parent / "assets"):
        if cand.is_dir():
            return cand
    return here / "assets"


def app_home_dir() -> Path:
    local = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
    d = Path(local) / "WorkBuddyMultiSync"
    d.mkdir(parents=True, exist_ok=True)
    for sub in ("backups", "logs", "state"):
        (d / sub).mkdir(parents=True, exist_ok=True)
    return d
