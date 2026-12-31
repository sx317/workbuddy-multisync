"""WorkBuddy 分身同步管家 - dark themed tkinter GUI + system tray."""
from __future__ import annotations

import os
import queue
import subprocess
import sys
import threading
import time
import webbrowser
from typing import Optional

from . import APP_DISPLAY_NAME, __version__
from .accounts import AccountError, apply_account, capture_profile, current_identity, list_accounts, usage_map
from .auth_cfg import inspect_auth_status
from .cdp import reload_profile_window
from .daemon import SyncDaemon
from .db_util import snapshot_db, table_exists
from .health import audit_profile, repair_profile
from .launcher import (
    CLONE_DEBUG_PORTS,
    close_profile,
    launch_profile,
    launch_with_sync,
    launch_without_sync,
    same_account_conflict,
    spawn_profile,
)
from .model_map import load_model_catalog, resolve_model_for_target
from .paths import app_home_dir, resource_dir
from .profiles import (
    InstanceProfile,
    build_profiles,
    get_nickname,
    get_uid,
    load_user_config,
    save_user_config,
)
from .sync_engine import SyncEngine

# Palette — refined slate-dark theme with clearer hierarchy and contrast
BG = "#11151c"
PANEL = "#171d27"
CARD = "#1d2432"
CARD_HOVER = "#263044"
BORDER = "#2d384c"
TEXT = "#eef2f9"
MUTED = "#98a6be"
ACCENT = "#3b82f6"
ACCENT_HOVER = "#2563eb"
GREEN = "#34d399"
AMBER = "#fbbf24"
RED = "#f87171"
PURPLE = "#a78bfa"
CYAN = "#22d3ee"
SOFT_BLUE = "#93c5fd"
OK_GREEN = "#4ade80"
RUN_BG = "#103527"
MANUAL_BG = "#3a2c10"
IDLE_BG = "#2a3242"

BRAND_COLOR = {"cn": "#3b82f6", "ai": "#a78bfa"}


def _icon_path(name: str) -> str:
    return str(resource_dir() / f"{name}.ico")


def _png_path(name: str) -> str:
    return str(resource_dir() / f"{name}.png")


def _spawn_manager_gui() -> None:
    try:
        if getattr(sys, "frozen", False):
            cmd = [sys.executable]
        else:
            cmd = [sys.executable, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "main.py")]
        subprocess.Popen(cmd, creationflags=0x00000008 | 0x00000200, close_fds=True)
    except Exception:
        pass


