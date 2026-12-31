# 完整复现指南（从零到可用的桌面版）

> 目标：在一台 Windows 电脑上，从零复现本项目的全部流程 —— 调研、实现、测试、打包、安装、真机验证、发布。
> 每一步都给出命令与预期结果；凡是会改动本机数据的地方都标注了风险与备份方式。

## 0. 环境准备

| 项 | 要求 | 检查命令 |
|---|---|---|
| 系统 | Windows 10/11 x64 | `winver` |
| Python | 3.10+（本项目在 3.13.0 上开发验证） | `python --version` |
| Git | 任意较新版本（Windows 自带 Git Credential Manager） | `git --version` |
| 国内版 WorkBuddy | 已安装并**登录过**（数据在 `%USERPROFILE%\.workbuddy`） | 目录存在 `workbuddy.db` |
| 国际版 WorkBuddy AI | 已安装并**登录过**（数据在 `%USERPROFILE%\.workbuddy-ai`） | 目录存在 `workbuddy.db` |
| 浏览器 | Microsoft Edge（用于 GitHub 登录授权） | — |

获取代码：

```powershell
git clone https://github.com/sx317/workbuddy-multisync.git
cd workbuddy-multisync
```

> 运行时只需要 Python 标准库；打包与托盘需要额外依赖（见第 5 节）。
> 下文命令中的 `python` 指你的 Python 3.10+ 解释器（示例机器上是 `D:\python3.13\python.exe`）。

---

## 1. 逆向调研（只读，不修改、不转载官方代码）

`tools/asar_tool.py` 是一个零依赖的 asar 只读解包/检索器，用于确认 WorkBuddy 的真实行为。

### 1.1 找到安装位置与 app.asar

```powershell
# 国内版：D:\workbuddy\resources\app.asar            （5.11.x 扁平布局）
#         或 D:\workbuddy\versions\<ver>\resources\app.asar（5.13.x 版本化布局）
# 国际版：D:\workbuddy-ai\WorkBuddyAI\versions\<ver>\resources\app.asar
python tools\asar_tool.py "D:\workbuddy\resources\app.asar" find "main"
```

`asar_tool.py` 支持三种子命令：

```powershell
python tools\asar_tool.py <app.asar> find <子串>                 # 按路径查找
python tools\asar_tool.py <app.asar> grep <关键字>               # 全文检索（.js/.json）
python tools\asar_tool.py <app.asar> extract <路径或正则> <输出目录>   # 导出到目录（仅本地研究）
```

### 1.2 需要确认的关键事实（以及它们分别在哪里）

| 要确认的事实 | 检索关键字 | 结论 |
|---|---|---|
| 多实例隔离用哪些环境变量 | `WORKBUDDY_CONFIG_DIR`、`WORKBUDDY_INSTANCE_NUMBER`、`WORKBUDDY_DEEPLINK_SCHEMES` | 客户端原生支持，无需 patch |
| 单实例锁的键 | `requestSingleInstanceLock` | 以 `userData` 目录为键 |
| 数据目录布局 | `workbuddy.db`、`projects`、`tasks`、`plans`、`artifact-index`、`blobs` | 见 `docs/ARCHITECTURE.md` |
| 登录凭证路径与加密 | `auth`、`.info`、`keyblob`、`workbuddyStorage` | `keyblob` 包裹用户密钥；5.13.x 迁到 `<configDir>/auth/<authId>.info` |
| 侧边栏可见条件 | `transport`、`deleted_at`、`project_id`、`buddy_binding_json` | 见 `docs/ROOT_CAUSE.md` §1 |
| 会话安装/合并白名单 | `installSession`、`mergeSqliteDb` | 用于 `db_util.SESSION_COPY_COLS` |
| 正文结构与链 | `parentId`、`walkBranch`、`conversationRequestId` | 单链；四类链节点；见 `docs/ROOT_CAUSE.md` |
| 错误码含义 | `HISTORY_LOAD_FAILED`、`SESSION_CWD_UNAVAILABLE`、`SESSION_WRITER_BUSY` | 4010 / 4011 / 4013 等 |
| 模型目录位置 | `wb-product-config.json`、`product-config-snapshot` | 主作用域快照的 `data.models` |
| 工作目录键算法 | `compressWorkspacePathName`、`djb2` | 见 `docs/ROOT_CAUSE.md` §1 |

辅助脚本：

