"""Background sync daemon: process start/exit detection + periodic safe sync."""
from __future__ import annotations

import os
import threading
import time
from typing import Callable, Optional

from .paths import list_workbuddy_processes, norm_cmp
from .profiles import get_nickname, get_uid, profiles_with_runtime

LogFn = Callable[[str, str], None]
StatusFn = Callable[[dict], None]


def _noop_log(level: str, msg: str) -> None:
    pass


def _noop_status(status: dict) -> None:
    pass


def runtime_from_processes(profiles: dict, procs: list[dict]) -> dict:
    """Build runtime dict {key: {running, pids}} from family attribution (no cross-talk)."""
    from .proc_tree import attribute_processes

    attr = attribute_processes(profiles, procs)
    out = {}
    for k in profiles:
        a = attr.get(k, {})
        mains = sorted(set(int(x) for x in (a.get("main_pids") or [])))
        out[k] = {"running": bool(mains), "pids": mains, "family_pids": list(a.get("family_pids") or [])}
    return out


class SyncDaemon:
    def __init__(
        self,
        engine,
        config: dict,
        on_log: Optional[LogFn] = None,
        on_status: Optional[StatusFn] = None,
        proc_poll_interval: float = 5.0,
    ):
        self.engine = engine
        self.config = config
        self.on_log = on_log or _noop_log
        self.on_status = on_status or _noop_status
        # Optional callback(alert_dict) for user-facing alerts (e.g. same-account clone closed)
        self.on_alert = None
        self._dup_handled: dict[str, tuple] = {}
        self.proc_poll_interval = proc_poll_interval
        self._stop = threading.Event()
        self._wake = threading.Event()
        self._sync_lock = threading.Lock()
        self._thread: Optional[threading.Thread] = None
        self._pending: Optional[tuple[str, bool]] = None
        self._last_sync_ts = 0.0
        self._last_proc_poll = 0.0
        self._prev_running: dict[str, bool] = {}
        self._proc_cache: list[dict] = []
        self._runtime: dict = {}
        self._busy = False
        self.status: dict = {
            "daemon_running": True,
            "last_sync_at": None,
            "last_report": None,
            "runtime": {},
            "busy": False,
            "trigger": None,
        }

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._loop, name="wbms-daemon", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        self._wake.set()
        if self._thread:
            self._thread.join(timeout=8)

    def trigger(self, reason: str, force_full: bool = False) -> None:
        self._pending = (reason, force_full)
        self._wake.set()

    def get_runtime(self, force_poll: bool = False) -> dict:
        if force_poll or not self._runtime:
            self._poll_processes(handle_dup=False)
        return self._runtime

    def _poll_processes(self, handle_dup: bool = True) -> None:
        procs = list_workbuddy_processes(force=True)
        self._proc_cache = procs
        rt = runtime_from_processes(self.engine.profiles, procs)
        for k, p in self.engine.profiles.items():
            info = rt.setdefault(k, {"running": False, "pids": []})
            info["uid"] = get_uid(p)
            info["nickname"] = get_nickname(p)
            info["db_exists"] = os.path.isfile(p.db_path)
            info["exe_exists"] = os.path.isfile(p.exe_path)
        self._runtime = rt
        # Auto-capture every account seen in any instance into the account vault, so a new
        # login is saved within one poll interval and can be re-applied from the manager.
        try:
            from .accounts import capture_all

            capture_all(self.engine.profiles, backup_root=getattr(self.engine, "backups_root", None), log=self.on_log)
        except Exception:
            pass
        # Keep personalisation snapshots (theme/skin/...) fresh while instances are running.
        try:
            from .personalization import capture_all_preferences

            capture_all_preferences(self.engine.profiles, log=self.on_log, reason="poll")
        except Exception:
            pass
        # Same-brand original + clone on the SAME account -> close the clone automatically.
        if handle_dup:
            try:
                self._handle_same_account(rt)
            except Exception as e:
                self.on_log("WARN", f"同账号重复登录检测跳过: {e}")
        self._last_proc_poll = time.time()
        self._emit_status()

    def _handle_same_account(self, rt: dict) -> None:
        if not self.config.get("dedupe_same_account", False):
            return
        from .launcher import CLONE_KEYS, close_profile, same_account_conflict

        for ck in CLONE_KEYS:
            if ck not in self.engine.profiles:
                continue
            conflict = same_account_conflict(self.engine.profiles, ck, rt)
            if not conflict:
                self._dup_handled.pop(ck, None)
                continue
            pids = tuple(rt.get(ck, {}).get("pids") or ())
            if self._dup_handled.get(ck) == pids:
                continue
            self._dup_handled[ck] = pids
            cp = self.engine.profiles[ck]
            op = self.engine.profiles[conflict["orig"]]
            msg = (
                f"检测到 {cp.label} 与 {op.label} 同时登录了同一账号「{conflict['nickname']}」，"
                f"两者会互相抢占登录态。已自动关闭 {cp.label}；如需同时使用，请给分身切换另一个账号。"
            )
            self.on_log("WARN", msg)
            try:
                closed = close_profile(self.engine, ck, self.on_log, wait_s=6.0)
            except Exception:
                closed = False
            self._dup_handled.pop(ck, None)
            try:
                if self._runtime.get(ck):
                    self._runtime[ck]["running"] = not closed
                    self._runtime[ck]["pids"] = [] if closed else self._runtime[ck].get("pids", [])
            except Exception:
                pass
            try:
                if self.on_alert:
                    self.on_alert(
                        {
                            "type": "dup_account_closed",
                            "clone": ck,
                            "orig": conflict["orig"],
                            "nickname": conflict["nickname"],
                            "message": msg,
                            "closed": bool(closed),
                        }
                    )
            except Exception:
                pass

    def sync_now(
        self,
        reason: str = "手动同步",
        force_full: bool = False,
        runtime: Optional[dict] = None,
        since_ts: Optional[int] = None,
        only_session_ids: Optional[list] = None,
    ) -> dict:
        """Thread-safe synchronous sync (also callable directly from GUI worker threads)."""
        with self._sync_lock:
            self._busy = True
            self.status["busy"] = True
            self.status["trigger"] = reason
            self._emit_status()
            try:
                if runtime is None:
                    runtime = self.get_runtime(force_poll=True)
                    # Ensure uid/nickname fields are present
                    rt_full = profiles_with_runtime(self.engine.profiles)
                    for k, v in rt_full.items():
                        if k in runtime:
                            runtime[k].update({kk: vv for kk, vv in v.items() if kk not in ("running", "pids")})
                        else:
                            runtime[k] = v
                rep = self.engine.sync_all(
                    reason=reason,
                    force_full=force_full,
                    runtime=runtime,
                    since_ts=since_ts,
                    only_session_ids=only_session_ids,
                )
                self._last_sync_ts = time.time()
                self.status["last_sync_at"] = time.strftime("%H:%M:%S", time.localtime(self._last_sync_ts))
                self.status["last_report"] = rep
                return rep
            except Exception as e:
                self.on_log("ERROR", f"同步失败: {e}")
                return {"errors": [str(e)], "sessions": {}, "skills": {}, "duration_ms": 0}
            finally:
                self._busy = False
                self.status["busy"] = False
                self._emit_status()

    def _emit_status(self) -> None:
        self.status["runtime"] = self._runtime
        try:
            self.on_status(dict(self.status))
        except Exception:
            pass

    def _auto_enabled(self) -> bool:
        """Auto sync (periodic + process events) only when sync_mode=auto and daemon enabled.

        Default is manual: the daemon still polls processes, captures accounts into the vault
        and updates the UI, but sync runs only when the user clicks the sync button (or CLI).
        """
        return str(self.config.get("sync_mode", "manual")) == "auto" and bool(self.config.get("auto_daemon", True))

    def _loop(self) -> None:
        # Initial poll
        try:
            self._poll_processes()
        except Exception:
            pass
        while not self._stop.is_set():
            now = time.time()
            auto = self._auto_enabled()
            # 1. Poll running instances & detect transitions
            if now - self._last_proc_poll >= self.proc_poll_interval:
                try:
                    self._poll_processes()
                    for k, info in self._runtime.items():
                        was = self._prev_running.get(k)
                        cur = bool(info.get("running"))
                        if was is not None and was != cur:
                            label = self.engine.profiles[k].label
                            ev = "启动" if cur else "退出"
                            if auto:
                                self.on_log("INFO", f"检测到 {label} {ev}，自动触发同步…")
                                self._pending = (f"{label}{ev}自动同步", False)
                        self._prev_running[k] = cur
                except Exception:
                    pass
            # 2. Run pending or periodic sync (auto mode only)
            do_sync = False
            reason = "定时同步"
            force = False
            if self._pending is not None and auto:
                reason, force = self._pending
                self._pending = None
                do_sync = True
            elif self._pending is not None:
                self._pending = None  # manual mode: drop pending auto triggers
            elif auto and (now - self._last_sync_ts) >= max(8, int(self.config.get("sync_interval_sec", 20))):
                do_sync = True
                reason = "定时增量同步"
            if do_sync and not self._busy:
                self._wake.clear()
                try:
                    self.sync_now(reason=reason, force_full=force, runtime=None)
                except Exception as e:
                    self.on_log("ERROR", f"守护同步异常: {e}")
            self._wake.wait(timeout=1.0)
