"""Regression tests: exact instance process attribution & fork mode switch."""
from __future__ import annotations

import json
import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "app_src"))

from wbms.profiles import InstanceProfile
from wbms.proc_tree import attribute_processes, load_launched_pids, record_launched_pid, clear_launched_pid


def make_profile(key: str, kind: str, brand: str) -> InstanceProfile:
    root = Path(r"C:\fake") / key
    exe = root / ("versions/5.13.4/WorkBuddyAI-app.exe" if brand == "ai" else "versions/5.13.2/WorkBuddy-app.exe")
    cfg = root / "cfg"
    return InstanceProfile(
        key=key, label=key, brand=brand, kind=kind,
        exe_path=str(exe), work_dir=str(exe.parent), config_dir=str(cfg),
        user_data_dir=str(cfg / "app"), auth_id="workbuddy-desktop-ai" if brand == "ai" else "workbuddy-desktop",
        scheme="workbuddy2://" if brand == "cn" and kind == "clone" else "workbuddy://",
        instance_number="2" if kind == "clone" else "",
    )


PROFILES = {k: make_profile(k, "original" if k.endswith("main") else "clone", "ai" if k.startswith("ai") else "cn")
            for k in ("cn-main", "cn-clone", "ai-main", "ai-clone")}


def run_tests():
    # Case 1: exact live scenario from 2026-12-30 — ONLY two clones running, each with a daemon child
    # without --user-data-dir. Originals are NOT running.
    procs = [
        # cn-clone tree (root 34784, PPID=999 explorer/manager outside WB)
        {"pid": 34784, "ppid": 999, "name": "WorkBuddy-app.exe", "exe": PROFILES["cn-clone"].exe_path,
         "cmdline": f"{PROFILES['cn-clone'].exe_path} --user-data-dir={PROFILES['cn-clone'].user_data_dir} --remote-debugging-port=19321"},
        {"pid": 10428, "ppid": 34784, "name": "WorkBuddy-app.exe", "exe": PROFILES["cn-clone"].exe_path,
         "cmdline": f"{PROFILES['cn-clone'].exe_path} --disable-warning=ExperimentalWarning resources/app.asar/main/daemon-app-server-entry.js --stdio"},
        {"pid": 12080, "ppid": 34784, "name": "WorkBuddy-app.exe", "exe": PROFILES["cn-clone"].exe_path,
         "cmdline": f"{PROFILES['cn-clone'].exe_path} --type=renderer --user-data-dir={PROFILES['cn-clone'].user_data_dir}"},
        # ai-clone tree (root 18928, daemon 19760 without ud)
        {"pid": 18928, "ppid": 999, "name": "WorkBuddyAI-app.exe", "exe": PROFILES["ai-clone"].exe_path,
         "cmdline": f"{PROFILES['ai-clone'].exe_path} --user-data-dir={PROFILES['ai-clone'].user_data_dir} --remote-debugging-port=19322"},
        {"pid": 19760, "ppid": 18928, "name": "WorkBuddyAI-app.exe", "exe": PROFILES["ai-clone"].exe_path,
         "cmdline": f"{PROFILES['ai-clone'].exe_path} resources/app.asar/main/daemon-app-server-entry.js --stdio"},
    ]
    r = attribute_processes(PROFILES, procs)
    assert r["cn-main"]["running"] is False and r["cn-main"]["main_pids"] == [], r["cn-main"]
    assert r["ai-main"]["running"] is False and r["ai-main"]["main_pids"] == [], r["ai-main"]
    assert r["cn-clone"]["main_pids"] == [34784], r["cn-clone"]
    assert r["ai-clone"]["main_pids"] == [18928], r["ai-clone"]
    assert 10428 in r["cn-clone"]["family_pids"] and 10428 not in r["cn-main"]["main_pids"]
    assert 19760 in r["ai-clone"]["family_pids"] and 19760 not in r["ai-main"]["main_pids"]
    print("  [1] 只开两个分身、daemon 无 --user-data-dir：原版不误判运行、daemon 不串号 ✓")

    # Case 2: also add original launched from top-level launcher stub (WorkBuddy.exe -> versions/.../WorkBuddy-app.exe)
    procs2 = list(procs) + [
        {"pid": 5000, "ppid": 888, "name": "WorkBuddy.exe", "exe": r"C:\fake\cn-main\WorkBuddy.exe",
         "cmdline": r"C:\fake\cn-main\WorkBuddy.exe"},
        {"pid": 5001, "ppid": 5000, "name": "WorkBuddy-app.exe", "exe": PROFILES["cn-main"].exe_path,
         "cmdline": f"{PROFILES['cn-main'].exe_path}"},
    ]
    r2 = attribute_processes(PROFILES, procs2)
    assert r2["cn-main"]["running"] is True and r2["cn-main"]["main_pids"] == [5001], r2["cn-main"]
    assert 5001 not in r2["cn-clone"]["main_pids"] and 34784 not in r2["cn-main"]["main_pids"]
    assert r2["ai-main"]["running"] is False, r2["ai-main"]
    print("  [2] 再开国内原版（顶层启动器拉起的版本化主进程）：精确归属原版，与分身互不重叠 ✓")

    # Case 3: orphaned daemon family (no main process in family) must not count as running instance
    procs3 = list(procs2) + [
        {"pid": 6001, "ppid": 88888, "name": "WorkBuddy-app.exe", "exe": PROFILES["ai-main"].exe_path,
         "cmdline": f"{PROFILES['ai-main'].exe_path} resources/app.asar/main/daemon-app-server-entry.js --stdio"},
    ]
    r3 = attribute_processes(PROFILES, procs3)
    assert r3["ai-main"]["running"] is False and 6001 not in r3["ai-main"]["main_pids"]
    print("  [3] 孤儿后台 daemon 家族不算运行实例 ✓")

    # Case 4: legacy merge mode when split_forks=False (unit check via SyncEngine config override)
    import sqlite3, time
    from wbms.sync_engine import SyncEngine
    from wbms.jsonl_merge import validate_transcript_text

    with tempfile.TemporaryDirectory(prefix="wbms_fork_off_") as td:
        tdp = Path(td)
        # Build 4 minimal profiles in temp dirs
        tprofs = {}
        for key, brand, kind in [("cn-main", "cn", "original"), ("cn-clone", "cn", "clone"), ("ai-main", "ai", "original"), ("ai-clone", "ai", "clone")]:
            cdir = tdp / key
            for sub in ("projects", "skills", "plans", "tasks"):
                (cdir / sub).mkdir(parents=True, exist_ok=True)
            (cdir / "keyblob").write_bytes(b"k" * 32)
            tprofs[key] = InstanceProfile(
                key=key, label=key, brand=brand, kind=kind,
                exe_path=str(tdp / f"{key}.exe"), work_dir=str(tdp), config_dir=str(cdir),
                user_data_dir=str(cdir / "app"), auth_id="workbuddy-desktop", scheme="workbuddy://",
            )
        # Minimal sessions table
        for p in tprofs.values():
            con = sqlite3.connect(p.db_path)
            con.execute("""CREATE TABLE sessions (
                id TEXT PRIMARY KEY, cwd TEXT, user_id TEXT, title TEXT, custom_title TEXT,
                status TEXT DEFAULT 'completed', created_at INTEGER, updated_at INTEGER,
                last_activity_at INTEGER, deleted_at INTEGER, transport TEXT, model TEXT, context_window INTEGER
            )""")
            cwd = str(tdp / "work")
            Path(cwd).mkdir(exist_ok=True)
            con.execute("INSERT INTO sessions (id,cwd,user_id,title,status,created_at,updated_at,last_activity_at) VALUES (?,?,?,?,?,?,?,?)",
                        ("s1", cwd, "u1", "测试对话", "completed", 1000, 2000, 2000))
            con.commit()
            con.close()
        engine = SyncEngine(profiles=tprofs, base_dir=str(tdp / "appdata"), config={
            "cross_brand": True, "sync_mode": "manual", "delete_missing_cwd": False,
            "split_forks": False, "incremental_sync": False, "sync_cloud_mapping": False,
            "sync_workspaces": False, "auth_mode": "independent", "persist_preferences": False,
        })
        # Seed a shared linear conversation with turn 1 on all 4
        cwd = str(tdp / "work")
        from wbms.paths import workspace_key_candidates
        wkey = workspace_key_candidates(cwd)[0]

        def turn(reqid, uid, parent, text, ts):
            return json.dumps({"type": "message", "id": uid, "parentId": parent, "role": "user", "content": text,
                               "sessionId": "s1", "timestamp": str(ts), "providerData": {"conversationRequestId": reqid}}, ensure_ascii=False) + "\n"

        base_t = turn("r1", "m1", None, "第一轮", 1000)
        for p in tprofs.values():
            d = Path(p.projects_dir) / wkey
            d.mkdir(parents=True, exist_ok=True)
            (d / "s1.jsonl").write_text(base_t, encoding="utf-8")

        # Diverge A and B on two profiles with differing timestamps
        ta = base_t + turn("ra", "ma1", "m1", "分支A内容", 3000)
        tb = base_t + turn("rb", "mb1", "m1", "分支B内容", 4000)
        for k, t in [("cn-clone", ta), ("ai-main", tb), ("cn-main", tb), ("ai-clone", tb)]:
            (Path(tprofs[k].projects_dir) / wkey / "s1.jsonl").write_text(t, encoding="utf-8")

        # (a) split_forks=False -> merges both A and B into one transcript
        engine.config["split_forks"] = False
        rep_m = engine.sync_all(reason="legacy-merge-test", runtime={k: {"running": False} for k in tprofs}, force_full=True)
        assert not rep_m["errors"], rep_m["errors"]
        txt_m = (Path(tprofs["cn-main"].projects_dir) / wkey / "s1.jsonl").read_text(encoding="utf-8")
        ok_m, _ = validate_transcript_text(txt_m)
        assert ok_m and "分支A内容" in txt_m and "分支B内容" in txt_m, "split_forks=False should merge both branches"
        print("  [4] 开关关闭（split_forks=False）时仍走兼容合并，保留两支内容 ✓")

    print("ALL PROC & FORK REGRESSION TESTS PASSED")


if __name__ == "__main__":
    run_tests()
