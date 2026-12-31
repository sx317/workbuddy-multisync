"""Install built exe + app_src + recovery tool + assets to %LOCALAPPDATA%/Programs/WorkBuddyMultiSync.

Also creates desktop / Start Menu shortcuts (including the Recovery & Audit tool shortcut).
Safe to re-run while the manager GUI is open: a locked running exe is renamed aside instead of failing.
"""
import argparse
import os
import shutil
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))
from make_shortcuts import create_shortcut  # noqa: E402

EXE_NAME = "WorkBuddy分身管家"
INSTALL_DIR = Path(os.environ.get("LOCALAPPDATA") or (Path.home() / "AppData" / "Local")) / "Programs" / "WorkBuddyMultiSync"
DESKTOP = Path(os.environ.get("USERPROFILE") or str(Path.home())) / "Desktop"
START_MENU = Path(os.environ.get("APPDATA") or (Path.home() / "AppData" / "Roaming")) / "Microsoft" / "Windows" / "Start Menu" / "Programs" / "WorkBuddy分身"


def readme_text() -> str:
    return """WorkBuddy 分身同步管家 v1.3.0 使用说明
==========================================

一、桌面图标
  • WorkBuddy 分身管家      —— 打开管理界面（四端状态、切换账号、立即同步、体检修复、跨账号接手续聊）
  • WorkBuddy 国内分身      —— 先同步，再启动国内版分身（蓝色角标），并常驻托盘守护同步
  • WorkBuddy 国际分身      —— 先同步，再启动国际版分身（紫色角标），并常驻托盘守护同步
  原版桌面图标保持不变，继续正常使用即可。

二、四个实例的数据目录
  国内原版：C:\\Users\\<你>\\.workbuddy        （不动原版，只读写会话/配置同步）
  国内分身：C:\\Users\\<你>\\.workbuddy-2      （独立数据目录，与原版并行运行，不冲突）
  国际原版：C:\\Users\\<你>\\.workbuddy-ai
  国际分身：C:\\Users\\<你>\\.workbuddy-ai-2
    └ 国际分身另有独立主目录 .workbuddy-ai-2\\home（WorkBuddy / WorkBuddy AI / Downloads / Desktop /
      Documents 等以 junction 链回真实目录），用于隔离国际版 5.12.x 的全局登录凭证。

三、登录态与账号（各实例账号相互独立，可一键切换）
  • 各实例账号互不影响：在分身里“退出登录”并登录新账号，只影响该分身，原版保持原账号。
    首次“初始化/修复环境”时会把同品牌原版当前账号复制给分身作为起点；之后互不覆盖。
  • 账号库：任意实例登录过的账号会自动收录到 %LOCALAPPDATA%\\WorkBuddyMultiSync\\accounts\\<品牌>\\<uid>\\
    （保存登录凭证、账号快照、昵称/UID 元数据）。
  • 切换账号：在实例卡片上点「切换账号…」→ 选择账号库里的账号 →「切换并启动该实例」
    （运行中会先温和关闭该实例；切换前自动备份当前凭证；也可选“仅切换（不启动）”）。
  • 命令行：python app_src\\main.py --accounts 查看账号库；
            python app_src\\main.py --switch-account <cn-main|cn-clone|ai-main|ai-clone> <UID>

四、同步方式（默认手动）与删除同步
  • 默认“手动同步”：点顶部「立即同步」或选项栏「自动同步」旁的「▶ 立即同步（手动）」即对四个实例
    做一次同步——无论四个实例是同一账号还是不同账号、是否同时运行都可以手动同步。勾选「自动同步」
    可恢复定时（20 秒）+ 实例启动/退出事件自动同步。
  • 增量同步与增量备份：未变化的会话不再重复合并/校验/写入，未变化的数据库/正文/技能不再重复备份，
    启动与同步速度大幅提升；他人电脑/用户文件夹下的聊天（空 cwd 或正文在 projects 之外）也能完整同步。
  • 删除同步：任意一端在客户端里删除会话后，下次同步会把该删除同步到其他实例（软删除）；
    若删除后另一端又继续聊过（更新时间更新），则以较新的续聊为准，不会被误删。
  • 正在生成中的会话会自动延后（保护 4013），下次同步补齐。
  • 手动筛选同步：顶部「⛃ 筛选同步…」可按时间窗口（近 1/3/5/7/30 天或自定义）或只导入某一个对话；
    命令行：--sync-now --sync-since-days 3 或 --sync-now --sync-session <SID>。
  • 启动按键：「启动分身/原版（先同步）」先同步再启动；「启动分身/原版（不同步）」只启动不同步。
  • 同步时显示进度条、百分比、会话数与预计剩余时间。
  • 同账号重复登录保护：默认关闭（dedupe_same_account=false），后台守护绝不自动关闭你的任何窗口；
    如需开启可在选项栏勾选「同品牌同账号同时登录时自动关闭分身」。
  • 原工作目录已不存在的会话：默认保留并自动修复工作目录（delete_missing_cwd=false），
    绝不因文件夹被改名/移动就把会话四端同步删除（可在选项栏改回）。
  • 分叉拆分（默认开启）：同一对话在不同端各自继续聊出新内容时，自动保留一条主线在原会话，
    其余分叉拆成独立新会话「原标题（分叉续聊）」，避免不同分支被揉进同一条上下文。
  • 个性化设置（皮肤/主题等）在同步、重启、切换账号后自动保留与恢复。
  • 跨设备只显示一部分/最新消息缺失：同步会自动登记工作区、补齐附加会话数据，并重置指向旧账号的
    云端会话映射；重置后请完全退出并重新打开 WorkBuddy 客户端，客户端会按当前账号重新上传完整对话。

五、四端会话互通与无损续聊
  • 默认开启 4 个实例共享会话记录（可在管理器“四端互通”复选框关闭为仅同品牌同步）。
  • 同步内容：会话数据库行（自动映射 user_id 为目标当前账号、transport=local、清理云端绑定）、
    正文 .jsonl（按轮次合并、按 id 去重、重建单链 parentId、校验工具调用配对，校验不过绝不写入）、
    子代理/工具结果目录、plans、tasks（Todo 进度）、artifact-index、changes-index/detail、blobs、file-history。
  • 跨账号模型适配：目标账号有同 ID 模型则原样保留；没有则自动映射同族模型或目标默认模型，并修正
    context_window，避免“无该模型权限(11136)”或窗口不匹配；原账号自己的会话模型不会被镜像副本覆盖。
  • 同一台电脑 4 个实例共用同一份工作目录（cwd），任务产物文件原地共享，换账号续聊时 AI 直接接着做。
  • 续聊小贴士：同一会话同一时间只在一个实例里发消息；如遇 4013“该会话正被其他 WorkBuddy 实例占用”，
    请先关闭原实例里该会话页面或退出原实例再发送。

六、安全与备份
  • 所有写入采用 SQLite 事务 / 临时文件原子替换；正在生成或刚写入 4 秒内的会话自动跳过延后同步。
  • 写库前用 SQLite backup API 生成一致性整库快照；覆盖正文/技能/凭证前均自动备份。
  • 增量备份位置：%LOCALAPPDATA%\\WorkBuddyMultiSync\\backups\\cas\\（按 SHA-256 内容寻址去重，
    每个逻辑文件保留最近 20 个版本，索引在 state\\backup_index.json；未变化内容不重复备份）。
    兼容旧版目录：db\\、jsonl\\、skills\\（incremental）、repairs\\、files\\。
  • 删除/归档不会销毁历史备份，并在 state\\deletions.jsonl 追加只增审计记录。
  • 恢复方法：先关闭对应 WorkBuddy 实例，再把备份文件复制回对应目录；或用 backup_store.restore_version。
  • 日志位置：%LOCALAPPDATA%\\WorkBuddyMultiSync\\logs\\sync.log

七、体检与修复
  管理器「对话体检与修复」可检查并修复：工作目录缺失（4011 静默打不开）、正文缺失/损坏、重复 id、
  工具调用不配对、parentId 断链、user_id 不匹配、多目录副本不一致、空间不存在等问题。
  对以前其他同步工具造成的损坏会话，可尝试“打捞修复”（坏行会完整保留在备份里）。

八、注意
  • 首次启动分身时如果分身尚未登录（极少数情况），请直接在分身窗口用原账号登录一次，或在原版登录后
    在卡片上点「切换账号…」选择账号。
  • 同步不包含定时任务（automations）定义，避免 4 个实例重复执行同一计划任务；任务产生的历史会话会正常同步。
"""