```powershell
python tools\find_launch_and_cwd.py     # 启动参数 / cwd 处理片段
python tools\find_internal_agent.py     # ACP / internal-agent 路由片段（自动探测安装目录，或设 WB_CN_DIR / WB_AI_DIR）
```

> `.research/` 是本地导出的研究片段，已在 `.gitignore` 中排除，**不会**也不应提交到仓库。

### 1.3 用本机真实数据核对结构（只读）

```powershell
python app_src\main.py --verify
```

预期输出类似（数字取决于你的会话数量）：

```text
[国内原版] db_ok=True sessions=10 healthy=10 issues=0 summary={}
[国内分身] db_ok=True sessions=10 healthy=10 issues=0 summary={}
[国际原版] db_ok=True sessions=10 healthy=10 issues=0 summary={}
[国际分身] db_ok=True sessions=10 healthy=10 issues=0 summary={}
```

> 分身还没建立时，分身两行会显示 `db_ok=False ... issues=0`，属于正常；完成第 3 步后再看。

---

## 2. 运行自包含测试（不依赖真实数据）

```powershell
python tests\test_synthetic.py
```

预期结尾：`ALL SYNTHETIC TESTS PASSED`。它在临时目录里生成四个假实例（假 `keyblob`、假认证文件、真实表结构的 SQLite、合成 JSONL、合成模型目录、合成 Skills），覆盖：

1. 模型映射：同 ID 保留 / 别名 / 同族 / 默认回退 / 空目录；
2. 分叉合并：双分支保留、单链可达、幂等、损坏与未配对工具调用被拒；
3. 四端同步：会话集合一致、已删除会话不传播、`user_id/transport/cloud` 字段规范、正文哈希一致、Todo/plans/子代理文件同步；
4. 模型映射结果、原账号模型不被镜像回写、重复同步零写入；
5. Skills：同步 + 残缺拦截 + 覆盖前备份 + SHA-256 校验；
6. 四端体检 0 问题；人为破坏正文与 `user_id` 后自动修复。

> 测试会把 `LOCALAPPDATA` 临时指向沙箱目录，不会触碰你真实的 `auth` 目录。

## 3. 真实数据副本测试（可选，但强烈建议）

```powershell
python tests\test_core.py
```

- 读取本机真实配置目录，但**只在 `%TEMP%` 的副本上**做同步；真实原版只读。
- 预期：真实正文全部通过严格校验 → 真实会话上的分叉合并 → 四端模拟互通（正文哈希一致、cwd 缺失会话被修复）→ 分叉续聊收敛 → Skills → 体检 → 修复，最后 `ALL CORE TESTS PASSED`。
- 若本机缺少国内版或国际版数据，会自动 `SKIP` 对应部分并以 0 退出。

---

## 4. 从源码运行与首次建立分身

```powershell
python app_src\main.py                 # 打开管理界面（首次会自动启动同步守护）
```

在界面中：

1. 确认四个卡片状态；「国内分身」「国际分身」显示 **「未运行」**、登录态为「凭证文件就绪」；
2. 点击两张分身卡片的 **「初始化/修复环境」**（等价于 `python app_src\main.py --prepare-clones`）：
   用同品牌原版的一致性快照建立分身数据库、复制 `keyblob` 与设备标识、绑定登录凭证、同步配置/身份文件，然后做一次全量同步；
3. 点击 **「启动分身（先同步）」**（等价于 `python app_src\main.py --launch cn` / `--launch ai`）。

命令行等价操作：

```powershell
python app_src\main.py --prepare-clones   # 只初始化/修复两个分身环境
python app_src\main.py --sync-now         # 手动全量同步一次并打印报告 JSON（含 deleted 删除同步计数）
python app_src\main.py --accounts         # 查看账号库（各账号昵称、UID、正在使用的实例）
python app_src\main.py --switch-account ai-clone <UID>   # 把某实例切换到账号库里的账号（运行中会先关闭）
python app_src\main.py --launch cn        # 同步 → 启动国内分身 → 托盘常驻守护
python app_src\main.py --launch ai        # 同步 → 启动国际分身 → 托盘常驻守护
python app_src\main.py --tray-only        # 只启动托盘守护（开机自启用）
python app_src\main.py --refresh-clone cn # 通过调试端口刷新运行中的分身窗口
```

### 4.0 账号独立、账号库与手动同步（v1.1.0）

