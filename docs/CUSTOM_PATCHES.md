# 增强补丁版说明（基于上游 `crt278979/workbuddy-multisync` v1.3.0）

本仓库在保持上游 MIT 许可证与版权声明的前提下，针对上游 v1.3.0（commit `c30d341`）在真实多账号、多实例、长期使用场景下暴露出的缺陷做了 6 组修复/增强，并附带一键复现安装脚本。

> 上游地址：https://github.com/crt278979/workbuddy-multisync

## 补丁总览

| 编号 | 模块 | 上游 v1.3.0 的问题 | 增强版修复 |
|---|---|---|---|
| 1 | `wbms/proc_tree.py`（新增）<br>`paths.py` / `profiles.py` / `launcher.py` / `daemon.py` / `gui.py` | **把克隆体的后台 daemon 子进程当成原版**：分身（如 `cn-clone`）派生的 `daemon-app-server` 子进程命令行不带 `--user-data-dir`，上游 `runtime_from_processes` / `get_profile_pids` 的 original fallback 直接把它划给 `cn-main`。导致只开 2 个分身界面却显示 4 个都在运行；点「关闭国内原版」实际 `taskkill` 了国内分身的 daemon（把好端端的分身搞坏）；同账号去重守护误判原版在线而误关分身。 | 新增进程家族归属：按 `PPID` 做父子连通分组，组内归属优先级 = 显式 `--user-data-dir` > 分身调试端口（19321/19322）> 启动器记录的根 PID（`state/launched_pids.json`）> 仅当全组无 `--user-data-dir` 时匹配对应品牌原版；孤儿 daemon-only 家族忽略。所有卡片状态、关闭按钮、守护共用此归属；`main_pids` 只含主窗口 Electron 进程，后台 daemon 不进关闭名单。 |
| 2 | `wbms/fork_split.py`（新增）<br>`sync_engine.py` | **分叉续聊被交叉拼接进同一条链**：上游 `merge_transcripts` 按 `conversationRequestId` 把两端的轮次按时间排序重建单链。若两端对同一对话各自续聊不同内容，A 的回答后会凭空插进 B 的新提问，模型上下文互相污染。 | 新增「分叉拆分」（默认 `split_forks=true`）：只把分叉点之后**双方都各有新轮次**识别为分叉（停在公共前缀的落后实例不拆，直接跟随主线）；主线留原 sid，分叉支另建确定性 UUIDv5 新会话（`原标题（分叉续聊）`），重写单链 `parentId`、`sessionId` 与 `plans` 路径，复制 `plans`/`tasks` 目录，写前整库与 `.jsonl` 快照到 `backups/repairs/<ts>_fork_*`，清理对应 `sync_cache` 项；幂等不重复拆，正在生成的会话跳过。受 GUI 选项栏开关控制；关闭开关即回到上游合并行为。 |
| 3 | `wbms/sync_engine.py`<br>`wbms/profiles.py` | **换账号后旧会话不跟随新账号**：增量缓存命中条件只看目标行 `row_stamp` 与上次写入是否一致，换账号后若行没变，`cache_hits` 直接跳过 `build_session_row_for_target`，109 条会话留在旧 `user_id` 下，新账号侧边栏只显示一部分。**国际版 5.13.x 凭证路径读错**：AI 5.13.4 已与 CN 5.13 一样按 `<configDir>/auth/<authId>.info` 存放凭证，上游 `auth_file_path` 仍按 5.12 读全局/home 下的旧凭证，把国际原版与国际分身的 `uid` 读反，进而写错全部会话的 `user_id` 归属。 | 增量缓存命中条件增加「目标端当前登录 `get_uid(target)` 等于目标行 `user_id`」（不满足则退出快路径走正常 row 更新，改 `user_id` 到当前账号）；`auth_file_path` / `clone_auth_target_path` 优先返回存在或有 `.logged-out`/`.migrated` 标记的 `<configDir>/auth/` 路径，保持对 AI 5.12 旧路径的兼容回退（全部合成测试通过）。 |
| 4 | `wbms/cleanup.py`（新增）<br>`profiles.py` / `sync_engine.py` / `gui.py` | 备份无过期清理机制，长期运行后 `backups/` 无限膨胀。 | 「90 天自动清理旧备份」默认开启（GUI 选项栏可关闭，`backup_retention_days` 可调）：只清理 MultiSync 自身 `backups/` 下的旧备份文件与全目录超期的 `repairs/` 快照、以及 CAS `history` 中超过 90 天的旧版本（**每个文件始终保留最新一份 CAS 内容**）。年龄按 `max(mtime, ctime)` 计算，防止 `copy2` 保留旧源文件 mtime 导致刚做的备份被立刻删掉。**绝不触碰聊天会话、正文 `.jsonl` 或 `accounts/` 账号库**。每次同步收尾每天最多执行一次。 |
| 5 | `recover_wbms.py`（新增，仓库根目录） | 上游恢复能力散落在 `backup_store` / `health` / GUI 体检里，被软删除的会话想按标题找回得手动翻 SQLite。 | 独立中文菜单找回与体检工具（双击桌面快捷方式即可运行，源码直跑不依赖 exe 打包）：支持一键找回缺失正文（先备份 DB 再全量同步+`repair_profile`）、按标题/ID 找回软删除会话（支持搜历史 DB 快照；清 `deleted_at` 并把 `updated_at` 刷到晚于删除墓碑）、只读体检、90 天备份清理预览与执行。每次写操作前先用 SQLite backup API 备份四端整库。 |
| 6 | `tools/setup_local.py`（新增）<br>`setup.bat`、`tools/build_exe.py`、`tools/install_release.py` | 上游打包脚本未处理 `TCL_LIBRARY`/`TK_LIBRARY` 环境变量污染（从 WorkBuddy 内部终端运行 PyInstaller 会误报 `tkinter installation is broken` 并排除 tkinter，产出的 GUI exe 打不开窗口）；build 失败或缺模块仍可能退出码为 0；exe 正在运行时安装因文件锁失败；安装目录不含 `app_src` 与找回工具。 | `setup.bat` / `python tools/setup_local.py` 一键完成：清环境变量 → 自动找带 tkinter 的 Python ≥3.10 → 隔离安装 `.build-deps`（多 PyPI 源自动回退）→ 跑测试 → 构建 exe（强制校验 tkinter 与新模块已打包，失败非零退出）→ 安装（exe 被占用时改名替换、拷贝 `app_src` 与 `recover_wbms.py`、生成找回工具快捷方式）→ 合并 `config.recommended.json`（不动现有用户开关，不改注册表启动项）。 |

