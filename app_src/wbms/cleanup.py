"""Retention cleanup for MultiSync's own backups (default: keep 3 months / 90 days).

Hard safety boundaries:
- NEVER touches any WorkBuddy chat data (config_dir/workbuddy.db, projects/*.jsonl, tasks, plans).
- NEVER touches accounts/ (account vault) or state/deletions.jsonl (deletion audit log).
- Only cleans MultiSync's backup folders under <APP_HOME>/backups/ and <APP_HOME>/restored/,
  plus expired CAS history versions (always keeping at least the latest version per file).
- File age uses max(mtime, ctime) on Windows: st_ctime is file creation time here, so backups
  copied with shutil.copy2 (which preserves old source mtime) are judged by when they were backed up.
"""
from __future__ import annotations

import json
import os
import time
from pathlib import Path

from .paths import atomic_write_text

# Legacy single-file backup folders eligible for age-based cleanup
_FILE_BACKUP_SUBDIRS = ("db", "jsonl", "files", "skills", "archive")
# Timestamped snapshot folders cleaned as whole units only when ALL contents are old
_DIR_BACKUP_SUBDIRS = ("repairs",)

RETENTION_CFG_KEYS = ("auto_clean_old_backups", "backup_retention_days", "last_backup_cleanup_at")


def _ref_age_ts(p: Path) -> float:
    try:
        st = p.stat()
    except OSError:
        return time.time()
    return max(float(st.st_mtime), float(st.st_ctime))


def _iter_tree_files(root: Path):
    if not root.is_dir():
        return
    for dp, _dn, fns in os.walk(root):
        for fn in fns:
            yield Path(dp) / fn


def _remove_empty_dirs(root: Path, dry_run: bool) -> int:
    removed = 0
    if not root.is_dir():
        return 0
    # bottom-up
    for dp, dns, fns in os.walk(root, topdown=False):
        if Path(dp) == root:
            continue
        try:
            if not os.listdir(dp):
                if not dry_run:
                    os.rmdir(dp)
                removed += 1
        except OSError:
            pass
    return removed


def _prune_cas_history(base_dir: Path, cutoff_ts: float, dry_run: bool) -> dict:
    from .backup_store import gc_cas, _load_index, _save_index

    idx = _load_index(base_dir)
    entries = idx.get("entries", {})
    pruned_hist = 0
    new_entries = {}
    for key, ent in entries.items():
        hist = list(ent.get("history") or [])
        keep = []
        for h in hist:
            at_str = h.get("at") or ""
            h_ts = None
            try:
                if at_str:
                    h_ts = time.mktime(time.strptime(at_str, "%Y-%m-%d %H:%M:%S"))
            except Exception:
                h_ts = None
            if h_ts is None:
                # fallback: CAS file age
                sha = str(h.get("sha") or "")
                casf = base_dir / "backups" / "cas" / sha[:2] / sha
                h_ts = _ref_age_ts(casf) if casf.is_file() else time.time()
            is_latest = h is hist[-1]
            if is_latest or h_ts >= cutoff_ts:
                keep.append(h)
            else:
                pruned_hist += 1
        if not keep and ent.get("last_sha"):
            # safety net: synthesize latest entry if only older history existed
            keep = [{
                "sha": ent.get("last_sha"),
                "size": ent.get("last_size", 0),
                "at": ent.get("last_at", ""),
            }]
            ent["history"] = keep
            new_entries[key] = ent
            continue
        if keep:
            ent = dict(ent)
            ent["history"] = keep
            ent["last_sha"] = keep[-1].get("sha") or ent.get("last_sha")
            new_entries[key] = ent

    freed_cas_bytes = 0
    if not dry_run:
        idx["entries"] = new_entries
        _save_index(base_dir, idx)
        freed_cas_bytes = 0
        # Measure freed CAS bytes via gc_cas by wrapping unlink size? gc_cas returns count only.
        # Estimate freed bytes by summing pruned sha sizes not referenced anymore:
        ref_shas = {h.get("sha") for e in new_entries.values() for h in e.get("history", [])}
        ref_shas |= {e.get("last_sha") for e in new_entries.values()}
        removed = gc_cas(base_dir)
    else:
        removed = 0
        ref_shas = set()
        for e in new_entries.values():
            for h in e.get("history", []):
                if h.get("sha"):
                    ref_shas.add(h["sha"])
        for e in entries.values():
            for h in e.get("history", []):
                sha = h.get("sha")
                if sha and sha not in ref_shas:
                    f = base_dir / "backups" / "cas" / sha[:2] / sha
                    if f.is_file():
                        try:
                            freed_cas_bytes += f.stat().st_size
                        except OSError:
                            pass
    return {"cas_versions_pruned": pruned_hist, "cas_blobs_removed": removed, "cas_estimated_bytes": freed_cas_bytes}


