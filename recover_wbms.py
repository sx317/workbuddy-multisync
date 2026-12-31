# -*- coding: utf-8 -*-
"""WorkBuddy MultiSync 找回与体检工具（独立于管理器 exe 运行，双击或命令行均可）。

安全原则：
1. 任何写数据库/覆盖正文操作前，先用 SQLite 在线快照备份整库、复制原 .jsonl 到备份目录；
2. 永不直接覆盖正在使用的整库文件，全部走 SQLite BEGIN IMMEDIATE 事务；
3. 找回被删会话时，将 deleted_at 清空并把 updated_at / last_activity_at 刷新为当前时间，
   使其晚于所有删除墓碑（deleted_at），这样四端同步会把会话恢复而不是再次删除。
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import sqlite3
import sys
import time
from pathlib import Path

# 防止 WorkBuddy 父进程的 PyInstaller 临时 Tcl 路径污染
os.environ.pop("TCL_LIBRARY", None)
os.environ.pop("TK_LIBRARY", None)

HERE = Path(__file__).resolve().parent
for _cand in (HERE / "app_src", HERE.parent / "app_src"):
    if (_cand / "wbms").is_dir():
        sys.path.insert(0, str(_cand))
        break

from wbms.sync_engine import SyncEngine
from wbms.db_util import snapshot_db, write_tx
from wbms.paths import atomic_write_bytes, workspace_key_candidates
from wbms.health import audit_profile, repair_profile
from wbms.jsonl_merge import validate_transcript_text
from wbms.profiles import get_uid

APP_HOME = Path(os.environ.get("LOCALAPPDATA", str(Path.home() / "AppData" / "Local"))) / "WorkBuddyMultiSync"
RECOVER_ROOT = APP_HOME / "restored"


def log(msg: str):
    print(msg, flush=True)


def ts_name() -> str:
    return time.strftime("%Y%m%d_%H%M%S")


def human_ms(ms) -> str:
    try:
        return time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(int(ms) / 1000))
    except Exception:
        return str(ms or "")


def connect_ro(db_path: str):
    uri = "file:" + Path(db_path).as_posix().replace("#", "%23") + "?mode=ro"
    con = sqlite3.connect(uri, uri=True, timeout=10)
    con.row_factory = sqlite3.Row
    return con


def has_col(con, table: str, col: str) -> bool:
    return any(r[1] == col for r in con.execute(f"PRAGMA table_info({table})").fetchall())


def backup_dbs(engine: SyncEngine, tag: str) -> Path:
    d = RECOVER_ROOT / f"{ts_name()}_{tag}" / "db_backup"
    d.mkdir(parents=True, exist_ok=True)
    for k, p in engine.profiles.items():
        if os.path.isfile(p.db_path):
            snapshot_db(p.db_path, str(d / f"{k}_workbuddy.db"))
    log(f"[备份完成] 四端数据库快照已保存到: {d}")
    return d


def collect_rows(engine: SyncEngine, keyword: str = "") -> dict[str, dict]:
    kw = keyword.lower().strip()
    out: dict[str, dict] = {}
    for k, p in engine.profiles.items():
        if not os.path.isfile(p.db_path):
            continue
        try:
            con = connect_ro(p.db_path)
            if not has_col(con, "sessions", "deleted_at"):
                con.close()
                continue
            for r in con.execute(
                "SELECT id, title, custom_title, cwd, user_id, deleted_at, updated_at, last_activity_at FROM sessions"
            ):
                sid = str(r["id"])
                title = str(r["custom_title"] or r["title"] or sid[:8])
                if kw and kw not in title.lower() and kw not in sid.lower():
                    continue
                ent = out.setdefault(sid, {"sid": sid, "title": title, "rows": {}})
                ent["rows"][k] = dict(r)
            con.close()
        except Exception as e:
            log(f"[WARN] 读取 {p.label} 失败: {e}")
    return out


def best_transcript_for(engine: SyncEngine, sid: str, rows: dict) -> str | None:
    """Find the largest structurally-valid transcript across instances and CAS backups."""
    candidates = []
    for k, p in engine.profiles.items():
        r = rows.get(k) or {}
        for l in engine._locate_session_transcripts(p, sid, r.get("cwd") or ""):
            mp, txt = l.get("main_path"), l.get("text")
            if mp and txt and os.path.isfile(mp):
                ok, _ = validate_transcript_text(txt)
                if ok:
                    candidates.append((len(txt), txt))
    # Also check CAS index for jsonl entries of this session
    idx_file = APP_HOME / "state" / "backup_index.json"
    if idx_file.is_file():
        try:
            entries = json.loads(idx_file.read_text(encoding="utf-8")).get("entries", {})
            for key, ent in entries.items():
                parts = key.split("/")
                if len(parts) >= 3 and parts[0] == "jsonl" and parts[2] == sid:
                    cas = APP_HOME / "backups" / "cas" / str(ent.get("last_sha", ""))[:2] / str(ent.get("last_sha", ""))
                    if cas.is_file():
                        txt = cas.read_text(encoding="utf-8", errors="ignore")
                        ok, _ = validate_transcript_text(txt)
                        if ok:
                            candidates.append((len(txt), txt))
        except Exception:
            pass
    if not candidates:
        return None
    candidates.sort(key=lambda x: -x[0])
    return candidates[0][1]


def cmd_check(engine: SyncEngine):
    log("======== 四端只读体检（不修改任何数据） ========")
    for k, p in engine.profiles.items():
        aud = audit_profile(engine, p)
        n_issues = len(aud.get("issues") or [])
        log(f"[{p.label}] db_ok={aud['db_ok']} 会话数={aud['sessions_total']} 健康={aud['healthy']} 问题={n_issues} {aud.get('summary')}")
        for iss in (aud.get("issues") or [])[:10]:
            log(f"    - {iss.get('title')} | {iss.get('codes')} | {str(iss.get('detail'))[:120]}")
    dels = _recent_deletions(10)
    if dels:
        log(f"\n最近 {len(dels)} 条删除审计记录（如需找回请用菜单 2 或 --undelete）:")
        for d in dels:
            log(f"  - {d.get('at')} | {d.get('title') or '(未命名)'} | sid={d.get('sid')}")


def _recent_deletions(n: int = 50) -> list[dict]:
    fp = APP_HOME / "state" / "deletions.jsonl"
    if not fp.is_file():
        return []
    lines = fp.read_text(encoding="utf-8", errors="ignore").splitlines()
    out = []
    for line in reversed(lines):
        try:
            out.append(json.loads(line))
        except Exception:
            pass
        if len(out) >= n:
            break
    return out


def cmd_list_deleted(engine: SyncEngine, keyword: str = ""):
    rows = collect_rows(engine, keyword)
    found = []
    for sid, ent in rows.items():
        live_keys = [k for k, r in ent["rows"].items() if r.get("deleted_at") is None]
        del_keys = [k for k, r in ent["rows"].items() if r.get("deleted_at") is not None]
        if del_keys and not live_keys:
            r0 = ent["rows"][del_keys[0]]
            found.append((int(r0.get("deleted_at") or 0), sid, ent["title"], len(del_keys), len(ent["rows"])))
    found.sort(key=lambda x: -x[0])
    log(f"找到 {len(found)} 个「四端均已被删除（软删除）」的会话" + (f"（筛选: {keyword}）" if keyword else "") + ":")
    for da, sid, title, ndel, ntot in found[:50]:
        log(f"  {human_ms(da)} | {title[:40]} | {sid} | 存在副本 {ntot} 端, 已删 {ndel} 端")
    # Also search backup DB snapshots for sessions that no longer exist as live rows anywhere
    log("\n（提示：若列表为空但记得标题，输入关键词可直接用 --undelete <关键词>，工具会连数据库历史快照一起查找）")
    return found


def cmd_undelete(engine: SyncEngine, keyword: str, assume_yes: bool = False):
    if not keyword.strip():
        log("请提供会话标题关键词或完整会话 ID。")
        return 1
    rows = collect_rows(engine, keyword)
    targets = []
    for sid, ent in rows.items():
        live = any(r.get("deleted_at") is None for r in ent["rows"].values())
        if sid.lower() == keyword.lower() or sid.lower().startswith(keyword.lower()) or not live:
            targets.append((sid, ent))

    # Fallback: look into recent backup DB snapshots if nothing live/deleted-row matched
    extra_from_snapshots = []
    if not targets or all(any(r.get("deleted_at") is None for r in ent["rows"].values()) and sid.lower() not in keyword.lower() for sid, ent in targets):
        extra_from_snapshots = _search_snapshot_dbs(keyword, exclude_sids=set(rows.keys()))

    log(f"匹配到候选会话 {len(targets) + len(extra_from_snapshots)} 个：")
    for sid, ent in targets:
        da = max(int(r.get("deleted_at") or 0) for r in ent["rows"].values())
        live_n = sum(1 for r in ent["rows"].values() if r.get("deleted_at") is None)
        log(f"  - {ent['title']} | {sid} | 当前存活端数={live_n} | 最近删除时间={human_ms(da) if da else '无'}")
    for sid, r, src_db in extra_from_snapshots:
        log(f"  - {r.get('custom_title') or r.get('title') or sid[:8]} | {sid} | 来自历史数据库快照 {Path(src_db).name} (原更新时间 {human_ms(r.get('updated_at'))})")

    if not targets and not extra_from_snapshots:
        log("未找到匹配会话。提示：软删除清空一般保留在 sessions 表里；若已被彻底清理，可打开管理器「对话体检与修复」或使用历史 DB 快照。")
        return 1
    if len(targets) + len(extra_from_snapshots) > 5 and len(keyword) < 12:
        log("匹配结果超过 5 个且关键词较短，为防误恢复请用更精确的标题或完整会话 ID 再试。")
        return 1

    if not assume_yes:
        ans = input("确认恢复以上会话到四端？输入 yes 继续: ").strip()
        if ans != "yes":
            log("已取消。")
            return 0

    backup_dbs(engine, "before_undelete")
    now_ms = int(time.time() * 1000)
    sids_to_sync = []

    # 1. Restore rows already present in sessions tables (clear deleted_at, bump timestamps past tombstones)
    for sid, ent in targets:
        best_txt = best_transcript_for(engine, sid, ent["rows"])
        for k, p in engine.profiles.items():
            r = ent["rows"].get(k)
            if not r:
                continue
            with write_tx(p.db_path, timeout_s=15) as con:
                con.execute(
                    "UPDATE sessions SET deleted_at=NULL, user_id=?, updated_at=?, last_activity_at=? WHERE id=?",
                    (get_uid(p) or r.get("user_id"), now_ms, now_ms, sid),
                )
        sids_to_sync.append(sid)

    # 2. Restore rows that only exist in a historical DB snapshot
    for sid, snap_row, src_db in extra_from_snapshots:
        # Insert into cn-main (and all profiles that have the table) via INSERT OR REPLACE with common columns
        for k, p in engine.profiles.items():
            with write_tx(p.db_path, timeout_s=15) as con:
                cols = [c[1] for c in con.execute("PRAGMA table_info(sessions)").fetchall()]
                common = [c for c in snap_row.keys() if c in cols]
                vals = {c: snap_row[c] for c in common}
                if "deleted_at" in cols:
                    vals["deleted_at"] = None
                if "user_id" in cols:
                    vals["user_id"] = get_uid(p) or vals.get("user_id")
                for tc in ("updated_at", "last_activity_at"):
                    if tc in cols:
                        vals[tc] = now_ms
                if "transport" in cols:
                    vals["transport"] = "local"
                placeholders = ",".join("?" for _ in common)
                con.execute(
                    f"INSERT OR REPLACE INTO sessions ({','.join(common)}) VALUES ({placeholders})",
                    [vals[c] for c in common],
                )
        # Restore transcript from CAS or any instance if available
        best_txt = best_transcript_for(engine, sid, {})
        if best_txt:
            _write_transcript_to_profiles(engine, sid, best_txt)
        sids_to_sync.append(sid)

    # 3. Run targeted full sync so rows, transcripts, tasks, plans propagate to all 4 instances
    for sid in sids_to_sync:
        rep = engine.sync_all(reason="找回被删会话同步", force_full=True, only_session_ids=[sid])
        log(f"[同步] {sid[:8]}... 写入={rep['sessions'].get('sessions_written')} 删除同步={rep['sessions'].get('deleted')} skipped_invalid={rep['sessions'].get('skipped_invalid')}")
    # If transcript still missing somewhere, repair once for all restored sessions
    for p in engine.profiles.values():
        res = repair_profile(engine, p, other_profiles=list(engine.profiles.values()), log=lambda lv, m: None)
        if res["repaired"]:
            log(f"[修复] {p.label} 修复 {res['repaired']} 项（备份目录 {res['backup_dir']}）")
    log("找回完成！请重启对应 WorkBuddy 客户端查看列表。")
    return 0


def _write_transcript_to_profiles(engine: SyncEngine, sid: str, text: str):
    for k, p in engine.profiles.items():
        with connect_ro(p.db_path) as con:
            r = con.execute("SELECT cwd FROM sessions WHERE id=?", (sid,)).fetchone()
        cwd = r["cwd"] if r else ""
        if not cwd:
            continue
        keys = workspace_key_candidates(cwd)
        if not keys:
            continue
        dst = Path(p.projects_dir) / keys[0] / f"{sid}.jsonl"
        dst.parent.mkdir(parents=True, exist_ok=True)
        atomic_write_bytes(str(dst), text.encode("utf-8"))


def _search_snapshot_dbs(keyword: str, exclude_sids: set[str]) -> list[tuple[str, dict, str]]:
    kw = keyword.lower()
    candidates_dirs = []
    bdir = APP_HOME / "backups"
    for sub in ("db", "repairs"):
        p = bdir / sub
        if p.is_dir():
            candidates_dirs.extend(p.rglob("*.db"))
    candidates_dirs.sort(key=lambda f: f.stat().st_mtime if f.exists() else 0, reverse=True)
    found = {}
    seen_sids = set(exclude_sids)
    for dbf in candidates_dirs[:40]:
        try:
            con = connect_ro(str(dbf))
            cols = [c[1] for c in con.execute("PRAGMA table_info(sessions)").fetchall()]
            if "title" not in cols:
                con.close()
                continue
            for r in con.execute("SELECT * FROM sessions"):
                d = dict(r)
                sid = str(d.get("id") or "")
                title = str(d.get("custom_title") or d.get("title") or "")
                if sid in seen_sids or sid in found:
                    continue
                if kw in title.lower() or kw in sid.lower():
                    found[sid] = (sid, d, str(dbf))
            con.close()
        except Exception:
            continue
        if len(found) >= 10:
            break
    out = sorted(found.values(), key=lambda x: -int(x[1].get("updated_at") or 0))
    return out[:10]


def cmd_sync_repair(engine: SyncEngine):
    backup_dbs(engine, "before_sync_repair")
    rep = engine.sync_all(reason="找回工具全量同步", force_full=True)
    log(f"全量同步完成: {json.dumps({k: v for k, v in rep['sessions'].items() if k != 'per_target'}, ensure_ascii=False)}")
    if rep.get("warnings"):
        log("同步提示: " + json.dumps(rep["warnings"], ensure_ascii=False))
    for p in engine.profiles.values():
        res = repair_profile(engine, p, other_profiles=list(engine.profiles.values()), log=lambda lv, m: log(f"[{lv}] {m}"))
        log(f"{p.label}: 修复 {res['repaired']} 项, 未修复 {len(res['unrepaired'])} 项, 备份 {res['backup_dir']}")
    cmd_check(engine)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="WorkBuddy MultiSync 找回与体检工具")
    ap.add_argument("--check", action="store_true", help="只读体检四端（不修改数据）")
    ap.add_argument("--sync-repair", action="store_true", help="全量同步 + 四端体检修复（先备份）")
    ap.add_argument("--list-deleted", action="store_true", help="列出已软删除的会话")
    ap.add_argument("--undelete", metavar="KEYWORD_OR_SID", help="找回指定关键词或会话 ID 的被删会话")
    ap.add_argument("--yes", action="store_true", help="跳过交互确认（配合 --undelete）")
    ap.add_argument("--keyword", default="", help="筛选关键词")
    ap.add_argument("--cleanup-backups", action="store_true", help="立即清理超过保留天数的旧同步备份（绝不动聊天记录）")
    ap.add_argument("--retention-days", type=float, default=0, help="备份保留天数（默认读配置 90 天）")
    ap.add_argument("--dry-run", action="store_true", help="仅预览将清理多少旧备份，不实际删除")
    args = ap.parse_args(argv)

    engine = SyncEngine()
    if args.cleanup_backups:
        from wbms.cleanup import cleanup_old_backups

        days = args.retention_days if args.retention_days > 0 else float(engine.config.get("backup_retention_days", 90) or 90)
        r = cleanup_old_backups(engine.base_dir, retention_days=days, dry_run=args.dry_run)
        tag = "预览（未删除）" if args.dry_run else "已执行"
        log(f"[备份清理 {tag}] 超过 {days:g} 天的旧备份：文件 {r['files_removed']} 个，CAS 过期版本 {r['cas_versions_pruned']} 个，释放约 {r['bytes_freed']/1024/1024:.2f} MB（截止日期 {r['cutoff_date']}；聊天记录与账号库不受影响）")
        return 0
    if args.check:
        cmd_check(engine)
        return 0
    if args.sync_repair:
        cmd_sync_repair(engine)
        return 0
    if args.list_deleted:
        cmd_list_deleted(engine, args.keyword)
        return 0
    if args.undelete:
        return cmd_undelete(engine, args.undelete, assume_yes=args.yes)

    # Interactive menu
    while True:
        print("\n==============================================")
        print("   WorkBuddy MultiSync 找回与体检工具")
        print("==============================================")
        print("  1. 一键找回缺失对话（全量同步 + 体检修复，自动备份）")
        print("  2. 找回被删除的会话（按标题关键词或会话 ID）")
        print("  3. 只读体检四端状态")
        print("  4. 打开备份/找回存放目录（在资源管理器中查看）")
        print("  5. 清理 3 个月前的旧同步备份（先预览数量，确认后清理，不动聊天记录）")
        print("  0. 退出")
        choice = input("请选择 [0-5]: ").strip()
        try:
            if choice == "1":
                cmd_sync_repair(engine)
            elif choice == "2":
                kw = input("请输入会话标题中的几个字（或完整会话 ID）: ").strip()
                if kw:
                    cmd_undelete(engine, kw, assume_yes=False)
            elif choice == "3":
                cmd_check(engine)
            elif choice == "4":
                RECOVER_ROOT.mkdir(parents=True, exist_ok=True)
                os.startfile(str(RECOVER_ROOT))
            elif choice == "5":
                from wbms.cleanup import cleanup_old_backups

                days = float(engine.config.get("backup_retention_days", 90) or 90)
                prev = cleanup_old_backups(engine.base_dir, retention_days=days, dry_run=True)
                log(f"预览：超过 {days:g} 天（{prev['cutoff_date']} 之前）的旧备份文件共 {prev['files_removed']} 个、过期 CAS 历史版本 {prev['cas_versions_pruned']} 个，预计释放 {prev['bytes_freed']/1024/1024:.2f} MB。（绝不会清理聊天记录和账号库）")
                if prev["files_removed"] or prev["cas_versions_pruned"]:
                    if input("确认清理？输入 yes 继续: ").strip() == "yes":
                        r = cleanup_old_backups(engine.base_dir, retention_days=days, dry_run=False)
                        log(f"清理完成：删除文件 {r['files_removed']} 个，释放 {r['bytes_freed']/1024/1024:.2f} MB。")
                    else:
                        log("已取消清理。")
            elif choice == "0":
                return 0
        except Exception as e:
            log(f"操作出错（已有备份保护）: {e}")
        input("\n按回车键继续...")


if __name__ == "__main__":
    sys.exit(main())
