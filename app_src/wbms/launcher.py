"""Launch / close WorkBuddy profiles with official multi-instance env isolation."""
from __future__ import annotations

import os
import subprocess
import time
from typing import Callable, Optional

from .paths import close_process_tree_gracefully, list_workbuddy_processes, norm_cmp
from .profiles import (
    InstanceProfile,
    ensure_clone_home,
    get_nickname,
    get_uid,
    profiles_with_runtime,
)

LogFn = Callable[[str, str], None]

CLONE_DEBUG_PORTS = {"cn-clone": 19321, "ai-clone": 19322}
CLONE_KEYS = ("cn-clone", "ai-clone")


def _noop(level: str, msg: str) -> None:
    pass


def clean_inherited_workbuddy_env(env: dict) -> dict:
    for k in (
        "WORKBUDDY_CONFIG_DIR",
        "CODEBUDDY_CONFIG_DIR",
        "WORKBUDDY_USER_DATA_DIR",
        "WORKBUDDY_INSTANCE_NUMBER",
        "WORKBUDDY_DEEPLINK_SCHEMES",
        "WORKBUDDY_DEEPLINK_SCHEME",
        "WORKBUDDY_APP_NAME",
        "WORKBUDDY_FORCE_NO_INSTANCE_NUMBER",
        "ELECTRON_RUN_AS_NODE",
        "ELECTRON_RENDERER_URL",
    ):
        env.pop(k, None)
    return env


def build_launch_spec(
    p: InstanceProfile,
    debug_port: Optional[int] = None,
) -> tuple[list[str], dict, str]:
    """Return (argv, env, cwd) for launching profile p."""
    env = clean_inherited_workbuddy_env(dict(os.environ))
    cwd = p.work_dir if os.path.isdir(p.work_dir) else os.path.dirname(p.exe_path)
    argv = [p.exe_path]
    if p.is_clone:
        # Official env vars verified in app.asar:
        # WORKBUDDY_CONFIG_DIR / CODEBUDDY_CONFIG_DIR -> config root
        # WORKBUDDY_USER_DATA_DIR -> Electron userData (different dir => separate singleton lock)
        # WORKBUDDY_INSTANCE_NUMBER -> native window/app name suffix "[2]" & instance behavior
        # WORKBUDDY_DEEPLINK_SCHEMES -> unique scheme so clone never hijacks workbuddy:// links
        env["WORKBUDDY_CONFIG_DIR"] = p.config_dir
        env["CODEBUDDY_CONFIG_DIR"] = p.config_dir
        env["WORKBUDDY_USER_DATA_DIR"] = p.user_data_dir
        env["WORKBUDDY_INSTANCE_NUMBER"] = p.instance_number or "2"
        env["WORKBUDDY_DEEPLINK_SCHEMES"] = p.scheme
        argv.append(f"--user-data-dir={p.user_data_dir}")
        # AI 5.12.x stores its credential under <homedir>/AppData/Local/CodeBuddyExtension/...,
        # so the AI clone gets its own isolated home (USERPROFILE/HOME) to keep its own account.
        clone_home = ensure_clone_home(p)
        if clone_home:
            env["USERPROFILE"] = clone_home
            env["HOME"] = clone_home
        port = debug_port if debug_port is not None else CLONE_DEBUG_PORTS.get(p.key)
        if port:
            argv.append(f"--remote-debugging-port={int(port)}")
    else:
        # Original: if it is already running we just focus/ignore; when launching fresh
        # keep native env (no overrides) so it behaves exactly like its own shortcut.
        pass
    return argv, env, cwd


def spawn_profile(
    p: InstanceProfile,
    debug_port: Optional[int] = None,
) -> subprocess.Popen:
    argv, env, cwd = build_launch_spec(p, debug_port=debug_port)
    if not os.path.isfile(p.exe_path):
        raise FileNotFoundError(f"找不到可执行文件: {p.exe_path}")
    creationflags = 0x00000008 | 0x00000200  # DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP
    proc = subprocess.Popen(
        argv,
        cwd=cwd,
        env=env,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        close_fds=True,
        creationflags=creationflags,
    )
    try:
        from .proc_tree import record_launched_pid

        record_launched_pid(p.key, proc.pid)
    except Exception:
        pass
    return proc


def get_profile_pids(p: InstanceProfile, force: bool = False, profiles: Optional[dict] = None) -> list[int]:
    """Verified main-window PIDs for this exact profile only (never daemon children)."""
    from .proc_tree import attribute_processes
    from .profiles import build_profiles

    profs = profiles if profiles is not None else build_profiles()
    if p.key not in profs:
        profs = dict(profs)
        profs[p.key] = p
    procs = list_workbuddy_processes(force=force)
    return list(attribute_processes(profs, procs).get(p.key, {}).get("main_pids") or [])


def same_account_conflict(profiles: dict, clone_key: str, runtime: Optional[dict] = None) -> Optional[dict]:
    """Return conflict info when a same-brand original AND clone are both running the same account."""
    clone = profiles.get(clone_key)
    if clone is None or not clone.is_clone:
        return None
    orig = profiles.get(f"{clone.brand}-main")
    if orig is None:
        return None
    rt = runtime if runtime is not None else profiles_with_runtime(profiles)
    if not rt.get(clone_key, {}).get("running") or not rt.get(orig.key, {}).get("running"):
        return None
    uid_clone = get_uid(clone)
    uid_orig = get_uid(orig)
    if uid_clone and uid_orig and uid_clone == uid_orig:
        return {
            "clone": clone_key,
            "orig": orig.key,
            "uid": uid_clone,
            "nickname": get_nickname(clone) or get_nickname(orig) or uid_clone[:8],
        }
    return None