def cleanup_old_backups(base_dir: Path | str, retention_days: float = 90.0, dry_run: bool = False) -> dict:
    """Clean MultiSync backups older than retention_days (default 90 days = 3 months)."""
    base_dir = Path(base_dir)
    retention_days = max(7.0, float(retention_days or 90))
    cutoff_ts = time.time() - retention_days * 86400.0
    res = {
        "dry_run": bool(dry_run),
        "retention_days": retention_days,
        "cutoff_date": time.strftime("%Y-%m-%d", time.localtime(cutoff_ts)),
        "files_removed": 0,
        "bytes_freed": 0,
        "details_by_group": {},
    }

    def _rm_file(f: Path, group: str):
        try:
            sz = f.stat().st_size
        except OSError:
            return
        if not dry_run:
            try:
                f.unlink()
            except OSError:
                return
        res["files_removed"] += 1
        res["bytes_freed"] += sz
        g = res["details_by_group"].setdefault(group, 0)
        res["details_by_group"][group] = g + sz

    # 1. Legacy single-file backup folders
    for sub in _FILE_BACKUP_SUBDIRS:
        root = base_dir / "backups" / sub
        for f in list(_iter_tree_files(root) or []):
            if _ref_age_ts(f) < cutoff_ts:
                _rm_file(f, f"backups/{sub}")
        if not dry_run:
            _remove_empty_dirs(root, dry_run)

    # 2. Timestamped snapshot dirs (backups/repairs and restored/) — only remove whole dir if all files old
    for base_root, sub in [(base_dir / "backups", "repairs"), (base_dir, "restored")]:
        root = base_root / sub
        if not root.is_dir():
            continue
        for child in root.iterdir():
            if child.is_dir():
                files = list(_iter_tree_files(child) or [])
                if files and all(_ref_age_ts(f) < cutoff_ts for f in files):
                    for f in files:
                        _rm_file(f, sub)
                    if not dry_run:
                        import shutil
                        shutil.rmtree(child, ignore_errors=True)
            elif child.is_file() and _ref_age_ts(child) < cutoff_ts:
                _rm_file(child, sub)

    # 3. CAS expired versions (keep newest version per file always)
    cas_res = _prune_cas_history(base_dir, cutoff_ts, dry_run=dry_run)
    res["cas_versions_pruned"] = cas_res["cas_versions_pruned"]
    res["cas_blobs_removed"] = cas_res["cas_blobs_removed"]
    res["bytes_freed"] += cas_res.get("cas_estimated_bytes", 0)

    # 4. Audit trail (append-only, small)
    if not dry_run:
        try:
            state_dir = base_dir / "state"
            state_dir.mkdir(parents=True, exist_ok=True)
            with open(state_dir / "cleanup_log.jsonl", "a", encoding="utf-8") as fh:
                fh.write(json.dumps({
                    "at": time.strftime("%Y-%m-%d %H:%M:%S"),
                    "retention_days": retention_days,
                    "files_removed": res["files_removed"],
                    "bytes_freed": res["bytes_freed"],
                    "cas_versions_pruned": res["cas_versions_pruned"],
                }, ensure_ascii=False) + "\n")
        except Exception:
            pass
    return res


def maybe_run_auto_cleanup(base_dir: Path | str, cfg: dict) -> dict | None:
    """Run cleanup at most once per 24h when enabled in config; update config.json timestamp."""
    if not bool(cfg.get("auto_clean_old_backups", True)):
        return None
    now = time.time()
    last_ts = float(cfg.get("last_backup_cleanup_at") or 0)
    if now - last_ts < 86400:
        return None
    days = float(cfg.get("backup_retention_days") or 90)
    res = cleanup_old_backups(base_dir, retention_days=days, dry_run=False)
    # Persist last run timestamp (re-read fresh from disk so GUI options aren't overwritten)
    from .profiles import load_user_config, save_user_config

    fresh = load_user_config()
    fresh["last_backup_cleanup_at"] = now
    save_user_config(fresh)
    cfg["last_backup_cleanup_at"] = now
    return res