def _copy_tree_clean(src: Path, dst: Path) -> None:
    """Replace a directory tree cleanly, excluding __pycache__ / *.pyc."""
    if dst.exists():
        shutil.rmtree(dst, ignore_errors=True)
    shutil.copytree(src, dst, ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))


def main() -> int:
    ap = argparse.ArgumentParser(description="Install WorkBuddy MultiSync release")
    ap.add_argument("--python-exe", default="", help="Console python.exe path for the recovery-tool shortcut")
    args = ap.parse_args()

    exe_src = ROOT / "dist" / f"{EXE_NAME}.exe"
    if not exe_src.is_file():
        print("ERROR: exe not built yet:", exe_src)
        return 1
    INSTALL_DIR.mkdir(parents=True, exist_ok=True)
    exe_dst = INSTALL_DIR / f"{EXE_NAME}.exe"
    # Keep install dir tidy: remove stale .old.exe from earlier upgrades, and rename a
    # currently running exe to .old.exe so Windows file lock never blocks installation.
    stale_old = INSTALL_DIR / f"{EXE_NAME}.old.exe"
    if stale_old.exists():
        try:
            stale_old.unlink()
        except OSError:
            pass
    try:
        shutil.copy2(exe_src, exe_dst)
    except PermissionError:
        os.replace(exe_dst, stale_old)
        shutil.copy2(exe_src, exe_dst)
        print("Note: manager exe is currently running; new version installed, please close & reopen the GUI window.")

    # Install app_src (used by recover_wbms.py), recovery script and guides
    _copy_tree_clean(ROOT / "app_src", INSTALL_DIR / "app_src")
    for rel in ("recover_wbms.py", "README.md", "CHANGELOG.md", "docs/防遗漏与找回指南.txt"):
        s = ROOT / rel
        if s.is_file():
            shutil.copy2(s, INSTALL_DIR / Path(rel).name)

    assets_dst = INSTALL_DIR / "assets"
    assets_dst.mkdir(exist_ok=True)
    for f in (ROOT / "assets").iterdir():
        if f.is_file():
            shutil.copy2(f, assets_dst / f.name)
    (INSTALL_DIR / "使用说明.txt").write_text(readme_text(), encoding="utf-8-sig")

    icon_manager = str(INSTALL_DIR / "assets" / "manager.ico")
    icon_cn = str(INSTALL_DIR / "assets" / "clone_cn.ico")
    icon_ai = str(INSTALL_DIR / "assets" / "clone_ai.ico")
    workdir = str(INSTALL_DIR)

    shortcuts = [
        (DESKTOP / "WorkBuddy 分身管家.lnk", str(exe_dst), "", icon_manager, workdir, "WorkBuddy 分身同步管家 - 四端互通/体检修复/跨账号接手续聊"),
        (DESKTOP / "WorkBuddy 国内分身.lnk", str(exe_dst), "--launch cn", icon_cn, workdir, "启动国内版 WorkBuddy 分身（先自动同步，常驻托盘守护）"),
        (DESKTOP / "WorkBuddy 国际分身.lnk", str(exe_dst), "--launch ai", icon_ai, workdir, "启动国际版 WorkBuddy 分身（先自动同步，常驻托盘守护）"),
    ]
    for name, target, lnk_args, icon, wd, desc in shortcuts:
        ok = create_shortcut(str(name), target, args=lnk_args, icon=icon, workdir=wd, desc=desc)
        print(f"[{'OK' if ok else 'FAIL'}] {name}")
        # Start Menu copies
        sm = START_MENU / Path(name).name
        ok2 = create_shortcut(str(sm), target, args=lnk_args, icon=icon, workdir=wd, desc=desc)
        print(f"[{'OK' if ok2 else 'FAIL'}] {sm}")

    # Recovery & audit tool shortcut -> console python.exe + recover_wbms.py
    py_exe = args.python_exe or shutil.which("python.exe") or sys.executable
    rec_script = str(INSTALL_DIR / "recover_wbms.py")
    rec_name = "WorkBuddy 找回与体检工具.lnk"
    rec_desc = "找回缺失/被删会话、四端体检修复、旧备份清理（写操作前自动备份数据库）"
    for folder in (DESKTOP, START_MENU):
        lnk = folder / rec_name
        ok = create_shortcut(str(lnk), py_exe, args=f'"{rec_script}"', icon=icon_manager, workdir=workdir, desc=rec_desc)
        print(f"[{'OK' if ok else 'FAIL'}] {lnk} -> {py_exe}")

    print("Installed to:", INSTALL_DIR)
    print("Exe:", exe_dst, exe_dst.stat().st_size, "bytes")
    return 0


if __name__ == "__main__":
    sys.exit(main())