## 默认配置对比

| 配置键 | 上游 v1.3.0 默认 | 本增强版默认（`config.recommended.json`） |
|---|---|---|
| `sync_mode` | `manual` | `manual`（用户明确要求手动同步，不自动合并正在聊的会话） |
| `auto_daemon` / `auto_start_windows` | `true` / `false` | `false` / `false`（关闭窗口即彻底退出，不写 HKCU Run） |
| `dedupe_same_account` | `true` | `false`（后台绝不自动关用户窗口） |
| `delete_missing_cwd` | `true`（工作目录丢了四端同步删会话） | `false`（保留并自动修复工作目录） |
| `split_forks` | 无（固定合并） | `true`（分叉拆成独立会话） |
| `auto_clean_old_backups` / `backup_retention_days` | 无 | `true` / `90`（仅清旧备份，不动聊天） |

## 一键复现（在另一台 Windows 电脑或其它用户机器上）

前置条件：
1. Windows 10/11 x64。
2. Python 3.10–3.13 64 位（推荐 python.org 官方安装包，**安装时勾选** `Add python.exe to PATH` 与 `tcl/tk and IDLE`）。
3. 已安装并**各自至少登录过一次**国内版 WorkBuddy 与国际版 WorkBuddy AI（用于探测四端数据目录与凭证格式；分身为独立目录，互不覆盖原版凭证）。

步骤：
```powershell
git clone https://github.com/<你的账号>/<仓库名>.git
cd <仓库名>
# 双击 setup.bat，或在终端运行：
python tools/setup_local.py
```

脚本结束后桌面会多出快捷方式：`WorkBuddy 分身管家`、`WorkBuddy 国内分身`、`WorkBuddy 国际分身`（开始菜单有对应副本）以及 `WorkBuddy 找回与体检工具`。

自检（不修改数据）：
```powershell
python app_src\main.py --version
python app_src\main.py --verify
python tests\test_synthetic.py
python tests\test_proc_and_fork.py
python "%LOCALAPPDATA%\Programs\WorkBuddyMultiSync\recover_wbms.py" --check
```

## 已验证环境与测试结果
- 验证系统：Windows 10/11 x64，Python 3.13（`D:\python3.13`），PyInstaller 6.x。
- 客户端环境：WorkBuddy 国内版 5.13.2、WorkBuddy AI 国际版 5.13.4（凭证位于各自 `<configDir>/auth/`），国际版 5.12 回退逻辑亦通过合成测试。
- 测试：
  - `tests/test_synthetic.py`：上游全套合成测试 + 分叉拆分与幂等断言更新，全部通过。
  - `tests/test_proc_and_fork.py`（新增）：精确复现「分身 daemon 无 `--user-data-dir` 被误判为原版」，断言原版关闭 PID 列表为空、守护不误关、顶层 stub 拉起原版、孤儿 daemon 忽略，以及 `split_forks=false` 时退回上游合并模式。全部通过。
