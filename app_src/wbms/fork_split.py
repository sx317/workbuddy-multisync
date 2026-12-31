"""Split divergent cross-instance continuations into separate independent sessions.

User requirement: when two WorkBuddy instances continue the SAME session with different
content, do NOT fold both branches into one interleaved parentId chain. Instead:
  - the main branch (most recently active / brand-main priority) stays on the original sid;
  - each diverging branch becomes its own NEW session (new deterministic session id,
    title suffixed with 「分叉续聊」, independent linear parentId transcript, own plans/tasks
    and child result dirs), then normal sync distributes the new session to all 4 instances.

Safety properties:
- Deterministic new session id (UUIDv5 of orig_sid + branch chain node-id signature), so
  repeated syncs never create duplicates. Existing new_sid in any DB is never re-created.
- Skips sessions currently generating / written within 4s (busy) — never splits mid-stream.
- Backups DB snapshots and replaced .jsonl files into backups/repairs/<ts>_forksplit/ first.
- Never recurses into engine.sync_all (runs inside sync_all's NamedMutex before snapshots).
"""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import sqlite3
import time
import uuid
from pathlib import Path

from .jsonl_merge import (
    _count_unpaired,
    _rewrite_line_paths,
    _ts,
    conversation_request_id,
    is_chain_node,
    parse_jsonl_text,
    validate_transcript_text,
)
from .paths import atomic_write_bytes, workspace_key_candidates
from .db_util import snapshot_db, write_tx
from .profiles import get_uid

ACTIVE_STATUSES = {"working", "running", "streaming", "pending"}


def extract_linear_chain(text: str) -> dict | None:
    """Return root->tip active linear chain for one instance's transcript.

    Tip is chosen as the leaf chain node with latest (timestamp, file order), matching the
    most recently continued branch on that instance.
    """
    objs, raws, err = parse_jsonl_text(text)
    if err or not objs:
        return None
    # Index chain nodes by id (last occurrence wins, matching append-only updates)
    node_by_id: dict[str, tuple[dict, str, int]] = {}
    for i, (o, r) in enumerate(zip(objs, raws)):
        if is_chain_node(o):
            rid = o.get("id")
            if isinstance(rid, str) and rid:
                node_by_id[rid] = (o, r, i)
    if not node_by_id:
        return None
    parent_ids = {
        str(o.get("parentId"))
        for (o, _r, _i) in node_by_id.values()
        if o.get("parentId")
    }
    leaves = [entry for rid, entry in node_by_id.items() if rid not in parent_ids]
    if not leaves:
        leaves = list(node_by_id.values())
    tip_o, _tip_r, _tip_i = max(leaves, key=lambda e: (_ts(e[0], 0.0), e[2]))

    chain_rev = []
    cur: dict | None = tip_o
    seen_ids: set[str] = set()
    while cur is not None:
        rid = cur.get("id")
        if not isinstance(rid, str) or rid in seen_ids:
            break
        seen_ids.add(rid)
        entry = node_by_id.get(rid)
        if entry is None:
            break
        chain_rev.append((entry[0], entry[1]))
        pid = cur.get("parentId")
        cur = node_by_id.get(str(pid))[0] if pid and str(pid) in node_by_id else None
    chain = list(reversed(chain_rev))
    if not chain:
        return None

    # Turn sequence (conversationRequestId groups; fallback per user message)
    turn_keys: list[str] = []
    for o, _r in chain:
        crid = conversation_request_id(o)
        if crid:
            k = f"c:{crid}"
        elif o.get("type") == "message" and o.get("role") == "user":
            k = f"u:{o.get('id')}"
        else:
            k = turn_keys[-1] if turn_keys else f"h:{o.get('id')}"
        if not turn_keys or turn_keys[-1] != k:
            turn_keys.append(k)

    node_ids = [str(o.get("id")) for o, _ in chain]
    sig = hashlib.sha256("\n".join(node_ids).encode("utf-8")).hexdigest()[:16]
    return {"chain": chain, "turn_keys": turn_keys, "sig": sig}