- **默认手动同步**：`config.json` 中 `sync_mode` 默认 `"manual"`——打开管家后不会自动同步，点顶部「立即同步信息」才做四端全量同步（同账号/不同账号、是否同时运行都可以）；勾选「自动同步」则恢复定时（20 秒）+ 启动/退出事件触发。
- **删除同步**：在任意一端客户端删除会话，点「立即同步信息」后其余实例同步软删除；若删除后另一端又继续聊过（更新时间更新），则以较新续聊为准、不会误删。
- **切换账号**：卡片上点「切换账号…」→ 选择账号库中的账号 →「切换并启动该实例」。命令行等价：`--accounts` 查 UID，`--switch-account <profile> <UID>`。账号库路径 `%LOCALAPPDATA%\WorkBuddyMultiSync\accounts\<品牌>\<uid>\`（`auth.info`、`account-snapshot.json`、`meta.json`）。
- **从备份/快照导入账号**：`python tools\import_account.py --brand ai --auth <workbuddy-desktop-ai.info> --nickname <昵称>`。
- **国际版（AI 5.12.x）独立 home**：国际分身以 `USERPROFILE=<clone>\home` 启动（`ensure_clone_home` 创建 `WorkBuddy`、`WorkBuddy AI`、`Downloads`、`Desktop`、`Documents` 等 junction），凭证位于 `<clone>\home\AppData\Local\CodeBuddyExtension\Data\Public\auth\`，原版继续使用真实用户目录下的全局凭证 → 两者可同时登录不同账号。
- **验证隔离是否生效**：`python app_src\main.py --accounts` 查看「使用中」列表；或看分身日志 `Restored auth session from file, userId:` 是否为目标账号 uid。

### 4.1 真实分身端到端测试（会真实启动/关闭分身）

```powershell
python tests\test_e2e_clone.py cn ai
```

脚本会对每个分身：`launch_with_sync` → 等待进程 → 在分身日志里确认 `Restored auth session from file, userId:` 或 `AuthDoInitProbe ... hasSession=true`（登录态恢复）→ 通过调试端口读取窗口文本，核对昵称与最新会话标题可见 → 优雅关闭 → 退出后回写同步。报告写入 `tests/e2e_report.json`（含个人信息，已被 `.gitignore` 排除）。

> 说明：E2E 会真正打开并关闭分身窗口，请先保存原版里正在编辑的内容；同一时间只让一个测试实例运行。

---

## 5. 打包与安装桌面版

```powershell
# 5.1 依赖装进隔离目录（不污染全局 Python）
python -m pip install --target .build-deps -r requirements.txt

# 5.2 生成三套专属图标（需要 Pillow，从 .build-deps 导入）
python tools\make_icons.py
# 产物：assets\manager.{png,ico}、assets\clone_cn.{png,ico}、assets\clone_ai.{png,ico}

# 5.3 打包单文件 exe（PyInstaller onefile + windowed）
python tools\build_exe.py
# 预期输出：Built ...\dist\WorkBuddy分身管家.exe exists=True size=19xxxxxx in xx.xs