class App:
    def __init__(self):
        import tkinter as tk
        from tkinter import ttk

        self.tk = tk
        self.ttk = ttk
        self.root = tk.Tk()
        self.root.title(f"{APP_DISPLAY_NAME} v{__version__}")
        self.root.configure(bg=BG)
        self.root.geometry("1280x980")
        self.root.minsize(1100, 820)
        try:
            self.root.iconbitmap(_icon_path("manager"))
        except Exception:
            pass
        try:
            from PIL import Image, ImageTk

            self._icon_img = ImageTk.PhotoImage(Image.open(_png_path("manager")).resize((64, 64)))
            self.root.iconphoto(True, self._icon_img)
        except Exception:
            pass

        self.config = load_user_config()
        self.profiles = build_profiles()
        self.log_q: queue.Queue = queue.Queue()
        self.ui_q: queue.Queue = queue.Queue()
        self._busy_count = 0
        self.last_audit: dict = {}
        self.session_catalog: list[dict] = []
        self.tray_icon = None
        self._closing = False
        self._tray_tip_shown = False
        self._progress_visible = False
        self._progress_hide_job = None
        self._last_progress: Optional[dict] = None

        self.engine = SyncEngine(
            profiles=self.profiles,
            log_cb=lambda lv, msg: self.log_q.put((lv, msg)),
            config=self.config,
        )
        # Progress snapshots from the sync engine are marshalled to the Tk thread via ui_q.
        self.engine.progress_cb = lambda snap: self.ui_q.put(("progress", snap))
        self.daemon = SyncDaemon(
            self.engine,
            self.config,
            on_log=lambda lv, msg: self.log_q.put((lv, msg)),
            on_status=lambda st: self.ui_q.put(("status", st)),
        )
        # Alerts (same-account clone auto-closed, etc.) -> message box on the Tk thread.
        self.daemon.on_alert = lambda alert: self.ui_q.put(("alert", alert))

        self._build_style()
        self._build_ui()
        self._update_mode_pill()
        self._start_tray()
        self.daemon.start()
        self.root.after(120, self._pump)
        self.root.after(400, self._initial_refresh)
        self.root.protocol("WM_DELETE_WINDOW", self._on_close)

    # ------------------------------------------------------------------ style
    def _build_style(self):
        st = self.ttk.Style(self.root)
        try:
            st.theme_use("clam")
        except Exception:
            pass
        st.configure(".", background=BG, foreground=TEXT, fieldbackground=PANEL, bordercolor=BORDER, darkcolor=PANEL, lightcolor=PANEL)
        st.configure("TNotebook", background=BG, borderwidth=0, tabmargins=(0, 8, 0, 0))
        st.configure(
            "TNotebook.Tab",
            background=PANEL,
            foreground=MUTED,
            padding=(20, 10),
            font=("Microsoft YaHei UI", 10, "bold"),
            borderwidth=0,
        )
        st.map(
            "TNotebook.Tab",
            background=[("selected", CARD)],
            foreground=[("selected", TEXT)],
            expand=[("selected", (0, 0, 0, 0))],
        )
        st.configure(
            "Treeview",
            background=PANEL,
            fieldbackground=PANEL,
            foreground=TEXT,
            rowheight=30,
            font=("Microsoft YaHei UI", 9),
            borderwidth=0,
        )
        st.configure(
            "Treeview.Heading",
            background=CARD,
            foreground=MUTED,
            font=("Microsoft YaHei UI", 9, "bold"),
            borderwidth=0,
            relief="flat",
        )
        st.map("Treeview", background=[("selected", "#24406b")], foreground=[("selected", TEXT)])
        st.configure("Vertical.TScrollbar", background=CARD, troughcolor=BG, bordercolor=BG, arrowcolor=MUTED)
        st.configure(
            "Sync.Horizontal.TProgressbar",
            troughcolor=PANEL,
            background=ACCENT,
            bordercolor=PANEL,
            lightcolor=ACCENT,
            darkcolor=ACCENT,
            thickness=10,
        )

    # ------------------------------------------------------------------ helpers
    def _mk_btn(self, parent, text, command, kind="normal", small=False, width=None):
        tk = self.tk
        palette = {
            "primary": (ACCENT, "#ffffff", ACCENT_HOVER),
            "success": ("#0f5132", "#d1fae5", "#146c43"),
            "danger": ("#7f1d1d", "#fee2e2", "#991b1b"),
            "normal": ("#283347", TEXT, "#33425c"),
            "ghost": (CARD, MUTED, CARD_HOVER),
        }
        bg, fg, hover = palette.get(kind, palette["normal"])
        font = ("Microsoft YaHei UI", 9 if small else 10, "bold" if kind in ("primary", "success") else "normal")
        b = tk.Button(
            parent,
            text=text,
            command=command,
            bg=bg,
            fg=fg,
            activebackground=hover,
            activeforeground=fg,
            relief="flat",
            bd=0,
            highlightthickness=0,
            padx=10 if small else 14,
            pady=3 if small else 6,
            font=font,
            cursor="hand2",
        )
        if width:
            b.configure(width=width)
        b.bind("<Enter>", lambda e, b=b, h=hover: b.configure(bg=h))
        b.bind("<Leave>", lambda e, b=b, c=bg: b.configure(bg=c))
        return b

    def _run_bg(self, fn, busy_text: Optional[str] = None):
        """Run blocking task in background thread; disable nothing globally, just log."""
        if busy_text:
            self._log("INFO", busy_text)

        def wrapper():
            try:
                fn()
            except Exception as e:
                self.log_q.put(("ERROR", f"操作失败: {e}"))

        threading.Thread(target=wrapper, daemon=True).start()

    def _log(self, level: str, msg: str):
        self.log_q.put((level, msg))

    # ------------------------------------------------------------------ UI build
    def _build_ui(self):
        tk = self.tk
        ttk = self.ttk
        root = self.root

        # Header
        header = tk.Frame(root, bg=BG, height=86)
        header.pack(fill="x", padx=22, pady=(14, 6))
        header.pack_propagate(False)
        try:
            from PIL import Image, ImageTk

            self._logo_img = ImageTk.PhotoImage(Image.open(_png_path("manager")).resize((52, 52)))
            tk.Label(header, image=self._logo_img, bg=BG).pack(side="left", padx=(0, 14))
        except Exception:
            pass
        title_box = tk.Frame(header, bg=BG)
        title_box.pack(side="left", fill="y")
        tk.Label(title_box, text=APP_DISPLAY_NAME, bg=BG, fg=TEXT, font=("Microsoft YaHei UI", 18, "bold")).pack(anchor="w", pady=(6, 0))
        tk.Label(
            title_box,
            text="四端会话互通 · 各实例账号独立可切换 · 增量同步与备份 · 防损坏安全写入",
            bg=BG,
            fg=MUTED,
            font=("Microsoft YaHei UI", 9),
        ).pack(anchor="w")

        right = tk.Frame(header, bg=BG)
        right.pack(side="right", fill="y")
        self.pill_label = tk.Label(
            right,
            text="● 同步守护运行中",
            bg=RUN_BG,
            fg=OK_GREEN,
            font=("Microsoft YaHei UI", 9, "bold"),
            padx=12,
            pady=5,
        )
        self.pill_label.pack(side="top", anchor="e", pady=(8, 8))
        btns = tk.Frame(right, bg=BG)
        btns.pack(side="top", anchor="e")
        self._mk_btn(btns, "⟳  立即同步", self.on_sync_now, "primary").pack(side="left", padx=(0, 8))
        self._mk_btn(btns, "⛃  筛选同步…", self.on_sync_filter_dialog, "normal").pack(side="left", padx=(0, 8))
        self._mk_btn(btns, "刷新窗口", self.on_refresh_windows, "normal").pack(side="left", padx=(0, 8))
        self._mk_btn(btns, "备份目录", self.on_open_backups, "normal").pack(side="left")

        # Sync progress row (hidden while idle; shown while a sync is running)
        self.progress_frame = tk.Frame(root, bg=PANEL, highlightbackground=BORDER, highlightthickness=1)
        pf_inner = tk.Frame(self.progress_frame, bg=PANEL)
        pf_inner.pack(fill="x", padx=14, pady=7)
        self.progress_label = tk.Label(
            pf_inner,
            text="准备同步…",
            bg=PANEL,
            fg=TEXT,
            font=("Microsoft YaHei UI", 9, "bold"),
            anchor="w",
        )
        self.progress_label.pack(fill="x", pady=(0, 4))
        self.progress_bar = ttk.Progressbar(
            pf_inner, style="Sync.Horizontal.TProgressbar", mode="determinate", maximum=100, value=0
        )
        self.progress_bar.pack(fill="x")

        # Body container
        body = tk.Frame(root, bg=BG)
        body.pack(fill="both", expand=True, padx=22, pady=(2, 8))
        self.body_frame = body

        # Section label + Cards grid (2x2)
        sec = tk.Frame(body, bg=BG)
        sec.pack(fill="x", pady=(0, 6))
        tk.Label(sec, text="实例总览", bg=BG, fg=MUTED, font=("Microsoft YaHei UI", 9, "bold")).pack(side="left")
        tk.Label(sec, text="每个实例可独立登录不同账号，点卡片「切换账号…」选择已保存账号", bg=BG, fg=MUTED, font=("Microsoft YaHei UI", 8)).pack(side="left", padx=12)

        cards_frame = tk.Frame(body, bg=BG)
        cards_frame.pack(fill="x", pady=(0, 10))
        cards_frame.grid_columnconfigure(0, weight=1, uniform="c")
        cards_frame.grid_columnconfigure(1, weight=1, uniform="c")
        self.cards = {}
        order = ["cn-main", "cn-clone", "ai-main", "ai-clone"]
        for idx, key in enumerate(order):
            card = self._build_card(cards_frame, self.profiles[key])
            card["frame"].grid(row=idx // 2, column=idx % 2, sticky="nsew", padx=(0 if idx % 2 == 0 else 10, 0), pady=(0, 10))
            self.cards[key] = card

        # Options bar (two tidy rows; manual sync button sits right next to "自动同步")
        opt = tk.Frame(body, bg=CARD, highlightbackground=BORDER, highlightthickness=1)
        opt.pack(fill="x", pady=(0, 10))
        inner = tk.Frame(opt, bg=CARD)
        inner.pack(fill="x", padx=14, pady=10)
        opt_row1 = tk.Frame(inner, bg=CARD)
        opt_row1.pack(fill="x", pady=(0, 6))
        opt_row2 = tk.Frame(inner, bg=CARD)
        opt_row2.pack(fill="x")
        opt_row3 = tk.Frame(inner, bg=CARD)
        opt_row3.pack(fill="x", pady=(6, 0))
        self.var_cross = tk.BooleanVar(value=bool(self.config.get("cross_brand", True)))
        self.var_skills = tk.BooleanVar(value=bool(self.config.get("sync_skills", True)))
        self.var_cfg = tk.BooleanVar(value=bool(self.config.get("sync_user_config", True)))
        self.var_auto_sync = tk.BooleanVar(value=str(self.config.get("sync_mode", "manual")) == "auto")
        self.var_cwd = tk.BooleanVar(value=bool(self.config.get("delete_missing_cwd", True)))
        self.var_clean = tk.BooleanVar(value=bool(self.config.get("auto_clean_old_backups", True)))
        self.var_split_forks = tk.BooleanVar(value=bool(self.config.get("split_forks", True)))
        self.var_dedupe = tk.BooleanVar(value=bool(self.config.get("dedupe_same_account", False)))
        self.var_autostart = tk.BooleanVar(value=bool(self.config.get("auto_start_windows", False)))
        self.var_interval = tk.IntVar(value=int(self.config.get("sync_interval_sec", 20)))

        def mk_check(parent, text, var, tip=""):
            cb = tk.Checkbutton(
                parent,
                text=text,
                variable=var,
                bg=CARD,
                fg=TEXT,
                activebackground=CARD,
                activeforeground=TEXT,
                selectcolor="#0f172a",
                font=("Microsoft YaHei UI", 9),
                bd=0,
                highlightthickness=0,
                cursor="hand2",
                command=self.on_options_changed,
            )
            if tip:
                cb.bind("<Enter>", lambda e: self.status_hint.configure(text=tip))
                cb.bind("<Leave>", lambda e: self.status_hint.configure(text=""))
            return cb

        # Row 1 — core sync controls; the manual sync button is placed right beside "自动同步"
        mk_check(opt_row1, "四端互通（国内 ↔ 国际）", self.var_cross, "开启后 4 个实例共享全部会话，跨账号自动映射模型").pack(side="left", padx=(0, 16))
        mk_check(opt_row1, "自动同步", self.var_auto_sync, "勾选：定时 + 实例启动/退出自动同步；不勾选（默认）：仅手动点「立即同步」时同步").pack(side="left", padx=(0, 8))
        self._mk_btn(opt_row1, "▶ 立即同步（手动）", self.on_sync_now, "primary", small=True).pack(side="left", padx=(0, 16))
        mk_check(opt_row1, "同步自定义 Skills", self.var_skills, "4 端 skills/ 目录按最新版本合并分发，SHA-256 校验，增量备份").pack(side="left", padx=(0, 16))
        mk_check(opt_row1, "同步用户配置/身份", self.var_cfg, "settings.json、mcp.json、SOUL.md/USER.md、全局记忆等同品牌同步").pack(side="left")

        # Row 2 — missing-cwd policy + auto interval
        mk_check(opt_row2, "工作目录已不存在的会话自动同步删除", self.var_cwd, "勾选（默认）：原工作目录已被删除的对话会在四端一起同步删除（有备份与删除审计）；取消勾选则保留并映射到恢复目录").pack(side="left", padx=(0, 16))
        tk.Label(opt_row2, text="自动同步间隔", bg=CARD, fg=MUTED, font=("Microsoft YaHei UI", 9)).pack(side="left", padx=(0, 6))
        sp = tk.Spinbox(
            opt_row2,
            from_=10,
            to=300,
            increment=5,
            width=4,
            textvariable=self.var_interval,
            bg=PANEL,
            fg=TEXT,
            buttonbackground=CARD,
            relief="flat",
            highlightthickness=1,
            highlightbackground=BORDER,
            font=("Microsoft YaHei UI", 9),
            command=self.on_options_changed,
        )
        sp.pack(side="left")
        sp.bind("<FocusOut>", lambda e: self.on_options_changed())
        tk.Label(opt_row2, text="秒", bg=CARD, fg=MUTED, font=("Microsoft YaHei UI", 9)).pack(side="left", padx=(2, 10))
        mk_check(opt_row2, "自动清理3个月前的旧备份（不动聊天记录）", self.var_clean, "勾选（默认）：每次同步时每天最多自动清理一次超过90天的同步备份（DB快照/旧正文备份/修复备份/CAS过期历史版本，每文件至少保留最新一份备份），绝不清理聊天会话、正文与账号库。取消勾选则永不自动清理。").pack(side="left", padx=(0, 10))
        mk_check(opt_row3, "同一对话两端聊不同内容时拆成两个独立会话", self.var_split_forks, "勾选（默认）：两端各自续聊同一对话产生分叉时，原对话保留一条主线，另一支另存为独立新会话（标题带「分叉续聊」），不揉进同一条 parentId 链；取消勾选则沿用按轮次合并进同一对话。").pack(side="left", padx=(0, 20))
        mk_check(opt_row3, "同品牌同账号同时登录时自动关闭分身", self.var_dedupe, "默认不勾选：绝不后台自动关闭任何客户端窗口（原版和分身都不会被误关）。仅在你明确勾选后才启用同账号去重关闭。").pack(side="left")

        # Notebook
        nb = ttk.Notebook(body)
        nb.pack(fill="both", expand=True)
        self.notebook = nb

        # Tab 1: log
        t1 = tk.Frame(nb, bg=PANEL)
        nb.add(t1, text="  实时同步日志  ")
        self.log_text = tk.Text(
            t1,
            bg="#0c0e13",
            fg=TEXT,
            insertbackground=TEXT,
            relief="flat",
            bd=0,
            font=("Consolas", 9),
            wrap="word",
            padx=12,
            pady=10,
            state="disabled",
        )
        self.log_text.pack(side="left", fill="both", expand=True)
        sb = ttk.Scrollbar(t1, orient="vertical", command=self.log_text.yview)
        sb.pack(side="right", fill="y")
        self.log_text.configure(yscrollcommand=sb.set)
        self.log_text.tag_configure("INFO", foreground=SOFT_BLUE)
        self.log_text.tag_configure("OK", foreground=OK_GREEN)
        self.log_text.tag_configure("WARN", foreground=AMBER)
        self.log_text.tag_configure("ERROR", foreground="#f87171")
        self.log_text.tag_configure("TS", foreground="#64748b")

        # Tab 2: audit & repair
        t2 = tk.Frame(nb, bg=PANEL)
        nb.add(t2, text="  对话体检与修复  ")
        bar2 = tk.Frame(t2, bg=PANEL)
        bar2.pack(fill="x", padx=12, pady=10)
        self._mk_btn(bar2, "开始体检（4 端）", self.on_audit, "primary").pack(side="left", padx=(0, 8))
        self._mk_btn(bar2, "一键修复检测出的问题", self.on_repair, "success").pack(side="left", padx=(0, 8))
        self.audit_summary = tk.Label(
            bar2,
            text="点击「开始体检」检查 cwd 缺失(4011)、正文缺失/损坏、重复 id、工具调用不配对、parentId 断链、user_id 不匹配、多副本不一致",
            bg=PANEL,
            fg=MUTED,
            font=("Microsoft YaHei UI", 9),
        )
        self.audit_summary.pack(side="left", padx=10)
        cols = ("profile", "title", "codes", "detail")
        self.audit_tree = ttk.Treeview(t2, columns=cols, show="headings", height=10)
        for c, txt, w in (("profile", "实例", 100), ("title", "会话", 220), ("codes", "问题类型", 220), ("detail", "详情", 460)):
            self.audit_tree.heading(c, text=txt)
            self.audit_tree.column(c, width=w, anchor="w")
        self.audit_tree.pack(fill="both", expand=True, padx=12, pady=(0, 12))

        # Tab 3: cross-account continue
        t3 = tk.Frame(nb, bg=PANEL)
        nb.add(t3, text="  跨账号接手续聊  ")
        bar3 = tk.Frame(t3, bg=PANEL)
        bar3.pack(fill="x", padx=12, pady=(10, 4))
        tk.Label(bar3, text="选择要接手的会话 → 目标实例：", bg=PANEL, fg=TEXT, font=("Microsoft YaHei UI", 9)).pack(side="left")
        self.var_target = tk.StringVar(value="国际原版")
        tgt = ttk.Combobox(
            bar3,
            textvariable=self.var_target,
            values=["国内原版", "国内分身", "国际原版", "国际分身"],
            width=10,
            state="readonly",
            font=("Microsoft YaHei UI", 9),
        )
        tgt.pack(side="left", padx=(4, 10))
        self._mk_btn(bar3, "同步并切换到目标实例继续此任务", self.on_continue_task, "primary").pack(side="left", padx=(0, 8))
        self._mk_btn(bar3, "仅同步所选会话到四端", self.on_sync_selected_session, "normal").pack(side="left", padx=(0, 8))
        self._mk_btn(bar3, "刷新会话列表", self.refresh_session_catalog, "normal").pack(side="left")
        tk.Label(
            t3,
            text="说明：同步完成后目标账号直接打开同一会话继续发送即可——历史消息、工具调用、计划/Todo 进度、工作目录产物全部保留；若目标账号无该模型 ID 会自动映射到同族可用模型。",
            bg=PANEL,
            fg=MUTED,
            font=("Microsoft YaHei UI", 8),
            anchor="w",
            justify="left",
            wraplength=1080,
        ).pack(fill="x", padx=12, pady=(0, 6))
        cols3 = ("title", "source", "model", "mapped", "updated")
        self.sess_tree = ttk.Treeview(t3, columns=cols3, show="headings", height=9)
        for c, txt, w in (("title", "会话标题", 360), ("source", "来源实例", 110), ("model", "原模型", 170), ("mapped", "目标可用模型", 200), ("updated", "最后活动", 150)):
            self.sess_tree.heading(c, text=txt)
            self.sess_tree.column(c, width=w, anchor="w")
        self.sess_tree.pack(fill="both", expand=True, padx=12, pady=(0, 10))
        self.sess_tree.bind("<<TreeviewSelect>>", self._on_session_select)
        self.sess_info = tk.Label(t3, text="", bg=PANEL, fg=AMBER, font=("Microsoft YaHei UI", 9), anchor="w", justify="left", wraplength=1080)
        self.sess_info.pack(fill="x", padx=12, pady=(0, 10))

        # Tab 4: explanation
        t4 = tk.Frame(nb, bg=PANEL)
        nb.add(t4, text="  原理与说明  ")
        explain = (
            "【为什么以前同步后对话会“损坏”？—— 从客户端源码与真实数据验证出的根因】\n\n"
            "1. 只同步 workbuddy.db 或漏掉 -wal：会话列表来自 sessions 表，但正文在 projects/<项目键>/<会话ID>.jsonl 及同名子目录。只搬 DB 行会导致点进去读不到正文/为空；整库覆盖运行中的 .db 还会破坏 SQLite WAL 触发客户端“数据库已自动修复，部分历史会话丢失”。\n"
            "2. user_id 不匹配：侧边栏只显示 user_id == 当前登录账号 的会话。国内 uid 与国际 uid 不同，不映射 user_id 的话跨账号同步后根本不可见；还需保持 transport=local、清空 project_id/buddy_snapshot_id/buddy_binding_json 与云端同步标记，避免被云端串号。\n"
            "3. 项目目录键不匹配：客户端按 compress(realpath(cwd)) 和原始 cwd 两个候选键找 <会话ID>.jsonl（只把 / \\ : 换成 -，盘符大小写与空格保留）。放错目录或 cwd 指向的文件夹已被删除（4011 SESSION_CWD_UNAVAILABLE 会被前端静默忽略，表现为点进去没反应），都会打不开。\n"
            "4. 按“整行文本”去重 + 全局按时间拼接：官方迁移/修复代码按行字符串去重，同一记录 id 的更新版本会被重复保留；两条分叉按时间交错拼接后 parentId 链断裂成兄弟分支，客户端 walkBranch 只走得通一条分支——另一半任务进度在模型上下文里直接丢失（失忆），还会触发 11149 工具记录重复 / 11148 工具调用对不上 / 10009 消息记录不合法。\n"
            "5. 在客户端运行/生成中覆盖 JSONL：客户端分页按字节偏移读取，覆盖或改写正在读取的文件会抛 corrupt JSONL / paged record is not an object，直接触发 HISTORY_LOAD_FAILED → 4010“会话记录损坏”；正在生成的会话被合并还会截断进行中的 function_call。\n"
            "6. 登录态失效：凭证存放在 <configDir>\\auth\\<authId>.info（旧版在 %LOCALAPPDATA%\\CodeBuddyExtension\\Data\\Public\\auth\\<authId>.info），密钥由 <configDir>\\keyblob 包裹。新目录缺少原版 keyblob 时会自动生成新密钥，解不开原登录态 → 显示为新号；旧式同步工具还会把分身的 .info 复制给原版，导致在分身登录新账号时把原版也顶到新账号。\n\n"
            "【本工具如何做到安全无损】\n"
            "• 分身：使用客户端原生多实例环境变量（WORKBUDDY_CONFIG_DIR / CODEBUDDY_CONFIG_DIR / WORKBUDDY_USER_DATA_DIR / WORKBUDDY_INSTANCE_NUMBER=2 / 独立深链 scheme），不修改任何原版文件、不复制庞大安装目录，与原版并行运行且不抢占 workbuddy:// 登录回调。\n"
            "• 账号独立 + 账号库：5.13.x 的登录凭证按实例存放（<configDir>\\auth\\<authId>.info），本工具不再在实例间互相同步凭证——在分身退出并登录新账号只影响该分身，原版保持原账号。首次初始化分身时会复制原版当前账号作为起点；之后任何实例登录过的账号都会自动收录到账号库（%LOCALAPPDATA%\\WorkBuddyMultiSync\\accounts\\<品牌>\\<uid>\\，保存凭证、账号快照与昵称/UID 元数据）。点卡片上的「切换账号…」选择已保存账号，即可把该实例切到那个账号并直接启动，无需重新登录；切换前会先备份当前账号与凭证。\n"
            "• 防损坏：JSONL 以 conversationRequestId 轮次为整体合并、按记录 id 去重择优、把全部分支重建成一条严格单链（tip 回溯 100% 可达）、重写 plans 路径、强制校验重复 id/工具调用配对/父链完整，校验不过绝不落盘；写入一律临时文件+原子替换；正在生成/刚写入的会话自动跳过延后；跨进程互斥锁防止并发同步；每次写库/覆盖 JSONL/改技能前自动备份（SQLite backup API 一致性快照）。\n"
            "• 四端互通 + 无损续聊：会话正文、子代理/工具结果目录、plans、tasks（Todo 进度）、artifact-index、changes-index/detail、blobs、file-history 一并同步；跨账号按目标模型目录自动映射模型并修正 context_window（同 ID 可用则原样保留，例如 hy4flash-free、kimi-k3.2-flash 两端通用）。所有实例共享同一台电脑的真实工作目录，任务产物原地保留。\n"
            "• 续聊小贴士：同一会话同一时间只在一个实例里“发消息”（同时查看没问题）；若在另一个实例续聊时遇到 4013“该会话正被其他 WorkBuddy 实例占用”，先关闭原实例中该会话页或退出原实例后再发送即可（客户端写锁机制，属正常保护）。\n"
            "• 同步方式（默认手动）：点「立即同步」即对四个实例做一次全量同步——四个实例无论是同一账号还是不同账号、是否同时运行都可以手动同步；需要时可勾选「自动同步」恢复定时/事件触发。任意一端在客户端里删除会话后，下次同步会把该删除同步到其他实例（以删除时间为准；若删除后另一端又继续聊过，则以较新的续聊为准，不会被误删）。正在生成中的会话会延后并在下次同步时补齐。\n\n"
            "• 增量同步与增量备份（v1.2）：内置会话级指纹缓存与内容寻址备份，未变化的会话不再重复合并/校验/写入，未变化的数据库/正文/Skills 不再重复备份——启动与同步速度大幅提升。任何外部改动都会使指纹失效并自动回退到完整安全流程。\n"
            "• 他人电脑 / 用户文件夹下的聊天：即使会话的工作目录已失效或为空、正文落在 projects/ 之外的用户文件夹、或来自另一个账号，也会被收集、修复工作目录、映射账号归属后完整同步到四端。\n\n"
            "【备份与恢复】\n"
            "备份目录：%LOCALAPPDATA%\\WorkBuddyMultiSync\\backups\\ （cas/ 内容寻址的增量备份，按 SHA-256 去重，保留每个逻辑文件最近 20 个版本；db/、jsonl/、skills/、repairs/、files/ 为兼容旧版的备份）。索引在 state\\backup_index.json，删除/归档审计在 state\\deletions.jsonl——删除或归档会话不会销毁其历史备份，可随时从备份恢复。恢复时先关闭对应 WorkBuddy 实例，再把备份文件复制回对应目录即可。\n"
        )
        ex = tk.Text(t4, bg="#0c0e13", fg=TEXT, relief="flat", bd=0, font=("Microsoft YaHei UI", 9), wrap="word", padx=14, pady=12, spacing1=2, spacing3=2)
        ex.insert("1.0", explain)
        ex.configure(state="disabled")
        ex.pack(side="left", fill="both", expand=True)
        ex_sb = ttk.Scrollbar(t4, orient="vertical", command=ex.yview)
        ex_sb.pack(side="right", fill="y")
        ex.configure(yscrollcommand=ex_sb.set)

        # Status bar
        status = tk.Frame(root, bg="#0c1017", height=30)
        status.pack(fill="x", side="bottom")
        status.pack_propagate(False)
        self.status_hint = tk.Label(status, text="就绪", bg="#0c1017", fg=MUTED, font=("Microsoft YaHei UI", 8), anchor="w")
        self.status_hint.pack(side="left", padx=16)
        self.status_right = tk.Label(status, text="", bg="#0c1017", fg=MUTED, font=("Microsoft YaHei UI", 8), anchor="e")
        self.status_right.pack(side="right", padx=16)

    def _build_card(self, parent, p: InstanceProfile) -> dict:
        tk = self.tk
        brand_color = BRAND_COLOR.get(p.brand, ACCENT)
        frame = tk.Frame(parent, bg=CARD, highlightbackground=BORDER, highlightthickness=1)
        # left accent bar
        bar = tk.Frame(frame, bg=brand_color, width=6)
        bar.pack(side="left", fill="y")
        inner = tk.Frame(frame, bg=CARD)
        inner.pack(side="left", fill="both", expand=True, padx=14, pady=9)

        top = tk.Frame(inner, bg=CARD)
        top.pack(fill="x")
        badge = tk.Label(top, text="分身" if p.is_clone else "原版", bg=brand_color, fg="#ffffff",
                         font=("Microsoft YaHei UI", 8, "bold"), padx=7, pady=2)
        badge.pack(side="left", padx=(0, 8))
        tk.Label(top, text=p.label, bg=CARD, fg=TEXT, font=("Microsoft YaHei UI", 12, "bold")).pack(side="left")
        status_lbl = tk.Label(top, text="未运行", bg=IDLE_BG, fg=MUTED, font=("Microsoft YaHei UI", 8, "bold"), padx=9, pady=3)
        status_lbl.pack(side="right")

        acct_lbl = tk.Label(inner, text="账号：读取中…", bg=CARD, fg=TEXT, font=("Microsoft YaHei UI", 10), anchor="w")
        acct_lbl.pack(fill="x", pady=(6, 1))
        auth_lbl = tk.Label(inner, text="登录态：检查中…", bg=CARD, fg=MUTED, font=("Microsoft YaHei UI", 8), anchor="w")
        auth_lbl.pack(fill="x")
        meta_lbl = tk.Label(inner, text="会话：-   自定义 Skills：-", bg=CARD, fg=MUTED, font=("Microsoft YaHei UI", 8), anchor="w")
        meta_lbl.pack(fill="x", pady=(2, 1))
        path_lbl = tk.Label(inner, text=f"数据目录：{p.config_dir}", bg=CARD, fg="#6f7d96", font=("Microsoft YaHei UI", 8), anchor="w")
        path_lbl.pack(fill="x", pady=(0, 7))

        # Two tidy button rows: primary actions on top, secondary below
        row_main = tk.Frame(inner, bg=CARD)
        row_main.pack(fill="x", pady=(0, 5))
        row_sub = tk.Frame(inner, bg=CARD)
        row_sub.pack(fill="x")
        btns = {}
        # v1.3: all four instances share the same launch model — sync-then-open or open directly.
        verb = "启动分身" if p.is_clone else "启动原版"
        btns["launch"] = self._mk_btn(row_main, f"{verb}（先同步）", lambda k=p.key: self.on_launch_profile(k, True), "primary", small=True)
        btns["launch"].pack(side="left", padx=(0, 8))
        btns["nosync"] = self._mk_btn(row_main, f"{verb}（不同步）", lambda k=p.key: self.on_launch_profile(k, False), "normal", small=True)
        btns["nosync"].pack(side="left", padx=(0, 8))
        btns["switch"] = self._mk_btn(row_main, "切换账号…", lambda k=p.key: self.on_switch_account(k), "normal", small=True)
        btns["switch"].pack(side="left")
        if p.is_clone:
            btns["prepare"] = self._mk_btn(row_sub, "初始化/修复环境", lambda k=p.key: self.on_prepare_clone(k), "ghost", small=True)
            btns["prepare"].pack(side="left", padx=(0, 8))
            btns["close"] = self._mk_btn(row_sub, "关闭分身", lambda k=p.key: self.on_close_clone(k), "danger", small=True)
            btns["close"].pack(side="left")
        else:
            btns["close"] = self._mk_btn(row_sub, "关闭原版", lambda k=p.key: self.on_close_clone(k), "ghost", small=True)
            btns["close"].pack(side="left")
        return {
            "frame": frame,
            "status": status_lbl,
            "acct": acct_lbl,
            "auth": auth_lbl,
            "meta": meta_lbl,
            "path": path_lbl,
            "btns": btns,
            "profile": p,
        }

    # ------------------------------------------------------------------ tray
    def _start_tray(self):
        try:
            import pystray
            from PIL import Image
        except Exception:
            return
        try:
            image = Image.open(_png_path("manager"))
            menu = pystray.Menu(
                pystray.MenuItem("显示主界面", lambda icon, item: self.root.after(0, self._show_window), default=True),
                pystray.MenuItem("立即全量同步", lambda icon, item: self.root.after(0, self.on_sync_now)),
                pystray.MenuItem("启动国内分身", lambda icon, item: self.root.after(0, lambda: self.on_launch_clone("cn-clone"))),
                pystray.MenuItem("启动国际分身", lambda icon, item: self.root.after(0, lambda: self.on_launch_clone("ai-clone"))),
                pystray.Menu.SEPARATOR,
                pystray.MenuItem("退出管家", lambda icon, item: self.root.after(0, self._quit_app)),
            )
            self.tray_icon = pystray.Icon("wbms_manager", image, APP_DISPLAY_NAME, menu)
            threading.Thread(target=self.tray_icon.run, daemon=True).start()
        except Exception:
            self.tray_icon = None

    def _show_window(self):
        try:
            self.root.deiconify()
            self.root.lift()
            self.root.focus_force()
        except Exception:
            pass

    # ------------------------------------------------------------------ refresh
    def _initial_refresh(self):
        self.refresh_cards()
        self.refresh_session_catalog()
        self._log("INFO", f"{APP_DISPLAY_NAME} v{__version__} 已启动。数据目录：{app_home_dir()}")

    def refresh_cards(self, status: Optional[dict] = None):
        st = status or self.daemon.status
        rt = st.get("runtime") or {}
        # Fallback: use cached runtime or quick poll
        for key, card in self.cards.items():
            p: InstanceProfile = card["profile"]
            info = rt.get(key, {})
            running = bool(info.get("running"))
            # status pill
            if running:
                card["status"].configure(text=f"● 运行中 ({len(info.get('pids') or [])})", bg=RUN_BG, fg=OK_GREEN)
            else:
                card["status"].configure(text="○ 未运行", bg=IDLE_BG, fg=MUTED)
            # account & auth (per-instance independent account; see wbms.accounts)
            ci = current_identity(p)
            uid = ci.get("uid") or info.get("uid") or get_uid(p)
            nick = ci.get("nickname") or info.get("nickname") or get_nickname(p)
            orig = self.profiles.get(f"{p.brand}-main") if p.is_clone else None
            orig_uid = get_uid(orig) if orig else None
            auth_mode = str(self.config.get("auth_mode", "independent"))
            if auth_mode == "follow":
                auth = inspect_auth_status(p, orig)
                if p.is_clone:
                    kb_ok = auth.get("keyblob_matches_original")
                    if kb_ok is True:
                        auth_txt, auth_color = "登录态：跟随原版（keyblob 校验一致 ✓ 免重复登录）", OK_GREEN
                    elif kb_ok is False:
                        auth_txt, auth_color = "登录态：keyblob 与原版不一致 ⚠ 请点「初始化/修复环境」", AMBER
                    else:
                        auth_txt, auth_color = ("登录态：keyblob 已就绪" if auth["keyblob_exists"] else "登录态：尚未初始化（点「初始化/修复环境」）"), MUTED if not auth["keyblob_exists"] else SOFT_BLUE
                else:
                    auth_txt, auth_color = (
                        ("登录态：凭证文件就绪（与分身自动同步）" if auth["auth_info_exists"] else "登录态：未检测到凭证文件（请先登录一次原版）"),
                        SOFT_BLUE if auth["auth_info_exists"] else AMBER,
                    )
                if auth.get("logout_marker"):
                    auth_txt = "⚠ 检测到登出标记 .logged-out（请重新登录原版）"
                    auth_color = AMBER
            else:
                if ci.get("logged_out"):
                    auth_txt = "⚠ 已退出登录：点「切换账号…」选已保存账号，或直接在该实例登录新账号"
                    auth_color = AMBER
                elif ci.get("has_auth"):
                    if p.is_clone:
                        same = bool(uid and orig_uid and uid == orig_uid)
                        auth_txt = "登录态：独立账号（与原版互不影响 ✓）" + ("｜与原版同号" if same else "")
                    else:
                        auth_txt = "登录态：凭证就绪（账号独立，不会被分身登录覆盖 ✓）"
                    auth_color = OK_GREEN
                elif p.is_clone:
                    auth_txt, auth_color = "登录态：尚未初始化（点「初始化/修复环境」）", AMBER
                else:
                    auth_txt, auth_color = "登录态：未检测到凭证文件（请先登录一次原版）", AMBER
            if uid:
                tag = ""
                if p.is_clone:
                    tag = "（与原版同号）" if (orig_uid and uid == orig_uid) else "（独立账号）"
                card["acct"].configure(text=f"账号：{nick or '已登录'}   UID {uid[:8]}…{tag}")
            else:
                card["acct"].configure(text="账号：未读取到（未登录）")
            card["auth"].configure(text=auth_txt, fg=auth_color)
            # counts
            sess_cnt = "-"
            skill_cnt = "-"
            if os.path.isfile(p.db_path):
                try:
                    import sqlite3

                    con = sqlite3.connect(f"file:{p.db_path}?mode=ro", uri=True, timeout=2)
                    sess_cnt = str(con.execute("SELECT COUNT(*) FROM sessions WHERE deleted_at IS NULL").fetchone()[0])
                    con.close()
                except Exception:
                    pass
            if os.path.isdir(p.skills_dir):
                try:
                    skill_cnt = str(sum(1 for n in os.listdir(p.skills_dir) if not n.startswith(".") and os.path.isdir(os.path.join(p.skills_dir, n))))
                except Exception:
                    pass
            card["meta"].configure(text=f"会话：{sess_cnt}   自定义 Skills：{skill_cnt}")
            # close button state
            if "close" in card["btns"]:
                card["btns"]["close"].configure(state="normal" if running else "disabled")
        if st.get("last_sync_at"):
            rep = st.get("last_report") or {}
            s = rep.get("sessions") or {}
            sk = rep.get("skills") or {}
            self.status_right.configure(
                text=(
                    f"上次同步 {st['last_sync_at']}（{rep.get('reason','')}）｜写入 {s.get('sessions_written',0)} · 增量命中 {s.get('cache_hits',0)}"
                    f" · 删除同步 {s.get('deleted',0)} · 延后 {s.get('deferred_active',0)} · 备份省略 {s.get('backups_skipped',0)}"
                    + (f" · 筛选跳过 {s.get('filtered_out',0)}" if s.get("filtered_out") else "")
                    + (f" · 缺目录删除 {s.get('deleted_missing_cwd',0)}" if s.get("deleted_missing_cwd") else "")
                    + f" · {rep.get('duration_ms',0)}ms"
                )
            )

    def refresh_session_catalog(self):
        """Collect sessions across all 4 instances for the cross-account continue tab."""
        rows = []
        seen = {}
        for key, p in self.profiles.items():
            if not os.path.isfile(p.db_path):
                continue
            try:
                import sqlite3

                con = sqlite3.connect(f"file:{p.db_path}?mode=ro", uri=True, timeout=3)
                con.row_factory = sqlite3.Row
                for r in con.execute("SELECT id, title, custom_title, model, context_window, updated_at, cwd, status FROM sessions WHERE deleted_at IS NULL ORDER BY updated_at DESC LIMIT 100"):
                    d = dict(r)
                    d["profile"] = key
                    rows.append(d)
                con.close()
            except Exception:
                pass
        # group by session id, pick newest as representative, collect where present
        by_id = {}
        for r in rows:
            by_id.setdefault(r["id"], []).append(r)
        self.session_catalog = []
        for sid, lst in by_id.items():
            lst.sort(key=lambda x: int(x.get("updated_at") or 0), reverse=True)
            rep = dict(lst[0])
            rep["present_in"] = [self.profiles[x["profile"]].label for x in lst]
            self.session_catalog.append(rep)
        self.session_catalog.sort(key=lambda x: int(x.get("updated_at") or 0), reverse=True)
        tree = self.sess_tree
        tree.delete(*tree.get_children())
        for rep in self.session_catalog[:80]:
            title = (rep.get("custom_title") or rep.get("title") or "(未命名会话)")[:48]
            tstr = time.strftime("%m-%d %H:%M", time.localtime(int(rep.get("updated_at") or 0) / 1000)) if rep.get("updated_at") else "-"
            tree.insert("", "end", iid=rep["id"], values=(title, rep["present_in"][0] if rep.get("present_in") else "-", rep.get("model") or "-", "点选查看映射", tstr))
        self._log("INFO", f"会话列表已刷新：共 {len(self.session_catalog)} 个会话")

    def _on_session_select(self, _event=None):
        sel = self.sess_tree.selection()
        if not sel:
            return
        sid = sel[0]
        rep = next((x for x in self.session_catalog if x["id"] == sid), None)
        if not rep:
            return
        target_key = self._target_key_from_label(self.var_target.get())
        tp = self.profiles[target_key]
        cat = load_model_catalog(tp)
        mapped, cw, note = resolve_model_for_target(rep.get("model"), cat)
        self.sess_info.configure(text=f"→ 目标 {tp.label}：{note}（上下文窗口 {cw or '自动'}）｜当前存在于：{'、'.join(rep.get('present_in') or [])}")

    def _target_key_from_label(self, label: str) -> str:
        for k, p in self.profiles.items():
            if p.label == label:
                return k
        return "ai-main"

    def _auto_sync_enabled(self) -> bool:
        return str(self.config.get("sync_mode", "manual")) == "auto" and bool(self.config.get("auto_daemon", True))

    def _update_mode_pill(self):
        try:
            if self._auto_sync_enabled():
                self.pill_label.configure(text="● 自动同步中", bg=RUN_BG, fg=OK_GREEN)
            else:
                self.pill_label.configure(text="● 手动同步模式 · 点「立即同步」", bg=MANUAL_BG, fg=AMBER)
        except Exception:
            pass

    # ------------------------------------------------------------------ options
    def on_options_changed(self):
        try:
            iv = int(self.var_interval.get())
        except Exception:
            iv = 20
        iv = max(10, min(300, iv))
        self.config.update(
            {
                "cross_brand": bool(self.var_cross.get()),
                "sync_skills": bool(self.var_skills.get()),
                "sync_user_config": bool(self.var_cfg.get()),
                "auto_daemon": True if bool(self.var_auto_sync.get()) else False,
                "sync_mode": "auto" if bool(self.var_auto_sync.get()) else "manual",
                "delete_missing_cwd": bool(self.var_cwd.get()),
                "auto_clean_old_backups": bool(self.var_clean.get()),
                "split_forks": bool(self.var_split_forks.get()),
                "dedupe_same_account": bool(self.var_dedupe.get()),
                "backup_retention_days": int(self.config.get("backup_retention_days", 90) or 90),
                "repair_missing_cwd": True,
                "auto_start_windows": bool(self.var_autostart.get()),
                "sync_interval_sec": iv,
            }
        )
        save_user_config(self.config)
        self.daemon.config = self.config
        self.engine.config = self.config
        self._apply_autostart()
        self._update_mode_pill()
        self._log("INFO", f"同步选项已保存（同步方式：{'自动' if self._auto_sync_enabled() else '手动（点「立即同步信息」）'}）")

    def _apply_autostart(self):
        try:
            import winreg

            key_path = r"Software\Microsoft\Windows\CurrentVersion\Run"
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, key_path, 0, winreg.KEY_SET_VALUE) as k:
                if self.config.get("auto_start_windows"):
                    if getattr(sys, "frozen", False):
                        cmd = f'"{sys.executable}" --tray-only'
                        winreg.SetValueEx(k, "WorkBuddyMultiSync", 0, winreg.REG_SZ, cmd)
                else:
                    try:
                        winreg.DeleteValue(k, "WorkBuddyMultiSync")
                    except FileNotFoundError:
                        pass
        except Exception:
            pass

    # ------------------------------------------------------------------ progress
    @staticmethod
    def _fmt_eta(sec: Optional[float]) -> str:
        if sec is None:
            return "正在估算剩余时间…"
        try:
            s = float(sec)
        except Exception:
            return ""
        if s <= 0.6:
            return "即将完成"
        if s < 60:
            return f"剩余约 {int(round(s))} 秒"
        m, rem = divmod(int(round(s)), 60)
        return f"剩余约 {m} 分 {rem} 秒"

    def _show_progress(self, snap: dict):
        tk = self.tk
        if not self._progress_visible:
            try:
                self.progress_frame.pack(fill="x", padx=22, pady=(0, 8), before=self.body_frame)
            except Exception:
                self.progress_frame.pack(fill="x", padx=22, pady=(0, 8))
            self._progress_visible = True
        if self._progress_hide_job is not None:
            try:
                self.root.after_cancel(self._progress_hide_job)
            except Exception:
                pass
            self._progress_hide_job = None
        pct = int(snap.get("percent") or 0)
        try:
            self.progress_bar.configure(value=pct)
        except Exception:
            pass
        phase = snap.get("phase") or "同步中"
        detail = snap.get("detail") or ""
        eta_txt = self._fmt_eta(snap.get("eta_sec"))
        elapsed = snap.get("elapsed_sec") or 0
        if snap.get("done"):
            ok = snap.get("ok", True)
            self.progress_bar.configure(value=100)
            self.progress_label.configure(
                text=f"{'✓ 同步完成' if ok else '⚠ 同步结束（有警告/错误，详见日志）'} · 耗时 {elapsed:.1f} 秒",
                fg=OK_GREEN if ok else AMBER,
            )
            self.status_hint.configure(text="")
            # auto-hide after a short delay
            self._progress_hide_job = self.root.after(2600, self._hide_progress)
            return
        self.progress_label.configure(
            text=f"⟳ {phase}  {pct}%  ·  {eta_txt}  ·  已用 {elapsed:.1f} 秒" + (f"  ·  {detail}" if detail else ""),
            fg=TEXT,
        )
        self.status_hint.configure(text=f"同步中 {pct}% · {eta_txt}")

    def _hide_progress(self):
        self._progress_hide_job = None
        try:
            self.progress_frame.pack_forget()
        except Exception:
            pass
        self._progress_visible = False

    # ------------------------------------------------------------------ actions
    def on_sync_now(self):
        def job():
            rep = self.daemon.sync_now("手动同步信息", force_full=True)
            self._after_sync_log(rep)
            self.ui_q.put(("refresh_cards", None))
            self.ui_q.put(("refresh_sessions", None))

        self._run_bg(job, "开始手动同步信息（四端全量，同账号/不同账号通用）…")

    def _after_sync_log(self, rep: dict):
        s = rep.get("sessions", {}) or {}
        sk = rep.get("skills", {}) or {}
        flt = rep.get("filter") or {}
        f_note = ""
        if flt.get("since_ts"):
            f_note += f"，筛选时间之后 {s.get('filtered_out', 0)} 个会话跳过"
        if flt.get("only_sessions"):
            f_note += f"，仅同步指定 {len(flt['only_sessions'])} 个会话"
        if s.get("deleted_missing_cwd"):
            f_note += f"，缺工作目录删除 {s['deleted_missing_cwd']}"
        if s.get("workspaces_added") or s.get("workspaces_updated") or s.get("aux_rows_added"):
            f_note += (
                f"，工作区登记 +{s.get('workspaces_added', 0)}，附加数据 +{s.get('aux_rows_added', 0)} 行"
            )
        if s.get("edge_mapping_reset"):
            f_note += f"，云端映射重置 {s['edge_mapping_reset']} 条（重启后按当前账号重传）"
        self.log_q.put(
            (
                "OK" if not rep.get("errors") else "ERROR",
                f"同步信息完成：写入 {s.get('sessions_written', 0)} 项次，删除同步 {s.get('deleted', 0)} 项次，"
                f"延后活跃 {s.get('deferred_active', 0)}，Skills 更新 {sk.get('skills_updated', 0)}{f_note}",
            )
        )

    def _run_filtered_sync(self, reason: str, since_ts: Optional[int], only_session_ids: Optional[list]):
        def job():
            rep = self.daemon.sync_now(reason, force_full=True, since_ts=since_ts, only_session_ids=only_session_ids)
            self._after_sync_log(rep)
            self.ui_q.put(("refresh_cards", None))
            self.ui_q.put(("refresh_sessions", None))

        self._run_bg(job, f"开始{reason}…")

    def on_sync_filter_dialog(self):
        """Manual sync filter dialog: time range (last N days) and/or a single conversation."""
        tk = self.tk
        ttk = self.ttk
        p = self.profiles.get("cn-main")
        win = tk.Toplevel(self.root)
        win.title("筛选同步 · 选择要导入的数据范围")
        win.configure(bg=PANEL)
        win.geometry("620x560")
        win.transient(self.root)
        win.grab_set()
        try:
            win.iconbitmap(_icon_path("manager"))
        except Exception:
            pass

        tk.Label(
            win,
            text="① 按时间筛选：只同步该时间之后有更新的会话",
            bg=PANEL,
            fg=TEXT,
            font=("Microsoft YaHei UI", 10, "bold"),
            anchor="w",
        ).pack(fill="x", padx=18, pady=(16, 6))
        var_time = tk.StringVar(value="all")
        time_row = tk.Frame(win, bg=PANEL)
        time_row.pack(fill="x", padx=18)
        for val, txt in (
            ("all", "全部"),
            ("1", "近 1 天"),
            ("3", "近 3 天"),
            ("5", "近 5 天"),
            ("7", "近 7 天"),
            ("30", "近 30 天"),
            ("custom", "自定义"),
        ):
            tk.Radiobutton(
                time_row,
                text=txt,
                variable=var_time,
                value=val,
                bg=PANEL,
                fg=TEXT,
                activebackground=PANEL,
                activeforeground=TEXT,
                selectcolor="#0f172a",
                font=("Microsoft YaHei UI", 9),
                bd=0,
                highlightthickness=0,
                cursor="hand2",
            ).pack(side="left", padx=(0, 10))
        var_days = tk.StringVar(value="3")
        tk.Label(time_row, text="天数", bg=PANEL, fg=MUTED, font=("Microsoft YaHei UI", 9)).pack(side="left", padx=(4, 4))
        tk.Spinbox(
            time_row,
            from_=1,
            to=365,
            width=4,
            textvariable=var_days,
            bg=CARD,
            fg=TEXT,
            buttonbackground=CARD,
            relief="flat",
            highlightthickness=1,
            highlightbackground=BORDER,
            font=("Microsoft YaHei UI", 9),
        ).pack(side="left")

        tk.Label(
            win,
            text="② 只导入某一个对话框（可选；选中后只同步这一个会话，忽略上面的时间条件）",
            bg=PANEL,
            fg=TEXT,
            font=("Microsoft YaHei UI", 10, "bold"),
            anchor="w",
        ).pack(fill="x", padx=18, pady=(14, 6))
        search_row = tk.Frame(win, bg=PANEL)
        search_row.pack(fill="x", padx=18, pady=(0, 6))
        tk.Label(search_row, text="搜索标题：", bg=PANEL, fg=MUTED, font=("Microsoft YaHei UI", 9)).pack(side="left")
        var_q = tk.StringVar(value="")
        ent = tk.Entry(
            search_row,
            textvariable=var_q,
            bg=CARD,
            fg=TEXT,
            insertbackground=TEXT,
            relief="flat",
            highlightthickness=1,
            highlightbackground=BORDER,
            font=("Microsoft YaHei UI", 9),
        )
        ent.pack(side="left", fill="x", expand=True)

        lb_frame = tk.Frame(win, bg=PANEL)
        lb_frame.pack(fill="both", expand=True, padx=18, pady=(0, 8))
        lb = tk.Listbox(
            lb_frame,
            bg="#0c0e13",
            fg=TEXT,
            selectbackground="#24406b",
            selectforeground=TEXT,
            relief="flat",
            highlightthickness=1,
            highlightbackground=BORDER,
            font=("Microsoft YaHei UI", 9),
            activestyle="none",
            exportselection=False,
        )
        lb.pack(side="left", fill="both", expand=True)
        lsb = ttk.Scrollbar(lb_frame, orient="vertical", command=lb.yview)
        lsb.pack(side="right", fill="y")
        lb.configure(yscrollcommand=lsb.set)

        try:
            if not self.session_catalog:
                self.refresh_session_catalog()
        except Exception:
            pass
        catalog = list(self.session_catalog or [])
        visible: list[dict] = []

        def fill_list(*_a):
            q = (var_q.get() or "").strip().lower()
            lb.delete(0, "end")
            visible.clear()
            for it in catalog:
                title = str(it.get("title") or it.get("custom_title") or "（无标题）")
                if q and q not in title.lower():
                    continue
                ts = it.get("updated_at") or it.get("last_activity_at") or 0
                try:
                    ts_txt = time.strftime("%m-%d %H:%M", time.localtime(int(ts) / 1000.0)) if ts else "-"
                except Exception:
                    ts_txt = "-"
                visible.append(it)
                lb.insert("end", f"  {ts_txt}   {title[:44]}   · {str(it.get('sid') or it.get('id') or '')[:8]}")

        fill_list()
        var_q.trace_add("write", lambda *a: fill_list())

        sel_row = tk.Frame(win, bg=PANEL)
        sel_row.pack(fill="x", padx=18, pady=(0, 6))
        var_sel = tk.StringVar(value="（未指定：按上面的时间条件同步）")

        def on_pick(_e=None):
            idx = lb.curselection()
            if not idx:
                return
            it = visible[idx[0]]
            sid = str(it.get("sid") or it.get("id") or "")
            title = str(it.get("title") or it.get("custom_title") or "（无标题）")
            var_sel.set(f"已选会话：{title[:36]}（{sid[:8]}）")

        lb.bind("<<ListboxSelect>>", on_pick)
        tk.Label(sel_row, textvariable=var_sel, bg=PANEL, fg=SOFT_BLUE, font=("Microsoft YaHei UI", 9), anchor="w").pack(side="left")

        def clear_pick():
            lb.selection_clear(0, "end")
            var_sel.set("（未指定：按上面的时间条件同步）")

        self._mk_btn(sel_row, "清除选择", clear_pick, "ghost", small=True).pack(side="right")

        tk.Label(
            win,
            text="说明：时间筛选只影响「会话」，删除传播、Skills、账号/个性化设置照常处理；未选中的会话保持原样，不会被删除或覆盖。",
            bg=PANEL,
            fg=MUTED,
            font=("Microsoft YaHei UI", 8),
            anchor="w",
            justify="left",
            wraplength=580,
        ).pack(fill="x", padx=18, pady=(0, 8))

        btn_row = tk.Frame(win, bg=PANEL)
        btn_row.pack(fill="x", padx=18, pady=(0, 14))

        def do_start():
            idx = lb.curselection()
            only_ids = None
            since_ts = None
            if idx:
                it = visible[idx[0]]
                sid = str(it.get("sid") or it.get("id") or "")
                if sid:
                    only_ids = [sid]
            else:
                mode = var_time.get()
                if mode == "custom":
                    try:
                        days = max(1, min(365, int(var_days.get())))
                    except Exception:
                        days = 3
                    since_ts = int((time.time() - days * 86400) * 1000)
                elif mode != "all":
                    try:
                        days = int(mode)
                    except Exception:
                        days = 1
                    since_ts = int((time.time() - days * 86400) * 1000)
                if since_ts is None:
                    # nothing selected at all: confirm full sync instead of silently doing everything
                    from tkinter import messagebox

                    if not messagebox.askyesno("确认", "你没有选择时间范围也没有选择会话，将执行四端全量同步。继续吗？", parent=win):
                        return
            reason_bits = []
            if only_ids:
                reason_bits.append("仅同步所选会话")
            elif since_ts:
                try:
                    reason_bits.append("仅同步 " + time.strftime("%m-%d %H:%M", time.localtime(since_ts / 1000.0)) + " 之后的会话")
                except Exception:
                    reason_bits.append("按时间筛选同步")
            reason = "筛选同步（" + "，".join(reason_bits or ["全量"]) + "）"
            win.destroy()
            self._run_filtered_sync(reason, since_ts, only_ids)

        self._mk_btn(btn_row, "开始同步", do_start, "primary").pack(side="left", padx=(0, 8))
        self._mk_btn(btn_row, "取消", win.destroy, "normal").pack(side="left")
        ent.focus_set()

    def on_sync_selected_session(self):
        """Sync only the conversation selected in the cross-account continue tab."""
        sel = self.sess_tree.selection()
        if not sel:
            from tkinter import messagebox

            messagebox.showinfo("提示", "请先在上面的列表里选中一个会话，再点「仅同步所选会话到四端」。", parent=self.root)
            return
        sid = str(sel[0] or "")
        if not sid:
            self._log("WARN", "未能识别所选会话 ID，请用「筛选同步…」对话框选择会话")
            return
        self._run_filtered_sync("筛选同步（仅同步所选会话）", None, [sid])

    def on_refresh_windows(self):
        def job():
            rt = self.daemon.get_runtime(force_poll=True)
            any_ok = False
            for key, p in self.profiles.items():
                if not p.is_clone:
                    continue
                if rt.get(key, {}).get("running"):
                    port = CLONE_DEBUG_PORTS.get(key)
                    ok, msg = reload_profile_window(port) if port else (False, "未配置调试端口")
                    self.log_q.put(("OK" if ok else "WARN", f"{p.label}: {msg}"))
                    any_ok = any_ok or ok
            if not any_ok:
                self.log_q.put(("WARN", "没有可刷新的运行中分身（原版无调试端口，可重启原版或等待其自行刷新列表）"))

        self._run_bg(job)

    def on_open_backups(self):
        try:
            os.startfile(str(self.engine.backups_root))
        except Exception as e:
            self._log("WARN", f"无法打开备份目录: {e}")

    def on_prepare_clone(self, key: str):
        def job():
            rt = self.daemon.get_runtime(force_poll=True)
            res = self.engine.ensure_clone_ready(key, runtime=rt)
            self.log_q.put(("OK", f"{self.profiles[key].label} 环境初始化/修复完成"))
            self.ui_q.put(("refresh_cards", None))

        self._run_bg(job, f"正在初始化/修复 {self.profiles[key].label} 环境（复制 keyblob/配置/技能并同步会话）…")

    def on_launch_profile(self, key: str, do_sync: bool = True):
        """Unified launch for all four instances: with pre-sync or without sync."""
        def job():
            p = self.profiles[key]
            rt = self.daemon.get_runtime(force_poll=True)
            if rt.get(key, {}).get("running"):
                # Same-account guard also applies when the clone is already running
                if p.is_clone and self.config.get("dedupe_same_account", False):
                    conflict = same_account_conflict(self.profiles, key, rt)
                    if conflict:
                        op = self.profiles[conflict["orig"]]
                        close_profile(self.engine, key, log=lambda lv, m: self.log_q.put((lv, m)), wait_s=6.0)
                        msg = (
                            f"{p.label} 与 {op.label} 登录的是同一个账号「{conflict['nickname']}」，"
                            f"已自动关闭 {p.label}。如需同时使用，请点「切换账号…」给分身换一个不同账号。"
                        )
                        self.log_q.put(("WARN", msg))
                        self.ui_q.put(("alert", {"type": "dup_account_closed", "message": msg}))
                        self.ui_q.put(("refresh_cards", None))
                        return
                self.log_q.put(("INFO", f"{p.label} 已在运行（PID {rt[key]['pids']}）"))
                if p.is_clone:
                    port = CLONE_DEBUG_PORTS.get(key)
                    if port:
                        ok, msg = reload_profile_window(port)
                        self.log_q.put(("OK" if ok else "WARN", f"{p.label}: {msg}"))
                self.ui_q.put(("refresh_cards", None))
                return
            res = launch_profile(
                self.engine, key, log=lambda lv, m: self.log_q.put((lv, m)), config=self.config, do_sync=do_sync
            )
            if res.get("conflict"):
                self.ui_q.put(("alert", {"type": "dup_account_closed", "message": res.get("message") or ""}))
            elif res.get("already_running"):
                self.log_q.put(("INFO", f"{p.label} 已在运行"))
            elif res.get("message"):
                self.ui_q.put(("alert", {"type": "info", "message": res["message"]}))
            self.ui_q.put(("refresh_cards", None))

        self._run_bg(job, f"准备 {self.profiles[key].label}：" + ("同步数据并启动…" if do_sync else "跳过同步，直接启动…"))

    def on_launch_clone(self, key: str):
        """Backward-compatible alias (tray menu / shortcuts): sync then launch."""
        self.on_launch_profile(key, True)

    def on_launch_nosync(self, key: str):
        self.on_launch_profile(key, False)

    def on_close_clone(self, key: str):
        def job():
            ok = close_profile(self.engine, key, log=lambda lv, m: self.log_q.put((lv, m)))
            if ok:
                if self._auto_sync_enabled():
                    self.daemon.sync_now(f"{self.profiles[key].label}退出后回写同步", force_full=False)
                else:
                    self.log_q.put(("INFO", "手动同步模式：关闭后不自动同步；需要时点「立即同步」"))
            self.ui_q.put(("refresh_cards", None))

        self._run_bg(job)

    # ------------------------------------------------------------------ accounts
    def on_switch_account(self, key: str):
        """Account vault dialog: pick which saved account this instance should be logged into."""
        tk = self.tk
        p = self.profiles[key]
        # make sure the account currently in use is saved before offering the list
        try:
            capture_profile(p, backup_root=self.engine.backups_root, reason="ui-open", log=lambda lv, m: self.log_q.put((lv, m)))
        except Exception:
            pass
        accounts = list_accounts(p.brand)
        ident = current_identity(p)
        usage = usage_map(self.profiles)

        win = tk.Toplevel(self.root)
        win.title(f"切换账号 · {p.label}")
        win.configure(bg=BG)
        win.geometry("760x500")
        win.minsize(660, 440)
        win.transient(self.root)
        try:
            win.grab_set()
        except Exception:
            pass
        tk.Label(win, text=f"{p.label} · 选择要登录的账号", bg=BG, fg=TEXT, font=("Microsoft YaHei UI", 13, "bold")).pack(anchor="w", padx=16, pady=(14, 2))
        if ident.get("uid") and not ident.get("logged_out"):
            cur_txt = f"当前账号：{ident.get('nickname') or '已登录'}（UID {str(ident.get('uid'))[:8]}…）"
        else:
            cur_txt = "当前账号：未登录"
        tk.Label(win, text=cur_txt, bg=BG, fg=MUTED, font=("Microsoft YaHei UI", 9)).pack(anchor="w", padx=16)
        tk.Label(
            win,
            text="账号库：%LOCALAPPDATA%\\WorkBuddyMultiSync\\accounts\\<品牌>\\<uid>\\ ｜ 任意实例登录过的新账号会自动收录到这里，切换无需重新登录",
            bg=BG,
            fg=MUTED,
            font=("Microsoft YaHei UI", 8),
        ).pack(anchor="w", padx=16, pady=(2, 8))

        body = tk.Frame(win, bg=PANEL, highlightbackground=BORDER, highlightthickness=1)
        body.pack(fill="both", expand=True, padx=16, pady=(0, 8))
        lb = tk.Listbox(
            body,
            bg=PANEL,
            fg=TEXT,
            selectbackground="#243a63",
            selectforeground=TEXT,
            activestyle="none",
            relief="flat",
            bd=0,
            highlightthickness=0,
            font=("Microsoft YaHei UI", 10),
            height=10,
        )
        lb.pack(side="left", fill="both", expand=True, padx=8, pady=8)
        sb = self.ttk.Scrollbar(body, orient="vertical", command=lb.yview)
        sb.pack(side="right", fill="y")
        lb.configure(yscrollcommand=sb.set)

        uids: list[str] = []
        default_idx = None
        for m in accounts:
            uid = m.get("uid") or ""
            if not uid:
                continue
            nick = m.get("nickname") or "(未命名账号)"
            hint = m.get("uin") or m.get("email") or ""
            used = "、".join(self.profiles[k].label for k in usage.get(uid, []))
            used_txt = f"使用中：{used}" if used else "未使用"
            is_cur = uid == ident.get("uid") and not ident.get("logged_out")
            mark = "●" if is_cur else "○"
            upd = time.strftime("%m-%d %H:%M", time.localtime(int(m.get("updated_at") or 0) / 1000))
            line = f" {mark}  {nick}    UID {uid[:8]}…    {used_txt}"
            if hint:
                line += f"    {hint}"
            line += f"    更新 {upd}"
            lb.insert("end", line)
            if is_cur:
                default_idx = len(uids)
            uids.append(uid)
        if default_idx is not None:
            lb.selection_set(default_idx)
            lb.activate(default_idx)
        elif uids:
            lb.selection_set(0)
        else:
            lb.insert("end", "  （账号库为空：请先在任一实例登录一次账号，登录后会自动收录）")

        info_lbl = tk.Label(win, text="", bg=BG, fg=AMBER, font=("Microsoft YaHei UI", 8), anchor="w", justify="left", wraplength=720)
        info_lbl.pack(fill="x", padx=16)

        def selected_uid():
            sel = lb.curselection()
            if not sel or not uids or sel[0] >= len(uids):
                return None
            return uids[sel[0]]

        def do_apply(launch_after: bool):
            uid = selected_uid()
            if not uid:
                info_lbl.configure(text="请先在列表中选择一个账号")
                return
            meta = next((m for m in accounts if m.get("uid") == uid), {})
            label = meta.get("nickname") or uid[:8]
            win.destroy()
            self._run_bg(lambda: self._switch_account_job(key, uid, launch_after), f"正在把 {p.label} 切换到账号「{label}」…")

        bar = tk.Frame(win, bg=BG)
        bar.pack(fill="x", padx=16, pady=(0, 14))
        self._mk_btn(bar, "切换并启动该实例", lambda: do_apply(True), "primary").pack(side="left", padx=(0, 8))
        self._mk_btn(bar, "仅切换（不启动）", lambda: do_apply(False), "normal").pack(side="left", padx=(0, 8))
        self._mk_btn(bar, "取消", win.destroy, "ghost").pack(side="right")
        tk.Label(bar, text="运行中会先自动关闭该实例再切换；切换前自动备份当前凭证", bg=BG, fg=MUTED, font=("Microsoft YaHei UI", 8)).pack(side="left", padx=8)

    def _switch_account_job(self, key: str, uid: str, launch_after: bool):
        p = self.profiles[key]

        def cb(lv, m):
            self.log_q.put((lv, m))

        rt = self.daemon.get_runtime(force_poll=True)
        was_running = bool(rt.get(key, {}).get("running"))
        if was_running:
            self.log_q.put(("INFO", f"{p.label} 正在运行，先关闭以切换账号…"))
            ok = close_profile(self.engine, key, log=cb)
            if not ok:
                self.log_q.put(("ERROR", f"{p.label} 未能关闭，已取消切换账号"))
                return
            time.sleep(1.0)
        try:
            res = apply_account(p, uid, backup_root=self.engine.backups_root, log=cb)
        except AccountError as e:
            self.log_q.put(("ERROR", f"切换账号失败: {e}"))
            self.ui_q.put(("refresh_cards", None))
            return
        self.ui_q.put(("refresh_cards", None))
        label = res.get("nickname") or uid[:8]
        if launch_after:
            if was_running:
                time.sleep(1.0)
            launch_with_sync(self.engine, key, log=cb, config=self.config)
            self.log_q.put(("OK", f"{p.label} 已使用账号「{label}」启动"))
        else:
            self.log_q.put(("OK", f"{p.label} 已切换账号为「{label}」，点「启动分身」即可进入"))
        self.ui_q.put(("refresh_cards", None))

    def on_audit(self):
        def job():
            self.log_q.put(("INFO", "开始对 4 个实例进行会话体检（只读快照，不影响运行中的客户端）…"))
            results = {}
            total_issues = 0
            for key, p in self.profiles.items():
                try:
                    aud = audit_profile(self.engine, p, log=lambda lv, m: self.log_q.put((lv, m)))
                except Exception as e:
                    aud = {"profile": key, "label": p.label, "issues": [], "summary": {}, "sessions_total": 0, "db_ok": False, "db_msg": str(e)}
                results[key] = aud
                total_issues += len(aud.get("issues") or [])
            self.last_audit = results
            self.ui_q.put(("audit_done", results))
            self.log_q.put(("OK" if total_issues == 0 else "WARN", f"体检完成：共发现 {total_issues} 个异常会话" if total_issues else "体检完成：4 个实例全部健康，未发现损坏会话 ✓"))

        self._run_bg(job)

    def on_repair(self):
        if not self.last_audit:
            self.log_q.put(("INFO", "请先点击「开始体检」"))
            return

        def job():
            fixed = 0
            for key, p in self.profiles.items():
                aud = self.last_audit.get(key)
                if not aud or not aud.get("issues"):
                    continue
                others = [q for k, q in self.profiles.items() if k != key]
                res = repair_profile(self.engine, p, audit=aud, other_profiles=others, log=lambda lv, m: self.log_q.put((lv, m)))
                fixed += res.get("repaired", 0)
            self.log_q.put(("OK", f"修复完成：共修复 {fixed} 个会话（修复前均已备份到 backups/repairs/）"))
            # re-audit
            results = {}
            for key, p in self.profiles.items():
                try:
                    results[key] = audit_profile(self.engine, p, log=lambda lv, m: self.log_q.put((lv, m)))
                except Exception as e:
                    results[key] = {"profile": key, "label": p.label, "issues": [], "summary": {}, "sessions_total": 0, "db_ok": False, "db_msg": str(e)}
            self.last_audit = results
            self.ui_q.put(("audit_done", results))
            self.ui_q.put(("refresh_cards", None))

        self._run_bg(job, "开始修复检测出的问题（自动备份 → 修复 → 复检）…")

    def on_continue_task(self):
        sel = self.sess_tree.selection()
        if not sel:
            self.log_q.put(("WARN", "请先在列表中选择一个要接手续聊的会话"))
            return
        sid = sel[0]
        target_key = self._target_key_from_label(self.var_target.get())
        tp = self.profiles[target_key]
        rep = next((x for x in self.session_catalog if x["id"] == sid), None)
        title = (rep.get("custom_title") or rep.get("title") or sid[:8]) if rep else sid[:8]

        def job():
            self.log_q.put(("INFO", f"正在把会话「{title[:24]}」同步到 {tp.label} 并做跨账号模型适配…"))
            res = self.daemon.sync_now(f"跨账号接手：{title[:16]} → {tp.label}", force_full=True)
            maps = res.get("model_mappings") or {}
            note_txt = "；".join(f"{k}（{v.get('note','')}）" for k, v in maps.items()) or "模型在目标账号可用或无需变更"
            rt = self.daemon.get_runtime(force_poll=True)
            running = rt.get(target_key, {}).get("running")
            launched = False
            if not running:
                launch_with_sync(self.engine, target_key, log=lambda lv, m: self.log_q.put((lv, m)), config=self.config)
                launched = True
                self.log_q.put(("OK", f"已启动 {tp.label}，会话已包含在其列表中"))
            elif tp.is_clone:
                port = CLONE_DEBUG_PORTS.get(target_key)
                ok, msg = reload_profile_window(port) if port else (False, "")
                self.log_q.put(("OK" if ok else "INFO", f"{tp.label}: {msg}"))
            self.ui_q.put(("continue_done", {"title": title, "target": tp.label, "model_note": note_txt, "launched": launched, "running": running}))
            self.ui_q.put(("refresh_cards", None))

        self._run_bg(job)

    # ------------------------------------------------------------------ pump
    def _pump(self):
        # drain logs
        try:
            while True:
                lv, msg = self.log_q.get_nowait()
                self._append_log(lv, msg)
        except queue.Empty:
            pass
        # drain ui events
        try:
            while True:
                ev, payload = self.ui_q.get_nowait()
                if ev == "status":
                    self.refresh_cards(payload)
                elif ev == "refresh_cards":
                    self.refresh_cards()
                elif ev == "refresh_sessions":
                    self.refresh_session_catalog()
                elif ev == "audit_done":
                    self._render_audit(payload)
                elif ev == "continue_done":
                    self._show_continue_done(payload)
                elif ev == "progress":
                    self._last_progress = payload
                    self._show_progress(payload)
                elif ev == "alert":
                    self._handle_alert(payload)
        except queue.Empty:
            pass
        if not self._closing:
            self.root.after(120, self._pump)

    def _handle_alert(self, alert: dict):
        if not alert:
            return
        from tkinter import messagebox

        atype = alert.get("type")
        msg = str(alert.get("message") or "")
        if not msg:
            return
        try:
            if atype == "dup_account_closed":
                messagebox.showwarning("同账号重复登录已自动处理", msg, parent=self.root)
            else:
                messagebox.showinfo(APP_DISPLAY_NAME, msg, parent=self.root)
        except Exception:
            pass

    def _append_log(self, lv: str, msg: str):
        ts = time.strftime("%H:%M:%S")
        self.log_text.configure(state="normal")
        self.log_text.insert("end", f"[{ts}] ", "TS")
        self.log_text.insert("end", f"[{lv}] ", lv if lv in ("INFO", "OK", "WARN", "ERROR") else "INFO")
        self.log_text.insert("end", f"{msg}\n")
        # limit lines
        if int(self.log_text.index("end-1c").split(".")[0]) > 1200:
            self.log_text.delete("1.0", "200.0")
        self.log_text.see("end")
        self.log_text.configure(state="disabled")

    def _render_audit(self, results: dict):
        tree = self.audit_tree
        tree.delete(*tree.get_children())
        total = 0
        code_names = {
            "cwd_missing": "工作目录缺失(4011静默打不开)",
            "transcript_missing": "正文文件缺失",
            "transcript_invalid": "正文损坏/结构非法",
            "stale_copies": "多目录副本不一致",
            "uid_mismatch": "user_id不匹配(列表不可见)",
            "space_orphan": "所属空间不存在",
        }
        for key, aud in results.items():
            for iss in aud.get("issues") or []:
                total += 1
                codes = "、".join(code_names.get(c, c) for c in iss["codes"])
                detail = str(iss.get("detail") or "")
                if "reason" in iss.get("detail", {}):
                    detail = iss["detail"]["reason"]
                tree.insert("", "end", values=(aud.get("label", key), str(iss.get("title"))[:28], codes, detail[:120]))
        if total == 0:
            self.audit_summary.configure(text="✓ 4 个实例全部健康：数据库完整、正文可读、工具配对与父链完整、cwd 有效、归属一致", fg=OK_GREEN)
        else:
            self.audit_summary.configure(text=f"发现 {total} 个异常会话（可点击「一键修复检测出的问题」，修复前自动备份）", fg=AMBER)

    def _show_continue_done(self, info: dict):
        tk = self.tk
        from tkinter import messagebox

        msg = (
            f"会话「{info['title'][:30]}」已同步到【{info['target']}】。\n\n"
            f"模型适配：{info['model_note']}\n\n"
            "已保留的无损上下文：\n"
            "  ✓ 完整历史消息与推理过程（单链 parentId，walkBranch 100% 可达）\n"
            "  ✓ 全部工具调用与结果（callId 配对完整）\n"
            "  ✓ 计划文件（plans）与 Todo 任务进度（tasks）\n"
            "  ✓ 工作目录文件产物（同一台电脑共享同一 cwd，AI 直接原地继续）\n\n"
            + ("目标实例已启动，请在列表打开该会话继续发送即可。" if info.get("launched") else "目标实例正在运行：已尝试刷新其界面，请在列表打开该会话继续发送即可。")
            + "\n\n提示：同一会话同一时间只在一个实例里发消息；若遇 4013「该会话正被其他实例占用」，请先关闭原实例中该会话页再发送。"
        )
        messagebox.showinfo("跨账号接手续聊已就绪", msg, parent=self.root)

    # ------------------------------------------------------------------ close
    def _on_close(self):
        if self.config.get("auto_daemon", True) and self.tray_icon is not None and not self._closing:
            self.root.withdraw()
            if not self._tray_tip_shown:
                self._tray_tip_shown = True
                try:
                    self.tray_icon.notify("已最小化到托盘，四端同步守护继续在后台运行。右键托盘图标可退出。", APP_DISPLAY_NAME)
                except Exception:
                    pass
            return
        self._quit_app()

    def _quit_app(self):
        if self._closing:
            return
        self._closing = True
        try:
            self.daemon.stop()
        except Exception:
            pass
        # Save every instance's personalisation (theme/skin/preferences) on exit.
        try:
            from .personalization import capture_all_preferences

            capture_all_preferences(self.profiles, log=lambda lv, m: None, reason="manager-exit")
        except Exception:
            pass
        if self._auto_sync_enabled():
            try:
                self.daemon.sync_now("退出前最终同步", force_full=False)
            except Exception:
                pass
        try:
            if self.tray_icon:
                self.tray_icon.stop()
        except Exception:
            pass
        try:
            self.root.quit()
            self.root.destroy()
        except Exception:
            pass

    def run(self):
        self.root.mainloop()


