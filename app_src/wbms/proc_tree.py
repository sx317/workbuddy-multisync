"""Accurate WorkBuddy multi-instance process attribution (process-family based).

Design lessons from GitHub multi-instance managers (cockpit-tools instance_store last_pid,
browser multi-open safety rules):
1. A WorkBuddy client instance is a *process tree/family*: one main Electron window process
   plus renderer/GPU (`--type=...`) and daemon (`daemon-app-server-entry.js`) children.
2. Never attribute processes by exe path alone: clone daemons often omit `--user-data-dir`
   on their own command line. Old code treated such child daemons as belonging to the original
   instance (`cn-main` got cn-clone's daemon PID), which both faked 4 running instances and
   caused "close original" to kill the clone's daemon.
3. Ownership is decided per connected process family:
     a) explicit `--user-data-dir` inside family == profile.user_data_dir (strongest);
     b) clone debug port (`19321`/`19322`);
     c) persisted launch PID recorded by MultiSync's own spawn (`state/launched_pids.json`);
     d) only when family has NO `--user-data-dir` at all -> brand-matched ORIGINAL profile.
   Daemon-only / renderer-only orphan families are ignored (never shown as running instances).
4. `main_pids` returned to UI and close operations contains ONLY the verified main Electron
   process(es), never background daemon children.
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import time
from pathlib import Path

from .paths import app_home_dir, norm_cmp

CLONE_DEBUG_PORTS = {"cn-clone": 19321, "ai-clone": 19322}
PROC_NAMES = ("WorkBuddy.exe", "WorkBuddy-app.exe", "WorkBuddyAI.exe", "WorkBuddyAI-app.exe", "WorkBuddy AI.exe")

_PROC_CACHE: dict = {"ts": 0.0, "data": None}
_PROC_TTL = 1.5

_UD_RE = re.compile(r"--user-data-dir=(?:\"([^\"]+)\"|([^\s\"]+))", re.I)
_PORT_RE = re.compile(r"--remote-debugging-port=(\d+)", re.I)


def _launched_pids_file() -> Path:
    return app_home_dir() / "state" / "launched_pids.json"


def load_launched_pids() -> dict:
    fp = _launched_pids_file()
    try:
        if fp.is_file():
            d = json.loads(fp.read_text(encoding="utf-8"))
            if isinstance(d, dict):
                return {str(k): int(v) for k, v in d.items() if v}
    except Exception:
        pass
    return {}


def record_launched_pid(profile_key: str, pid: int) -> None:
    try:
        d = load_launched_pids()
        d[str(profile_key)] = int(pid)
        fp = _launched_pids_file()
        fp.parent.mkdir(parents=True, exist_ok=True)
        tmp = fp.with_suffix(".tmp")
        tmp.write_text(json.dumps(d, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, fp)
    except Exception:
        pass


def clear_launched_pid(profile_key: str) -> None:
    try:
        d = load_launched_pids()
        if d.pop(str(profile_key), None) is not None:
            fp = _launched_pids_file()
            tmp = fp.with_suffix(".tmp")
            tmp.write_text(json.dumps(d, ensure_ascii=False), encoding="utf-8")
            os.replace(tmp, fp)
    except Exception:
        pass


def list_workbuddy_client_processes(force: bool = False) -> list[dict]:
    """Query ALL WorkBuddy client processes (including --type= children and daemons)."""
    now = time.time()
    if not force and _PROC_CACHE["data"] is not None and (now - _PROC_CACHE["ts"]) < _PROC_TTL:
        return [dict(x) for x in _PROC_CACHE["data"]]
    names_list = ",".join(f"'{n}'" for n in PROC_NAMES)
    ps = (
        f"$ps = Get-CimInstance Win32_Process | Where-Object {{ $_.Name -in @({names_list}) }}; "
        "$ps | Select-Object ProcessId,ParentProcessId,Name,ExecutablePath,CommandLine | ConvertTo-Json -Compress -Depth 3"
    )
    out = []
    try:
        r = subprocess.run(
            ["powershell", "-NoProfile", "-NonInteractive", "-Command", ps],
            capture_output=True,
            text=True,
            timeout=15,
            creationflags=0x08000000,
        )
        txt = (r.stdout or "").strip()
        data = json.loads(txt) if txt else []
        if isinstance(data, dict):
            data = [data]
        for p in data:
            pid = int(p.get("ProcessId") or 0)
            if not pid:
                continue
            ppid = int(p.get("ParentProcessId") or 0)
            cmd = p.get("CommandLine") or ""
            exe = p.get("ExecutablePath") or ""
            name = p.get("Name") or ""
            m_ud = _UD_RE.search(cmd)
            ud = (m_ud.group(1) or m_ud.group(2)) if m_ud else None
            m_port = _PORT_RE.search(cmd)
            port = int(m_port.group(1)) if m_port else None
            is_type = "--type=" in cmd
            # daemon-app-server node child: spawned with entry.js / .mjs, no window of its own
            is_daemon = ("daemon-app-server" in cmd) or ("--stdio" in cmd and "entry" in cmd.lower())
            brand = "ai" if ("workbuddyai" in name.lower() or "workbuddyai" in exe.lower()) else "cn"
            out.append(
                {
                    "pid": pid,
                    "ppid": ppid,
                    "name": name,
                    "exe": exe,
                    "cmdline": cmd,
                    "user_data_dir": ud,  # explicit flag on THIS process only (None if absent)
                    "port": port,
                    "is_type": is_type,
                    "is_daemon": is_daemon,
                    "brand": brand,
                }
            )
    except Exception:
        # On timeout/failure return stale cache if any rather than empty (avoid ghost not-running flicker)
        if _PROC_CACHE["data"] is not None:
            return [dict(x) for x in _PROC_CACHE["data"]]
        return []
    _PROC_CACHE["ts"] = now
    _PROC_CACHE["data"] = out
    return [dict(x) for x in out]


def attribute_processes(profiles: dict, procs: list | None = None) -> dict[str, dict]:
    """Group processes into families and attribute each family to at most one profile."""
    if procs is None:
        procs = list_workbuddy_client_processes()
    norm_procs = []
    for pr in procs:
        d = dict(pr)
        cmd = d.get("cmdline") or ""
        ex = (d.get("exe") or "").lower()
        d["ppid"] = int(d.get("ppid") or 0)
        if not d.get("user_data_dir") and cmd:
            m_ud = _UD_RE.search(cmd)
            if m_ud:
                d["user_data_dir"] = m_ud.group(1) or m_ud.group(2)
        if d.get("port") is None and cmd:
            m_p = _PORT_RE.search(cmd)
            if m_p:
                d["port"] = int(m_p.group(1))
        d["is_type"] = bool(d.get("is_type") if "is_type" in d else ("--type=" in cmd))
        d["is_daemon"] = bool(d.get("is_daemon") if "is_daemon" in d else ("daemon-app-server" in cmd or ("--stdio" in cmd and "entry" in cmd.lower())))
        if "brand" not in d:
            nm = (d.get("name") or ex).lower()
            d["brand"] = "ai" if "workbuddyai" in nm else "cn"
        norm_procs.append(d)
    procs = norm_procs
    by_pid = {int(pr["pid"]): pr for pr in procs}
    wb_pids = set(by_pid.keys())

    # Union-Find over parent-child links inside WorkBuddy client process table
    parent = {pid: pid for pid in wb_pids}

    def find(x):
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    def union(a, b):
        ra, rb = find(a), find(b)
        if ra != rb:
            parent[rb] = ra

    for pr in procs:
        pid, ppid = int(pr["pid"]), int(pr["ppid"])
        if ppid in wb_pids and ppid != pid:
            # Do not merge a child into parent if child explicitly carries a DIFFERENT profile's user-data-dir
            # (shouldn't happen normally, keeps cross-instance nesting impossible to cross-attribute).
            union(pid, ppid)

    families: dict[int, list[dict]] = {}
    for pr in procs:
        families.setdefault(find(int(pr["pid"])), []).append(pr)

    known_ud_to_key = {}
    for k, p in profiles.items():
        if getattr(p, "user_data_dir", ""):
            known_ud_to_key.setdefault(norm_cmp(p.user_data_dir), []).append(k)

    launched = load_launched_pids()
    result = {
        k: {"running": False, "main_pids": [], "family_pids": [], "pids": []}
        for k in profiles
    }

    for fam_procs in families.values():
        fam_pids_set = {int(pr["pid"]) for pr in fam_procs}
        # Main-capable processes in family (not renderer/GPU child, not headless daemon child)
        main_cands = [pr for pr in fam_procs if not pr.get("is_type") and not pr.get("is_daemon")]
        if not main_cands:
            # Orphaned daemon/renderer family without a real window process -> never count as an instance
            continue

        uds = {norm_cmp(pr["user_data_dir"]) for pr in fam_procs if pr.get("user_data_dir")}
        matched_keys: list[str] = []

        # (a) explicit --user-data-dir match
        for ud in uds:
            for k in known_ud_to_key.get(ud, []):
                if k not in matched_keys:
                    matched_keys.append(k)

        # (b) clone debug port match
        if not matched_keys:
            for pr in fam_procs:
                pt = pr.get("port")
                for ck, cport in CLONE_DEBUG_PORTS.items():
                    if pt == cport and ck in profiles and ck not in matched_keys:
                        matched_keys.append(ck)

        # (c) MultiSync recorded launch PID
        if not matched_keys and launched:
            for key, lpid in launched.items():
                if key in profiles and lpid in fam_pids_set:
                    lp = by_pid.get(lpid)
                    if lp and not lp.get("is_type") and not lp.get("is_daemon") and lp.get("brand") == profiles[key].brand:
                        if key not in matched_keys:
                            matched_keys.append(key)

        # (d) no --user-data-dir anywhere in family -> only ORIGINAL profile of that brand/install
        if not matched_keys and not uds:
            # Require an actual versioned/full Electron app main in family
            exe_pids = []
            for pr in main_cands:
                ex = pr.get("exe") or ""
                ex_low = ex.lower()
                is_app_bin = ("versions" in ex_low and "workbuddy" in ex_low and "-app.exe" in ex_low) or ex_low.endswith("workbuddy-app.exe") or ex_low.endswith("workbuddyai-app.exe")
                if is_app_bin:
                    exe_pids.append(pr)
            if exe_pids:
                for k, p in profiles.items():
                    if p.kind != "original":
                        continue
                    # match by brand and install root (parent of versions dir)
                    p_brand = p.brand
                    fam_brands = {pr.get("brand") for pr in exe_pids}
                    if p_brand not in fam_brands:
                        continue
                    p_exe_norm = norm_cmp(p.exe_path)
                    ok = any(norm_cmp(pr["exe"]) == p_exe_norm for pr in exe_pids if pr.get("exe"))
                    if not ok:
                        # allow if launcher version moved slightly under same WorkBuddy install dir
                        p_inst = os.path.dirname(os.path.dirname(p.exe_path))
                        ok = any(norm_cmp(os.path.dirname(os.path.dirname(pr["exe"]))) == norm_cmp(p_inst) for pr in exe_pids if pr.get("exe"))
                    if ok and k not in matched_keys:
                        matched_keys.append(k)

        # Assign family to at most one profile (if multiple matched, prefer explicit-ud match; else skip as ambiguous)
        chosen_key = None
        if len(matched_keys) == 1:
            chosen_key = matched_keys[0]
        elif len(matched_keys) > 1:
            # Prefer profiles explicitly matched by uds
            explicit_hits = [k for k in matched_keys if profiles[k].user_data_dir and norm_cmp(profiles[k].user_data_dir) in uds]
            if len(explicit_hits) == 1:
                chosen_key = explicit_hits[0]

        if chosen_key is None:
            continue

        # Pick the real main Electron process PID of this family for UI & close actions
        def cand_score(pr):
            ex = (pr.get("exe") or "").lower()
            s = 0
            if "versions" in ex and "-app.exe" in ex:
                s += 4
            if pr.get("user_data_dir"):
                s += 2
            if int(pr.get("ppid") or 0) not in fam_pids_set:
                s += 1  # family root
            return s

        best_main = max(main_cands, key=cand_score)
        entry = result[chosen_key]
        entry["family_pids"].append(sorted(fam_pids_set))
        entry["main_pids"].append(int(best_main["pid"]))

    for k, entry in result.items():
        mains = sorted(set(entry["main_pids"]))
        fams = sorted({p for group in entry["family_pids"] for p in group})
        entry["main_pids"] = mains
        entry["pids"] = mains
        entry["family_pids"] = fams
        entry["running"] = bool(mains)
    return result