def build_chain_text(chain_info: dict, new_sid: str | None, src_plans_dir: str | None, dst_plans_dir: str | None) -> str:
    """Serialize linear chain records (plus session-meta without parentId) for target session id."""
    out_lines: list[str] = []
    chain = chain_info["chain"]
    first_chain_id = str(chain[0][0].get("id")) if chain else ""
    for idx, (o, raw) in enumerate(chain):
        raw2 = _rewrite_line_paths(raw, new_sid or "", src_plans_dir, dst_plans_dir) if new_sid else _rewrite_line_paths(raw, "", src_plans_dir, dst_plans_dir)
        try:
            o2 = json.loads(raw2)
        except Exception:
            o2 = dict(o)
        if new_sid and "sessionId" in o2:
            o2["sessionId"] = new_sid
        if idx == 0:
            # Root of linear chain must have no parent
            o2.pop("parentId", None)
        raw_clean = json.dumps(o2, ensure_ascii=False).replace("\r", "").replace("\n", "")
        out_lines.append(raw_clean)
    text = "\n".join(out_lines) + ("\n" if out_lines else "")
    return text


def _common_prefix_len(a: list[str], b: list[str]) -> int:
    n = min(len(a), len(b))
    i = 0
    while i < n and a[i] == b[i]:
        i += 1
    return i


def find_real_fork(turn_map: dict[str, list[str]]) -> list[list[str]] | None:
    """Return distinct turn sequences if genuine pairwise divergence exists; else None.

    Genuine fork: two sequences share a prefix of length L, and BOTH have extra turns after L
    (T1[L] != T2[L]). One being merely a prefix of the other is lagging behind, not a fork.
    """
    seqs = list({tuple(v): v for v in turn_map.values() if v}.values())
    if len(seqs) < 2:
        return None
    has_fork = False
    for i in range(len(seqs)):
        for j in range(i + 1, len(seqs)):
            L = _common_prefix_len(seqs[i], seqs[j])
            if L < len(seqs[i]) and L < len(seqs[j]):
                has_fork = True
                break
        if has_fork:
            break
    return seqs if has_fork else None


