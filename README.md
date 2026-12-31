# WorkBuddy 分身同步管家 · WorkBuddy MultiSync（增强补丁版）

> **本仓库说明**：本仓库基于上游 [`crt278979/workbuddy-multisync`](https://github.com/crt278979/workbuddy-multisync) **v1.3.0**（保留 MIT 许可证与原作者署名），是在真实四实例、多账号环境中长期使用后修复了上游多个高危缺陷的**增强补丁版**。下方部分功能表为上游原始文档，**默认行为请以本节与 [`docs/CUSTOM_PATCHES.md`](docs/CUSTOM_PATCHES.md) 为准**。
>
> **相比上游 v1.3.0 的关键改进**
> 1. **进程归属与防乱关修复**：按父子进程家族精确归属实例，原版/分身后台 daemon 不再串号（修复「只开 2 个显示 4 个运行」「点关闭原版误杀分身 daemon」）；默认关闭同账号自动关分身（`dedupe_same_account=false`），关闭窗口即彻底退出，不写注册表开机自启。
> 2. **分叉对话自动拆成两个独立会话**（`split_forks=true`）：同一对话在不同端各自聊出新内容时，保留主线 + 另建 `（分叉续聊）` 独立新会话，不再把两路不同上下文揉进同一条对话；重复同步幂等不重复拆。
> 3. **换账号归属与 AI 5.13 凭证路径修复**：修复增量缓存不校验当前登录 UID 导致换账号后旧会话隐藏的问题；适配国际版 5.13.x `<configDir>/auth/` 凭证路径（5.12 回退兼容）。
> 4. **安全默认值**：`delete_missing_cwd=false`（文件夹改名/移动不再触发四端同步删会话）、`sync_mode=manual`（只手动同步，不偷偷合并）。
> 5. **90 天旧备份自动清理**（`wbms/cleanup.py`）：只清理 MultiSync 自身超过 90 天的同步备份，每个文件至少留最新一份 CAS，绝不动聊天记录和账号库。
> 6. **找回工具 + 一键复现脚本**：根目录 `recover_wbms.py`（桌面快捷方式「WorkBuddy 找回与体检工具」）支持找回正文缺失/被软删会话、体检与备份清理；`setup.bat` 一键完成测试、打包、安装（自动规避 `TCL_LIBRARY` 污染）。
>
> **在任意 Windows 电脑上从零复现（推荐）**：安装官方 Python 3.10–3.13（勾选 `tcl/tk and IDLE` 与 `Add python.exe to PATH`）并登录过国内/国际 WorkBuddy 后：
> ```powershell
> git clone https://github.com/sx317/workbuddy-multisync.git
> cd workbuddy-multisync
> setup.bat          # 或: python tools\setup_local.py
> ```
> 完成后桌面即有 `WorkBuddy 分身管家` 与 `WorkBuddy 找回与体检工具` 快捷方式。详细技术说明见 [`docs/CUSTOM_PATCHES.md`](docs/CUSTOM_PATCHES.md)，找回步骤见 [`docs/防遗漏与找回指南.txt`](docs/防遗漏与找回指南.txt)。

[![Python](https://img.shields.io/badge/Python-3.10%2B-3776AB?logo=python&logoColor=white)](https://www.python.org/)
[![Platform](https://img.shields.io/badge/Platform-Windows%2010%2F11-0078D4?logo=windows&logoColor=white)](#)
[![License](https://img.shields.io/badge/License-MIT-green.svg)](LICENSE)
[![Tests](https://img.shields.io/badge/tests-synthetic%20%2B%20live--data%20%2B%20real%20E2E-brightgreen)](#测试与验证)

> 为 **WorkBuddy（国内版）** 与 **WorkBuddy AI（国际版）** 各做一个带专属图标、可并行运行的分身，
> 并让 **国内原版 / 国内分身 / 国际原版 / 国际分身** 四个实例共享同一份对话、登录态、用户配置与 Skills；
> 换账号（含海内外）继续任务时，模型上下文、Todo 进度与产物文件完整保留，**不失忆、不损坏、不用重复登录**。

![界面截图（已脱敏）](docs/images/screenshot.png)

> 截图中的昵称、UID、Windows 用户名路径已做马赛克处理。

---

## 目录

- [它解决什么问题](#它解决什么问题)
- [功能特性](#功能特性)
- [快速开始](#快速开始)
- [使用说明与注意事项](#使用说明与注意事项)
- [为什么别的同步工具会把对话“同步坏”](#为什么别的同步工具会把对话同步坏)
- [跨账号无损接手续聊是怎么做到的](#跨账号无损接手续聊是怎么做到的)
- [测试与验证](#测试与验证)
- [从源码构建与安装](#从源码构建与安装)
- [仓库结构](#仓库结构)
- [复现指南](#复现指南)
- [已知限制](#已知限制)
- [作者与许可证](#作者与许可证)
- [参考与致谢](#参考与致谢)

---

## 它解决什么问题

本机同时装了国内版 WorkBuddy 与国际版 WorkBuddy AI，两边各聊各的，想用分身并行处理任务时又会遇到：

1. 分身需要重新登录，登录后变成“新账号”，看不到原来的会话；
2. 用第三方工具直接复制 `workbuddy.db` / `projects/*.jsonl` 后，**点进同步来的对话显示已损坏或直接打不开**；
3. 国内账号积分用完想换国际账号继续，结果对面“失忆”，做到一半的 Todo、计划和上下文都没了；
4. 自己装的 Skills 不会跟着走。

本软件把这些问题一次解决，并且**不修改原版 WorkBuddy 的任何文件**（不注入、不打补丁、不替换 DLL）。

## 功能特性

| 能力 | 说明 |
|---|---|
| 两个带专属图标的分身 | 国内分身（蓝色角标）、国际分身（紫色角标）；独立数据目录、独立深链协议，与原版**并行运行互不冲突** |
| 四端会话互通 | 国内原版 ↔ 国内分身 ↔ 国际原版 ↔ 国际分身共享同一份会话（可关闭为“仅同品牌同步”） |
| 各实例账号独立 | 原版与分身可同时登录**不同账号**（国内 5.13.x 按配置目录分凭证；国际 5.12.x 给分身独立 `USERPROFILE` 主目录隔离全局凭证），在分身退出并登录新账号**不会**把原版切走 |
| 账号库与一键切换 | 任意实例登录过的账号自动收录到 `%LOCALAPPDATA%\WorkBuddyMultiSync\accounts\<品牌>\<uid>\`；卡片上点「切换账号…」即可把任意实例切到已保存账号并直接启动，无需重新登录 |
| 手动同步按钮 | 默认**手动同步**：点「立即同步」（顶部大按钮，或选项栏「自动同步」旁的「▶ 立即同步（手动）」）即对四端做一次同步——同账号 / 不同账号、是否同时运行都可用；可勾选「自动同步」恢复定时+事件触发 |
| 增量同步与备份 | 会话级指纹缓存 + 内容寻址备份（SHA-256 去重，每个文件保留最近 20 个版本），未变化内容不重复合并/校验/写入/备份；删除与归档留存增量备份和只增审计日志 |
| 删除同步 | 任意一端在客户端删除会话后，下次同步把该删除传播到其他实例（以删除时间为准；若删除后另一端又继续聊过，则以较新的续聊为准，不会被误删）；原工作目录已不存在的会话自动在四端同步删除（可关闭） |
| 手动筛选同步 | 手动同步时可按时间窗口（近 1/3/5/7/30 天或自定义）只导入最近会话，或只导入某一个/几个指定对话；删除传播同样遵守筛选 |
| 进度条与剩余时间 | 同步时显示阶段、百分比、会话完成数和剩余时间估算（按历史耗时标定，较准确），进度单调递增 |
| 重复登录保护（增强版默认关闭） | 上游默认开启同账号自动关分身；增强版 `dedupe_same_account=false` 默认不自动关闭任何窗口，可在选项栏勾选开启 |
| 进程家族精确归属（增强版新增） | 按 PPID 进程家族 + `--user-data-dir`/调试端口/启动 PID 记录识别实例，后台 daemon 不再冒充原版；关闭只作用于已核实的主窗口进程 |
| 分叉拆分为独立对话（增强版新增） | 两端对同一对话各自续聊了不同内容时自动拆成「原标题」+「原标题（分叉续聊）」两个独立会话，互不串上下文；可用 `split_forks` 开关关闭 |
| 找回工具与 90 天备份清理（增强版新增） | `recover_wbms.py` 一键找回缺失/软删会话（先自动备份整库）；只清理超过 90 天的同步备份（`auto_clean_old_backups`），绝不动聊天与账号库 |
| 个性化设置持久化 | 皮肤/主题等偏好设置（`preferences.json`）在同步、重启、切换账号后自动保留与恢复，原版与分身各自独立不互相覆盖 |
| 跨设备可见性修复 | 自动登记 `workspaces` 工作区、补齐 `session_turn_interruptions` / `session_model_switch_events` / `spaces` / `space_folders`；重置仍指向旧账号的 `edge-sync-mapping` 云端通道，客户端重启后按当前账号重传完整对话（解决跨设备只显示一部分、最新消息缺失） |
| 启动按键 | 每张卡片提供「启动分身/原版（先同步）」与「启动分身/原版（不同步）」两个按钮，点完「立即同步」无需再点「先同步」 |
| 防损坏同步 | 按轮次合并、按 id 去重、**重建单链 `parentId`**、校验工具调用配对，校验不过**拒绝写入**；写前整库快照 + 原子替换 |
| 无损接手续聊 | 同步 Todo(`tasks/`)、`plans/`、子代理与工具结果目录、artifact/changes 索引、blobs、file-history；跨品牌时自动做模型映射并保留 `context_window` |
| Skills 自动同步 | 最新版本胜出 + 补缺文件，覆盖前备份，写后 SHA-256 校验，失败自动回滚；残缺技能不传播 |
| 体检与修复 | 一键检查并修复：工作目录缺失（4011 静默打不开）、正文损坏、重复 id、工具不配对、`parentId` 断链、`user_id` 不匹配、空间孤儿 |
| 守护与托盘 | 守护常驻托盘、每 5 秒刷新四端状态并自动收录新登录账号；活跃会话自动延后，避免写冲突（4013） |
| 图形界面 + 命令行 | 深色 GUI（四端卡片、切换账号、立即同步、体检修复、接手续聊、原理说明）+ `--launch/--sync-now/--verify/--prepare-clones/--accounts/--switch-account` |

## 快速开始

### 方式 A：直接使用 Release 里的可执行文件（推荐）

1. 打开本仓库的 **[Releases](https://github.com/sx317/workbuddy-multisync/releases)** 页面，下载最新版 `WorkBuddy-MultiSync-v1.3.0-custom.exe`（即源码构建产物 `WorkBuddy分身管家.exe`，单文件、已内嵌图标与 assets）；
2. 双击运行即可（未签名，Windows SmartScreen 可能提示“未知发布者”，选择“仍要运行”）；
3. 在界面中点击 **「初始化/修复环境」** 准备两个分身，再点 **「启动分身（先同步）」**；之后需要同步时点 **「立即同步」**（顶部大按钮，或选项栏「自动同步」旁的「▶ 立即同步（手动）」；默认手动同步）；想换账号就点卡片上的 **「切换账号…」**。
4. 想要带专属图标的桌面/开始菜单快捷方式，可执行 `python tools\install_release.py`（会把 exe 安装到 `%LOCALAPPDATA%\Programs\WorkBuddyMultiSync` 并创建 6 个快捷方式，见方式 C），或手动创建指向该 exe 的快捷方式并选用 `assets\` 下对应图标。

### 方式 B：从源码运行（需要 Python 3.10+，推荐 3.13）

```powershell
git clone https://github.com/sx317/workbuddy-multisync.git
cd workbuddy-multisync
python app_src\main.py              # 打开管理界面（默认手动同步）
python app_src\main.py --verify     # 只读体检四个实例
python app_src\main.py --sync-now   # 手动同步一次（四端全量，同账号/不同账号通用）
python app_src\main.py --accounts   # 查看账号库中已保存的账号及其正在使用的实例
python app_src\main.py --switch-account ai-clone <UID>   # 把某实例切换到账号库中的账号
python app_src\main.py --launch cn  # 同步后启动国内分身并常驻托盘
python app_src\main.py --launch cn --no-sync      # 只启动国内分身，不先同步
python app_src\main.py --sync-now --sync-since-days 3   # 只同步近 3 天有更新的会话
python app_src\main.py --sync-now --sync-session <SID>  # 只同步指定会话
```

运行时**只用标准库**（`tkinter`、`sqlite3` 等）；`pystray` / `Pillow` 仅打包或使用托盘常驻时需要（见 [requirements.txt](requirements.txt)）。

### 方式 C：构建并安装桌面版

**增强版一键方式（自动跑测试 + 检查 tkinter + 生成找回工具快捷方式 + 合并安全默认配置）**：

```powershell
python tools\setup_local.py
# 或直接双击仓库根目录的 setup.bat
```

**上游手动三步（等价手动命令）**：

```powershell
python -m pip install --target .build-deps -r requirements.txt
python tools\make_icons.py          # 由官方图标生成 manager / clone_cn / clone_ai 三套图标
python tools\build_exe.py           # PyInstaller onefile → dist\WorkBuddy分身管家.exe
python tools\install_release.py     # 安装到 %LOCALAPPDATA%\Programs\WorkBuddyMultiSync 并建桌面/开始菜单快捷方式
```

完整步骤（含逆向调研、测试、真机 E2E、发布）见 **[docs/REPRODUCE.md](docs/REPRODUCE.md)**。

## 使用说明与注意事项

安装后桌面/开始菜单会出现 6 个带图标的快捷方式：

| 快捷方式 | 作用 |
|---|---|
| **WorkBuddy 分身管家** | 管理界面：四端状态、立即同步、刷新分身窗口、打开备份目录、四个功能页签 |
| **WorkBuddy 国内分身** | 先自动同步 → 启动国内分身（配置目录 `%USERPROFILE%\.workbuddy-2`，深链 `workbuddy2://`）→ 托盘常驻守护 |
| **WorkBuddy 国际分身** | 先自动同步 → 启动国际分身（`%USERPROFILE%\.workbuddy-ai-2`，深链 `workbuddyai2://`）→ 托盘常驻守护 |
| 开始菜单中的 3 个副本 | 同上 |

四个实例的数据目录：

| 实例 | 配置目录 | 说明 |
|---|---|---|
| 国内原版 | `%USERPROFILE%\.workbuddy` | 原版不动 |
| 国内分身 | `%USERPROFILE%\.workbuddy-2` | 独立目录，与原版并行 |
| 国际原版 | `%USERPROFILE%\.workbuddy-ai` | 原版不动 |
| 国际分身 | `%USERPROFILE%\.workbuddy-ai-2` | 独立目录，与原版并行 |

**注意事项**

- **各实例账号相互独立**：在分身里“退出登录”并登录新账号，只影响该分身，原版保持原账号（旧版把凭证互相同步导致原版被顶到新账号的问题已修复）。想切换某实例的账号：点卡片上的 **「切换账号…」**，选择账号库里的账号 →「切换并启动该实例」（运行中会先温和关闭，切换前自动备份当前凭证）。
- 国际分身（AI 5.12.x）运行在独立的主目录（`%USERPROFILE%\.workbuddy-ai-2\home`），其中 `WorkBuddy`、`WorkBuddy AI`、`Downloads`、`Desktop`、`Documents` 等目录以 junction 链接回真实目录，工作目录与文件位置保持不变；它的登录凭证存放在该主目录的 `AppData\Local\CodeBuddyExtension\Data\Public\auth\` 下，因此可与原版同时登录不同账号。
- **同步方式默认手动**：点 **「立即同步」** 对四端做一次同步；勾选「自动同步」则恢复定时（默认 20 秒）+ 实例启动/退出事件触发。无论四个实例是否同一账号、是否同时运行，手动同步都可用；正在生成中的会话会自动延后（保护 4013），下次同步补齐。顶部「⛃ 筛选同步…」可按时间窗口或指定会话只导入部分数据。
- **同步进度与剩余时间**：同步时窗口顶部显示进度条、当前阶段、百分比、已完成/总会话数与预计剩余时间。
- **重复登录保护（增强版默认关闭）**：增强版 `dedupe_same_account=false`，后台守护绝不自动关闭任何窗口；若手动在选项栏勾选开启，则同品牌原版与分身同时登录同一账号时自动关闭分身并弹窗提示。
- **原工作目录不存在的会话（增强版默认保留修复）**：增强版 `delete_missing_cwd=false` + `repair_missing_cwd=true`，文件夹被改名/移动时保留会话并自动映射有效目录，不再四端同步删除（上游 v1.3.0 默认是同步删除）。
- **跨设备只显示一部分 / 最新消息没同步**：同步会自动登记 `workspaces` 工作区、补齐附加会话表（中断标记、模型切换记录、空间目录），并重置仍指向旧账号的 `edge-sync-mapping` 云端通道；**重置后请完全退出并重新打开 WorkBuddy 客户端**，客户端会按当前账号重新上传完整对话，其他设备即可看到最新内容。
- **删除同步**：任意一端在客户端里删除会话，下次同步会把删除（软删除 `deleted_at`）同步到其他实例；若删除后另一端又继续聊过（更新时间更新），则以较新的续聊为准，不会被误删。
- 同一会话同一时间只在一个实例里发消息；若提示 `4013 该会话正被其他 WorkBuddy 实例占用`，关闭另一端的该会话页面或退出该实例后再发。
- 同步**不包含**定时任务（automations）定义，避免 4 个实例重复执行同一计划任务；任务产生的历史会话会正常同步。
- 增量备份位于 `%LOCALAPPDATA%\WorkBuddyMultiSync\backups\cas\`（按 SHA-256 去重，`state\backup_index.json` 索引，保留最近 20 个版本）；兼容旧版的 `{db,jsonl,skills,repairs,files}` 目录仍保留。删除/归档审计在 `state\deletions.jsonl`，增量缓存指纹在 `state\sync_manifest.json`。账号库位于 `%LOCALAPPDATA%\WorkBuddyMultiSync\accounts\`，日志位于 `...\logs\sync.log`。
- WorkBuddy 自动更新后若改变目录/认证结构，体检页会先报出来；本项目已适配 CN 5.11.x（扁平目录、全局认证文件）、CN 5.13.x（`versions\<ver>\`、`<configDir>\auth\<authId>.info`）与 AI 5.12.x（`versions\<ver>\`、全局 `%LOCALAPPDATA%\CodeBuddyExtension\Data\Public\auth\`）。

## 为什么别的同步工具会把对话“同步坏”

反编译官方 `app.asar`（只读调研，脚本见 `tools/asar_tool.py`，不转载官方代码）后，定位到 6 类会让“同步来的对话打不开/已损坏”的触发条件，并在实现中逐条规避：

| # | 根因 | 官方错误码 | 本软件的对策 |
|---|---|---|---|
| 1 | 会话 `cwd` 在本机不存在 | `4011 SESSION_CWD_UNAVAILABLE`（前端静默忽略，表现为点不开） | 缺失时按 `space.create_folder_path` → 安全兜底目录映射，并把新 `cwd` 写回四个实例 |
| 2 | 两端各自续聊产生**分叉**，多条分支挂同一个父节点 | `4010 HISTORY_LOAD_FAILED` | 增强版默认 `split_forks=true`：先识别真实分叉并**拆成两个独立会话**（各自线性单链，绝不交叉拼接）；关闭 `split_forks` 时回退上游方案：按 `conversationRequestId` 分轮次合并 → 全局**重建单链 `parentId`** |
| 3 | 直接拷贝 JSONL 留下半行、重复 id、工具调用不配对/重复 | `11148` / `11149` / `10009` | 写前 `validate_transcript_text` 严格校验，不通过**拒绝写入**并告警 |
| 4 | 直接复制 `workbuddy.db` 漏掉 WAL 或读到写入中间态 | 数据库损坏 | 读端用 SQLite 在线 `backup()` 一致性快照；写端 `BEGIN IMMEDIATE` 事务 |
| 5 | 目标会话正被另一实例写入时被覆盖 | `4013 SESSION_WRITER_BUSY` | 活跃会话（`status∈{working,running,streaming,pending}` 或 4 秒内被写入）延后同步 |
| 6 | 跨品牌照搬模型 ID 或窗口不匹配 | `11136 无该模型权限` | `model_map.py`：同 ID 保留 → 别名/关联 → 同族 → 目标默认，并修正 `context_window` |

详细的源码证据链、验证方式与错误码对照见 **[docs/ROOT_CAUSE.md](docs/ROOT_CAUSE.md)**。

## 跨账号无损接手续聊是怎么做到的

WorkBuddy 的“模型上下文”并不是存在某个账号云端，而是由客户端从本地会话正文 `projects/<key>/<sid>.jsonl` 的 `parentId` 链重建（`walkBranch(tip)` → 回放历史）。所以只要把**合法的、完整的正文链**带到目标账号，并在目标账号用可用模型继续，模型就不会“失忆”。本软件同步的内容包括：

- 会话行（`sessions` 表）：自动把 `user_id` 改写成目标实例当前登录账号，`transport='local'`，清理云端绑定字段，保证在侧边栏可见且不会被上传到错误账号；
- 正文 `.jsonl`：按轮次合并 + 单链重建 + 严格校验；
- 任务进度与产物：`tasks/<sid>/`（Todo）、`plans/<sid>/`（计划，路径按目标实例重写）、`projects/<key>/<sid>/`（子代理与工具结果）、`artifact-index`、`changes-index` / `changes-detail`、`blobs/`、`file-history/`；
- 模型：目标账号有同 ID 模型则原样保留（零损失）；没有则同族映射或回退到目标默认模型，并同步 `context_window`；**原账号自己的会话模型不会被镜像副本回写覆盖**（仅在对方确实更新、真的续做过时才跟随）。

换账号继续的操作：在另一个实例打开同一会话直接发消息即可（同一时间只在一端发）。四个实例共用同一台电脑的工作目录，任务产物文件原地共享。

## 测试与验证

```powershell
# 1) 自包含合成测试：不需要安装 WorkBuddy，任何机器可跑（约 3 秒）
python tests\test_synthetic.py

# 2) 真实数据副本测试：读取本机真实配置目录，但只在临时副本上做同步；无真实数据时自动 SKIP
python tests\test_core.py

# 3) 真实分身端到端（会真实启动/关闭分身，需已安装 WorkBuddy）
python tests\test_e2e_clone.py cn ai

# 4) 只读体检四个实例
python app_src\main.py --verify
```

已验证的结果（Windows 11 + Python 3.13.0，CN 5.13.2 / AI 5.12.4）：

- `tests/test_synthetic.py`：**ALL SYNTHETIC TESTS PASSED** —— 模型映射（同 ID/别名/同族/默认/空目录）、分叉合并（双分支保留、单链可达、幂等、损坏/未配对拒绝）、四端同步（集合一致、uid/transport/cloud 字段规范、正文哈希一致、Todo/plans/子代理文件同步）、模型映射与重复同步零漂移、Skills 同步与残缺拦截 + 备份、四端体检 0 问题、破坏后自动修复、**账号库（同/不同账号独立、自动收录、一键切换）**、**国际分身独立 home 隔离**、**删除同步（一端删除→四端软删除；删除后继续聊则以新续聊为准）**、**手动同步模式判定**、**他人电脑/用户文件夹聊天（空 cwd + 外部正文目录 + 外来 uid）完整同步与增量缓存/增量备份**；`tests/test_core.py` 真实数据副本回归全绿。
- `tests/test_core.py`：真实 21 个会话正文全部通过严格校验；真实会话上的分叉合并、四端模拟互通、分叉续聊收敛、Skills、体检、修复全部通过。
- `tests/test_e2e_clone.py`：真实启动国内分身与国际分身，日志确认 **恢复为原账号登录态**（`Restored auth session from file, userId: …` / `AuthDoInitProbe hasSession=true`），通过 DevTools 协议读取真实窗口文本，确认昵称与跨品牌同步来的会话可见；优雅关闭后回写同步成功。
- `--verify`：四端 `db_ok=True sessions=10 healthy=10 issues=0`。
- 打包后的 GUI 启动正常（见顶部截图）。

> 真实 E2E 的报告（`tests/e2e_report.json`）包含个人账号信息，已在 `.gitignore` 中排除，不会入库。

## 从源码构建与安装

```powershell
# 依赖隔离安装到 .build-deps（不污染全局 Python）
python -m pip install --target .build-deps -r requirements.txt

python tools\make_icons.py        # 生成 assets\manager|clone_cn|clone_ai.{png,ico}
python tools\build_exe.py         # → dist\WorkBuddy分身管家.exe（onefile, windowed）
python tools\install_release.py   # 安装 + 创建 6 个快捷方式 + 写入《使用说明.txt》
```

构建脚本会把 `assets` 一并打进 exe，并在安装目录保留一份供快捷方式引用图标。

## 仓库结构

```text
app_src/
  main.py                 入口：GUI / --launch / --sync-now / --verify / --prepare-clones / --tray-only
  wbms/
    paths.py              路径键算法、原子写、命名互斥锁、进程枚举与优雅关闭
    profiles.py           四实例发现（注册表/版本化目录）、uid/昵称、用户配置
    db_util.py            SQLite 一致性快照、事务写、会话行白名单构建
    jsonl_merge.py        对话正文解析、分轮次合并、单链重建、严格校验
    model_map.py          模型目录读取与跨账号模型映射
    auth_cfg.py           keyblob / 登录凭证 / 用户配置 / 身份文件同步
    sync_engine.py        同步引擎：会话、配套文件、blobs、Skills、工作区登记、附加表、云端映射修复
    progress.py           进度条 / 阶段 / 百分比 / 剩余时间估算（perf_stats 标定）
    personalization.py    皮肤/主题等偏好设置快照、恢复与合并
    accounts.py           账号库：收录、查看、一键切换实例登录账号
    sync_cache.py         会话级指纹缓存（增量同步快速路径）
    backup_store.py       内容寻址增量备份（SHA-256 去重、版本历史、删除审计）
    health.py             只读体检与备份优先修复
    launcher.py           分身启动参数与环境变量注入、关闭
    daemon.py             后台同步守护（进程事件 + 定时增量）
    cdp.py                DevTools 协议小客户端（刷新分身窗口 / 验证）
    gui.py                深色 tkinter 界面 + 系统托盘
assets/                   三套专属图标（png/ico）
tools/                    调研脚本（asar_tool 等）、图标生成、快捷方式、打包、安装
tests/                    合成测试、真实数据副本测试、真实 E2E、ACP 探针实验
docs/                     架构、根因分析、复现指南、调研笔记、脱敏截图
```

## 复现指南

所有操作流程（逆向调研 → 实现 → 测试 → 打包 → 安装 → 真机验证 → 发布）都写在 **[docs/REPRODUCE.md](docs/REPRODUCE.md)**，包括每一步的命令、预期输出和排错方法。设计与数据流见 **[docs/ARCHITECTURE.md](docs/ARCHITECTURE.md)**，调研笔记见 **[docs/RESEARCH_NOTES.md](docs/RESEARCH_NOTES.md)**。

## 已知限制

- 仅支持 Windows（依赖 Win32 注册表、命名互斥锁、`taskkill`、快捷方式 COM 接口）。
- 依赖 WorkBuddy 当前的本地数据布局；官方大版本改版后可能需要适配（体检页会先暴露异常）。
- 跨品牌映射到“同族/默认模型”时，若目标账号确实没有等价模型，续聊使用的将是目标端可用模型（同一任务上下文仍完整保留）。
- 独立 ACP CLI（`codebuddy-lite-wb.mjs`）无法复用桌面凭证，因此续聊验证走真实 Electron 分身；实验脚本保留在 `tests/acp_probe.py`、`tests/run_acp_smoke.py`。
- 不处理定时任务（automations）定义的同步，避免多实例重复执行。

## 作者与许可证

- **第一作者**：[crt278979](https://github.com/crt278979)
- **第二作者**：WorkBuddy AI（AI 结对作者）

以 [MIT License](LICENSE) 开源。详见 [AUTHORS.md](AUTHORS.md)。

## 参考与致谢

调研阶段参考了 GitHub 上高星的多开/沙箱/多账号项目（star 数为调研时实查）：

- [huiyadanli/RevokeMsgPatcher](https://github.com/huiyadanli/RevokeMsgPatcher)（约 40k★）：通过互斥体/多实例补丁实现微信多开 —— 启发我们先确认 WorkBuddy 是否**原生支持多实例隔离**，最终采用更安全的原生环境变量方案，而不是二进制补丁；
- [sandboxie-plus/Sandboxie](https://github.com/sandboxie-plus/Sandboxie)（约 20k★）：文件系统/注册表沙箱与快照 —— 启发我们用“快照 + 隔离目录 + 原子写”的思路做数据同步；
- [zetaloop/BetterWX](https://github.com/zetaloop/BetterWX)（约 1.4k★）：多账号共存与数据目录隔离的工程化做法。

以及 [PyInstaller](https://github.com/pyinstaller/pyinstaller)、[pystray](https://github.com/moses-palmer/pystray)、[Pillow](https://github.com/python-pillow/Pillow) 等开源项目。