# ======================================================================
# Tray-only guard mode used by --launch cn|ai desktop shortcuts
# ======================================================================
def run_tray_guard(engine: SyncEngine, config: dict, clone_key: Optional[str] = None) -> None:
    """Headless tray daemon that keeps 4-way sync alive after launching a clone."""
    logs: list[str] = []

    def log_cb(lv, msg):
        ts = time.strftime("%H:%M:%S")
        line = f"[{ts}] [{lv}] {msg}"
        logs.append(line)
        del logs[:-200]

    engine.log_cb = log_cb
    daemon = SyncDaemon(engine, config, on_log=log_cb)
    daemon.start()

    try:
        import pystray
        from PIL import Image
    except Exception:
        # No tray support: keep process alive in background thread loop
        try:
            while True:
                time.sleep(1)
        except KeyboardInterrupt:
            pass
        return

    icon_name = f"clone_{engine.profiles[clone_key].brand}" if clone_key else "manager"
    image = Image.open(_png_path(icon_name))
    title = f"{APP_DISPLAY_NAME}"
    if clone_key:
        title = f"{engine.profiles[clone_key].label} · 四端同步守护中"

    def do_sync(icon=None, item=None):
        threading.Thread(target=lambda: daemon.sync_now("托盘手动同步", force_full=True), daemon=True).start()

    def open_manager(icon=None, item=None):
        _spawn_manager_gui()

    def open_clone(icon=None, item=None):
        if clone_key:
            p = engine.profiles[clone_key]
            rt = daemon.get_runtime(force_poll=True)
            if not rt.get(clone_key, {}).get("running"):
                threading.Thread(target=lambda: launch_with_sync(engine, clone_key, log=log_cb, config=config), daemon=True).start()

    def do_quit(icon=None, item=None):
        try:
            daemon.stop()
            daemon.sync_now("守护退出前最终同步", force_full=False)
        finally:
            icon.stop()

    items = [
        pystray.MenuItem("打开分身管理器", open_manager, default=True),
        pystray.MenuItem("立即全量同步", do_sync),
    ]
    if clone_key:
        items.append(pystray.MenuItem(f"打开{engine.profiles[clone_key].label}", open_clone))
    items += [pystray.Menu.SEPARATOR, pystray.MenuItem("退出同步守护", do_quit)]
    icon = pystray.Icon("wbms_guard", image, title, pystray.Menu(*items))
    try:
        icon.run()
    finally:
        daemon.stop()