def split_diverged_forks(engine, cfg: dict, runtime: dict | None = None, log=None, only_set: set | None = None) -> dict:
    log = log or (lambda lv, m: None)
    profiles = engine.profiles
    runtime = runtime or {}
    base_dir = engine.base_dir

    # Collect non-deleted session rows present on >=2 profiles (cross-instance divergence only)
    rows_by_pk: dict[str, dict[str, dict]] = {k: {} for k in profiles}
    for k, p in profiles.items():
        if not os.path.isfile(p.db_path):
            continue
        try:
            con = sqlite3.connect(f"file:{Path(p.db_path).as_posix()}?mode=ro", uri=True, timeout=5)
            con.row_factory = sqlite3.Row
            for r in con.execute("SELECT * FROM sessions WHERE deleted_at IS NULL"):
                rows_by_pk[k][str(r["id"])] = dict(r)
            con.close()
        except Exception:
            continue

    all_sids = set()
    for m in rows_by_pk.values():
        all_sids.update(m.keys())

    # Load previously split sids (original sid already split once -> still allow further forks if NEW divergence appears)
    splits_file = base_dir / "state" / "fork_splits.json"
    hist: list[dict] = []
    if splits_file.is_file():
        try:
            d = json.loads(splits_file.read_text(encoding="utf-8"))
            if isinstance(d.get("splits"), list):
                hist = d["splits"]
        except Exception:
            hist = []
    known_new_sids = {x.get("new_sid") for x in hist if x.get("new_sid")}

    # Check existing new_sids in DBs so we never recreate an already-created split session
    all_existing_ids = set().union(*(set(d.keys()) for d in rows_by_pk.values())) | known_new_sids

    result: dict = {"splits": []}

    for sid in sorted(all_sids):
        if only_set is not None and sid not in only_set:
            continue
        pks_present = [k for k in profiles if sid in rows_by_pk[k]]
        if len(pks_present) < 2:
            continue

        # Skip busy / actively generating sessions on any holding profile
        busy = False
        turn_map: dict[str, list[str]] = {}
        chain_infos: dict[str, dict] = {}
        best_row_by_pk: dict[str, dict] = {}
        texts_by_pk: dict[str, str] = {}
        for k in pks_present:
            p = profiles[k]
            row = rows_by_pk[k][sid]
            best_row_by_pk[k] = row
            running = bool(runtime.get(k, {}).get("running"))
            if row.get("status") and str(row.get("status")) in ACTIVE_STATUSES:
                busy = True
                break
            locs = engine._locate_session_transcripts(p, sid, row.get("cwd") or "")
            texts = []
            newest_mt = 0.0
            for l in locs:
                mp = l.get("main_path")
                if mp and os.path.isfile(mp) and l.get("text"):
                    texts.append(l["text"])
                    try:
                        newest_mt = max(newest_mt, os.path.getmtime(mp))
                    except OSError:
                        pass
            if running and time.time() - newest_mt < 4.0 and newest_mt > 0:
                busy = True
                break
            if not texts:
                continue
            # Use the most recent/largest text for this instance's active chain
            txt = max(texts, key=len)
            ci = extract_linear_chain(txt)
            if not ci:
                continue
            turn_map[k] = ci["turn_keys"]
            chain_infos[k] = ci
            texts_by_pk[k] = txt
        if busy or len(turn_map) < 2:
            continue

        seqs = find_real_fork(turn_map)
        if not seqs:
            continue

        # Shared common prefix across all sequences: instances still sitting ON this prefix
        # have NOT diverged (they are merely lagging behind) and must NOT get their own copy.
        common_L = len(seqs[0])
        for s in seqs[1:]:
            common_L = min(common_L, _common_prefix_len(seqs[0], s))

        # Group profiles by their exact turn sequence (only real branches that advanced past L)
        branches: list[dict] = []
        for seq in seqs:
            if len(seq) <= common_L:
                continue  # lagging copy on common prefix -> follows main branch, no separate conversation
            members = [k for k, t in turn_map.items() if t == seq]
            # Representative member: newest updated_at among members (fallback largest chain)
            rep_pk = max(
                members,
                key=lambda k: (
                    max(int(best_row_by_pk[k].get("updated_at") or 0), int(best_row_by_pk[k].get("last_activity_at") or 0)),
                    len(chain_infos[k]["chain"]),
                ),
            )
            max_act = max(
                max(int(best_row_by_pk[k].get("updated_at") or 0), int(best_row_by_pk[k].get("last_activity_at") or 0))
                for k in members
            )
            branches.append({"seq": seq, "members": members, "rep_pk": rep_pk, "max_act": max_act, "sig": chain_infos[rep_pk]["sig"]})
        if len(branches) < 2:
            continue

        # Main branch choice: prefer one present on a brand original, else most recent activity, else longer chain
        def branch_priority(b):
            on_main = any(k.endswith("-main") for k in b["members"])
            on_cn_main = "cn-main" in b["members"]
            return (1 if on_cn_main else 0, 1 if on_main else 0, b["max_act"], len(b["seq"]))

        branches.sort(key=branch_priority, reverse=True)
        main_b = branches[0]
        other_bs = branches[1:]

        main_rep_pk = main_b["rep_pk"]
        main_ci = chain_infos[main_rep_pk]
        main_p = profiles[main_rep_pk]
        base_row = best_row_by_pk[main_rep_pk]
        cwd = str(base_row.get("cwd") or main_p.config_dir)
        base_title = str(base_row.get("custom_title") or base_row.get("title") or sid[:8])[:60]

        # Build all candidate branch texts first and validate BEFORE writing anything
        prepared: list[dict] = []
        for b in other_bs:
            b_rep_pk = b["rep_pk"]
            b_p = profiles[b_rep_pk]
            b_ci = chain_infos[b_rep_pk]
            new_sid = str(uuid.uuid5(uuid.NAMESPACE_URL, f"wbms-fork-split:{sid}:{b_ci['sig']}"))
            if new_sid in all_existing_ids:
                continue
            b_src_plans = os.path.join(b_p.config_dir, "plans", sid)
            b_dst_plans = os.path.join(b_p.config_dir, "plans", new_sid)
            b_text = build_chain_text(b_ci, new_sid, b_src_plans, b_dst_plans)
            ok, verr = validate_transcript_text(b_text)
            if not ok:
                log("WARN", f"分叉分支校验未通过，跳过拆分以保持原状（sid={sid[:8]}）: {verr}")
                continue
            new_title = f"{base_title}（分叉续聊）"
            prepared.append({"new_sid": new_sid, "new_title": new_title, "text": b_text, "rep_pk": b_rep_pk})

        if not prepared:
            continue

        # Build main branch linear text (keep original sid & paths)
        m_src_plans = os.path.join(main_p.config_dir, "plans", sid)
        main_text = build_chain_text(main_ci, None, m_src_plans, m_src_plans)
        ok_m, verr_m = validate_transcript_text(main_text)
        if not ok_m:
            log("WARN", f"分叉主线文本校验未通过，本轮跳过拆分以保护数据（sid={sid[:8]}）: {verr_m}")
            continue

        # --- All validations passed: backup first, then write -------------------------
        broot = Path(engine.backups_root) / "repairs" / (time.strftime("%Y%m%d_%H%M%S") + f"_fork_{sid[:8]}")
        broot.mkdir(parents=True, exist_ok=True)
        now_ms = int(time.time() * 1000)

        # 1) Write each diverging branch as its own new session on its representative profile
        for item in prepared:
            new_sid = item["new_sid"]
            p_rep = profiles[item["rep_pk"]]
            snapshot_db(p_rep.db_path, str(broot / f"{p_rep.key}_before_insert.db"))
            new_text = item["text"]

            with write_tx(p_rep.db_path, timeout_s=15) as con:
                cols_info = con.execute("PRAGMA table_info(sessions)").fetchall()
                cols = [r[1] for r in cols_info]
                notnull_info = {r[1]: (r[3], r[4]) for r in cols_info}
                src_row = dict(rows_by_pk[item["rep_pk"]][sid])
                row = {c: src_row.get(c) for c in cols if c in src_row}
                row["id"] = new_sid
                if "user_id" in cols:
                    row["user_id"] = get_uid(p_rep) or row.get("user_id")
                if "title" in cols:
                    row["title"] = item["new_title"]
                if "custom_title" in cols:
                    row["custom_title"] = item["new_title"]
                if "transport" in cols:
                    row["transport"] = "local"
                if "deleted_at" in cols:
                    row["deleted_at"] = None
                if "status" in cols and str(row.get("status") or "") in ACTIVE_STATUSES:
                    row["status"] = "completed"
                for tc in ("created_at", "updated_at", "last_activity_at"):
                    if tc in cols:
                        row[tc] = now_ms
                for c in ("project_id", "buddy_snapshot_id", "buddy_binding_json"):
                    if c in cols:
                        row[c] = None
                # space_id: clear orphan space to keep in main list
                if "space_id" in cols:
                    row["space_id"] = None
                for c in cols:
                    if c not in row and notnull_info.get(c, (0, None))[0] and notnull_info.get(c, (0, None))[1] is None:
                        row[c] = 0 if c in ("unread", "is_playground", "is_background_automation", "use_sandbox_cli") else ""
                use_cols = [c for c in cols if c in row]
                con.execute(
                    f"INSERT INTO sessions ({', '.join(chr(34)+c+chr(34) for c in use_cols)}) VALUES ({', '.join('?' for _ in use_cols)})",
                    [row[c] for c in use_cols],
                )

            keys = workspace_key_candidates(cwd)
            proj_key = keys[0] if keys else hashlib.md5(cwd.encode("utf-8")).hexdigest()
            dst_dir = Path(p_rep.projects_dir) / proj_key
            dst_dir.mkdir(parents=True, exist_ok=True)
            atomic_write_bytes(str(dst_dir / f"{new_sid}.jsonl"), new_text.encode("utf-8"))
            atomic_write_bytes(str(dst_dir / f"{new_sid}.acp-session.json"), json.dumps({"acpSessionId": new_sid}).encode("utf-8"))

            # Copy plans/tasks and child session dir so companion files sync under new_sid
            for sub in ("plans", "tasks"):
                sdir = Path(p_rep.config_dir) / sub / sid
                ddir = Path(p_rep.config_dir) / sub / new_sid
                if sdir.is_dir() and not ddir.exists():
                    shutil.copytree(sdir, ddir)
            for l in engine._locate_session_transcripts(p_rep, sid, cwd):
                pdir = Path(l["project_dir"])
                child_s = pdir / sid
                child_d = pdir / new_sid
                if child_s.is_dir() and not child_d.exists():
                    shutil.copytree(child_s, child_d)
            engine.sync_cache.drop(new_sid)

        # 2) Unify original sid across all 4 profiles to main branch linear chain (no remaining fork on sid)
        for k, p in profiles.items():
            if not os.path.isfile(p.db_path):
                continue
            snapshot_db(p.db_path, str(broot / f"{k}_before_unify.db"))
            locs = engine._locate_session_transcripts(p, sid, rows_by_pk[k].get(sid, {}).get("cwd") or cwd)
            keys = workspace_key_candidates(cwd)
            tdirs = []
            if keys:
                tdirs.append(Path(p.projects_dir) / keys[0])
            for l in locs:
                d = Path(l["project_dir"])
                if d not in tdirs:
                    tdirs.append(d)
            for d in tdirs:
                dst = d / f"{sid}.jsonl"
                d.mkdir(parents=True, exist_ok=True)
                if dst.is_file():
                    shutil.copy2(dst, broot / f"{sid}.{p.key}_{abs(hash(str(d))) % 100000}.jsonl.bak")
                atomic_write_bytes(str(dst), main_text.encode("utf-8"))
            with write_tx(p.db_path, timeout_s=15) as con:
                con.execute("UPDATE sessions SET updated_at=?, last_activity_at=? WHERE id=? AND deleted_at IS NULL", (now_ms, now_ms, sid))
            engine.sync_cache.drop(sid)

        # Persist mapping record for traceability / rollback
        rec_entry = {
            "at": time.strftime("%Y-%m-%d %H:%M:%S"),
            "orig_sid": sid,
            "base_title": base_title,
            "main_source": main_rep_pk,
            "branches": [{"new_sid": x["new_sid"], "title": x["new_title"], "source": x["rep_pk"]} for x in prepared],
            "backup_dir": str(broot),
        }
        hist.append(rec_entry)
        result["splits"].append(rec_entry)
        all_existing_ids.update(x["new_sid"] for x in prepared)
        log("OK", f"分叉拆分：会话「{base_title}」在不同实例里聊出了不同内容，已保留主线在原对话，另拆出 {len(prepared)} 个独立新对话「{prepared[0]['new_title']}」（原文件已备份 {broot.name}）")

    if result["splits"]:
        splits_file.parent.mkdir(parents=True, exist_ok=True)
        tmp = splits_file.with_suffix(".tmp")
        tmp.write_text(json.dumps({"splits": hist}, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, splits_file)
    return result