# 5.4 安装并创建快捷方式
python tools\install_release.py
# 预期输出：6 行 [OK] ...lnk、Installed to: %LOCALAPPDATA%\Programs\WorkBuddyMultiSync
```

`build_exe.py` 的要点：

- `--paths .build-deps`、`--add-data assets;assets`，隐藏导入 `pystray._win32`、`PIL.ImageTk` 等；
- 排除 `numpy/pandas/matplotlib/scipy/torch` 以控制体积；
- 输出 `dist\WorkBuddy分身管家.exe`（约 19 MB）。

`install_release.py` 的要点：

- 复制 exe 与 `assets/` 到 `%LOCALAPPDATA%\Programs\WorkBuddyMultiSync`，写入 `使用说明.txt`；
- 通过 ctypes 调用 `IShellLinkW` + `IPersistFile` 创建 `.lnk`（不依赖 PowerShell COM），在桌面与开始菜单各建 3 个：
  `WorkBuddy 分身管家.lnk`（无参数）、`WorkBuddy 国内分身.lnk`（`--launch cn`）、`WorkBuddy 国际分身.lnk`（`--launch ai`），分别绑定 `manager.ico` / `clone_cn.ico` / `clone_ai.ico`。

### 5.5 验证打包版 GUI

```powershell
# 启动安装后的 exe，等待 10 秒后截屏，再结束进程
python -c "import subprocess,time,os; from PIL import ImageGrab; exe=os.path.expandvars(r'%LOCALAPPDATA%\Programs\WorkBuddyMultiSync\WorkBuddy分身管家.exe'); p=subprocess.Popen([exe]); time.sleep(10); ImageGrab.grab().save('gui_check.png'); subprocess.run(['taskkill','/PID',str(p.pid),'/T','/F'])"
```

预期：窗口正常渲染四张卡片、选项栏、四个页签与实时日志，无乱码；日志出现 `[OK] 同步完成（...ms）… 校验 全部通过`。

---

## 6. 常见问题与排错

| 现象 | 原因 | 处理 |
|---|---|---|
| 分身启动后要求重新登录 | 分身 `keyblob` 与原版不一致，或 5.13.x 的 `auth/<authId>.info` 未就位 | 关闭分身，在管理器点「初始化/修复环境」重新对齐；看日志中的 `keyblob` SHA-256 与「已绑定登录凭证」 |
| 某端一直显示“已登出” | 存在 `.logged-out` 标记 | 只在原版重新登录一次，分身自动跟随（同步守护不会删除该标记） |
| 发消息提示 4013 会话被占用 | 同一会话在另一个实例仍打开 | 关闭另一端的该会话页面或退出该实例，再点「立即全量同步」 |
| 会话点不开 | `cwd` 不存在（4011） | 运行 `python app_src\main.py --verify`，在「对话体检与修复」里修复 |
| 官方自动更新后功能异常 | 新版本改了目录/认证结构 | 先跑 `--verify` 与 `--sync-now` 看日志；`profiles.py` 已适配 `versions\<ver>\` 与两种认证路径 |
| exe 被杀毒/SmartScreen 拦截 | 未签名单文件 exe | 选择“仍要运行”，或直接从源码运行 `python app_src\main.py` |
| `pip install` 很慢 | 网络 | 加 `-i https://pypi.tuna.tsinghua.edu.cn/simple` |
| 想恢复某次同步前的数据 | — | 关闭对应实例，把 `%LOCALAPPDATA%\WorkBuddyMultiSync\backups\...` 中的备份复制回原位置 |

日志与状态文件：

```text
%LOCALAPPDATA%\WorkBuddyMultiSync\
  config.json                 用户配置
  logs\sync.log               同步日志
  state\last_sync_report.json 最近一次同步报告
  backups\db\<pass>\<key>_workbuddy.db
  backups\jsonl\<pass>\<key>\<sid>.jsonl.<hash>.bak
  backups\skills\<pass>\<target>\skills\<name>\
  backups\repairs\...
  backups\files\...
```

---

## 7. 发布到 GitHub（维护者）

```powershell
git init
git add .
git status                               # 确认没有 .research / .build-deps / dist / e2e_report.json 等
git commit -m "feat: WorkBuddy MultiSync v1.0.0"
git branch -M main
git remote add origin https://github.com/sx317/workbuddy-multisync.git
git push -u origin main
```

创建 Release 并上传 `dist\WorkBuddy分身管家.exe`（需要已登录的 GitHub 凭据，见下）：

```powershell
# 方式一：GitHub CLI
gh release create v1.0.0 "dist\WorkBuddy分身管家.exe" --title "v1.0.0" --notes "首个版本"

# 方式二：用 Git Credential Manager 已保存的 token 调 REST API（仓库维护脚本未内置，可参考 GitHub Docs）
```

本仓库的首次推送使用了 Git Credential Manager 的浏览器登录（Edge）：

```powershell
git credential-manager github login --browser   # 浏览器中完成授权后，凭据由 Windows 凭据管理器保存
```

---

## 8. 复现检查清单

- [ ] `python tests\test_synthetic.py` → `ALL SYNTHETIC TESTS PASSED`
- [ ] `python tests\test_core.py` → `ALL CORE TESTS PASSED`（或全 SKIP）
- [ ] `python app_src\main.py --verify` → 四端 `issues=0`
- [ ] `python tests\test_e2e_clone.py cn ai` → 两个分身均 `auth_restored_in_log: true` 且窗口可见同步会话
- [ ] `python tools\build_exe.py` → `dist\WorkBuddy分身管家.exe` 生成
- [ ] `python tools\install_release.py` → 6 个快捷方式创建成功
- [ ] 启动安装后的 exe，界面正常、日志显示同步完成且校验通过