def launch_profile(
    engine,
    profile_key: str,
    log: LogFn = _noop,
    config: Optional[dict] = None,
    do_sync: bool = True,
) -> dict:
    """Launch a profile (original or clone), optionally syncing first.

    - do_sync=True: same-brand clone gets ensure_clone_ready (env + auth + full sync);
      original gets a quick sync first.
    - do_sync=False: launch immediately without touching sync (for a clone that is
      already up to date, or when the user just wants the window now).
    - Same-account guard: if a same-brand original and clone would both be logged into
      the SAME account, the clone is closed / not launched and a conflict is reported.
    """
    p = engine.profiles[profile_key]
    cfg = config or engine.config
    runtime = profiles_with_runtime(engine.profiles)

    conflict = None
    if cfg.get("dedupe_same_account", False):
        if p.is_clone:
            conflict = same_account_conflict(engine.profiles, profile_key, runtime)
        else:
            ck = f"{p.brand}-clone"
            if ck in engine.profiles:
                conflict = same_account_conflict(engine.profiles, ck, runtime)

    if conflict:
        cp = engine.profiles[conflict["clone"]]
        op = engine.profiles[conflict["orig"]]
        closed = close_profile(engine, conflict["clone"], log, wait_s=6.0)
        if p.is_clone:
            msg = (
                f"{cp.label} 与 {op.label} 登录的是同一个账号「{conflict['nickname']}」，"
                f"两个同时开着会互相抢占登录态导致数据错乱。已自动关闭{cp.label}。"
                f"如需同时使用，请在{cp.label}卡片上点「切换账号…」换一个不同账号。"
            )
            log("WARN", msg)
            return {
                "ok": False,
                "conflict": True,
                "closed_clone": bool(closed),
                "profile": profile_key,
                "message": msg,
            }
        # launching the original: clone was closed, continue launching the original
        log("WARN", f"{cp.label} 与 {op.label} 同为账号「{conflict['nickname']}」，已自动关闭{cp.label}，只保留原版登录")

    if runtime.get(profile_key, {}).get("running"):
        return {"ok": True, "already_running": True, "pids": runtime[profile_key]["pids"], "profile": profile_key}

    res: dict = {}
    if do_sync:
        if p.is_clone:
            res = engine.ensure_clone_ready(profile_key, runtime=runtime)
        else:
            res = {"sync": engine.sync_all(reason=f"启动{p.label}前同步", force_full=False, runtime=runtime)}
    else:
        log("INFO", f"{p.label}: 跳过同步，直接启动（使用现有数据）")

    # Apply this instance's saved personalisation (theme/skin/preferences) right before launch
    try:
        from .personalization import restore_preferences

        if cfg.get("persist_preferences", True):
            restore_preferences(p, log=log, reason="before-launch")
    except Exception:
        pass

    proc = spawn_profile(p)
    log("OK", f"已启动 {p.label}（PID {proc.pid}，独立数据目录 {p.config_dir}）")
    return {
        "ok": True,
        "already_running": False,
        "pid": proc.pid,
        "profile": profile_key,
        "synced": bool(do_sync),
        "prep": res,
        "message": (f"已自动关闭同账号的 {engine.profiles[conflict['clone']].label} 后启动 {p.label}" if conflict else ""),
    }


def launch_with_sync(
    engine,
    profile_key: str,
    log: LogFn = _noop,
    config: Optional[dict] = None,
) -> dict:
    """Sync first, then launch (the default action on every card)."""
    return launch_profile(engine, profile_key, log=log, config=config, do_sync=True)


def launch_without_sync(
    engine,
    profile_key: str,
    log: LogFn = _noop,
    config: Optional[dict] = None,
) -> dict:
    """Launch immediately without syncing."""
    return launch_profile(engine, profile_key, log=log, config=config, do_sync=False)


def close_profile(engine, profile_key: str, log: LogFn = _noop, wait_s: float = 8.0) -> bool:
    p = engine.profiles[profile_key]
    # Save personalisation right before closing so nothing set in this session is lost.
    try:
        from .personalization import capture_preferences

        capture_preferences(p, log=log, reason="before-close")
    except Exception:
        pass
    pids = get_profile_pids(p, force=True, profiles=engine.profiles)
    if not pids:
        try:
            from .proc_tree import clear_launched_pid

            clear_launched_pid(profile_key)
        except Exception:
            pass
        return True
    log("INFO", f"正在温和关闭 {p.label}（PIDs: {', '.join(map(str, pids))}）…")
    ok = close_process_tree_gracefully(pids, timeout_s=wait_s)
    if ok:
        try:
            from .proc_tree import clear_launched_pid

            clear_launched_pid(profile_key)
        except Exception:
            pass
        log("OK", f"{p.label} 已关闭（仅关闭该实例已核实的主进程）")
    else:
        log("WARN", f"{p.label} 未能完全关闭（可能仍在保存或最小化到托盘），请手动退出后重试")
    return ok
