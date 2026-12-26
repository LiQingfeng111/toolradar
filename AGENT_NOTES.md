# ToolRadar — 开发笔记（给下一个接手的 agent）

## 当前进度（v0.1 打通）

已实现并跑通：
- 数据层：SQLite（WAL），`repos/favorites/feedback/downloads/runs/meta` 表。
- GitHub 客户端：urllib，Bearer token，403/429 重试，结果缓存。
- 发现：`collect.py` 查询模板（新项目 / 活跃新项目 / 语言 / 主题），`recommend.py` 打分（star 增速、活跃度、偏好、反馈），带推荐理由。
- 下载：`downloads.py` —— 平台/架构资产匹配（已修复 x86_64 被误判 32 位）、镜像回退（gh-proxy/ghproxy）、SHA-256、zip/tar 内容检查（不落盘解压）、源码浅克隆、`使用说明.md` 生成、`playbook.py` 给出下一步命令。
- 详情：`detail.py` 懒加载 README + Release 缓存（README 已修复：raw 媒体类型不能按 JSON 解析）。
- 本地 API：`server.py` 127.0.0.1 + 每启动随机 token（静态页免 token，API 需 token 或同源 Origin）。
- Web UI：`ui/` 原生 HTML/JS/CSS。已用 Playwright 打开验证：列表、详情弹窗、下载进度、推荐理由、README。
- 每日调度：`scheduler.py`（随 `serve` 启动的守护线程，30 秒一查；到点且 `last_discover_date != 今天` 才触发 `runner.start`；`last_discover_date` 由 `run_discovery` 写入 meta）。实测触发成功：30 个新项目、60 fetched。
- 桌面壳（第二轮）：`apps/shell/` C# WinForms + 官方 `Microsoft.Web.WebView2` NuGet 包。壳自己起 `python -m toolradar.cli serve --port 0`，读第二行 JSON（端口+token），导航到 `http://127.0.0.1:PORT/#token=TOKEN`。窗口顶部有 返回/刷新/打开下载目录。UI 与网页壳完全同一套。已用 PrintWindow 截图验证真实数据（`output/csharp_shell_fifth.png`）。
- 桌面壳启动器：`toolradar/desktop.py` 现在只负责找/构建/启动 `apps/shell/bin/Debug/net8.0-windows/ToolRadar.exe`；`ToolRadar.cmd` 也走它。
- Agent：`mcp.py` 自实现 stdio MCP（initialize/tools/list/tools/call），工具：toolradar_search / toolradar_download / toolradar_list；`matcher.py` 中英同义词 + 字段权重匹配。已用 JSON-RPC 实测三个 call。
- CLI：`python -m toolradar.cli`：init / discover / list / match / download / detail / assets / favorite / dismiss / config-save / serve / desktop / mcp。
- 测试：`tests/test_core.py` 15 个用例，全过。

## 第二轮的关键修复（2026-12-26）

1. **WebView2 在 C# 里是好的**：老结论"WebView2 本机不可用"是错的。真相是
   旧路子（PowerShell 加载 Office 插件里的旧 SDK + 非标准事件流）导致
   controller 创建 ERROR_BUSY。新建 .NET 8 `dotnet new winforms` + NuGet
   `Microsoft.Web.WebView2` + 独立 user-data 目录 → 一次成功（探针截图
   `output/csharp_wv2_probe.png`）。桌面壳已换成这个。
2. **`ui/app.js` 坏了一个括号**：下载成功提示的 `...(… ? … : …).map(...))`
   少了闭合，node --check 报 290 行 SyntaxError，导致整个脚本不执行、页面
   停在"加载中…"。已修。教训：改 `ui/app.js` 后必须 `node --check ui/app.js`。
3. **`serve` 的握手**：`cli serve` 现在打印两行：第一行是人类可读 URL，
   第二行是 `{"port": ..., "token": ...}`（`print(..., flush=True)`），壳读第二行。
4. **壳的 token**：`#token=...` 片段（不进服务端日志）；API 也认
   `X-ToolRadar-Token` 头；`ui/app.js` 同时兼容 `?token=`。
5. **壳里"打开下载目录"**：走 `window.chrome.webview.postMessage('open-downloads')`，
   C# 端调 `/api/health` 拿 `download_dir` 再 `Process.Start`。

## 关键踩坑记录（已修，别再踩）

1. **WebView2**：见上。不要再用 PowerShell 从 Office 插件 DLL 加载 WebView2。
   直接用 `apps/shell`（官方 NuGet）。如果以后要换 Tauri，先看 Rust 工具链是否可用。
2. **README 返回**：`Accept: application/vnd.github.raw+json` 返回正文（不是 JSON），必须按文本解；否则 JSONDecodeError。
3. **资产匹配**：正则要先匹配 `x86[_-]64 / x64 / amd64`，再匹配 32 位，否则 `x86_64` 被当成 i686（曾把 ripgrep 推荐成 32 位包）。
4. **Windows PowerShell 的 JSON**：大输出（> 5k）从 native 进程读取时曾被截断导致 ConvertFrom-Json 报 293 错。修复：在 ProcessStartInfo 上设置 `StandardOutputEncoding = UTF8` + WorkingDirectory。所有 CLI→PowerShell 调用都走 `Run-Cli`。
5. **同名目录**：先下载了 release zip 再下源码时，`git clone` 到同一目录会失败。修复：源码放 `<target>/<owner>__<repo>/repo`。
6. **DB 锁**：不要在循环里 `db.connect()` 后不 commit/close；`upsert_repo` 前要持有连接并 commit。SQLite WAL + timeout=30 已配。
7. **端口**：`desktop`/`serve` 传 0 让系统选端口（避免 "port in use" 直接崩）。
8. **WinForms 窗口截图**：桌面会话前台窗口可能是别的应用，用 `PrintWindow`（user32）可截到控件内容；截图脚本见成品终端命令。
9. **`serve` 进程被杀后**：它的监听 socket 可能残留；测试时先杀进程再确认端口。
10. **调度器只在进程存活时跑**：`serve` / 桌面壳开着才会检查；应用没开的那天不补跑。

## 未完成 / 下一步（按优先级）

1. **每日自动调度**：`Config.daily_hour` 已有字段；在 `server.py` 开一个后台线程每分钟检查是否到点、当天没跑过 `collect.run_discovery`。桌面壳不受影响。
2. **下载Release 按钮**：WinForms 底部目前只有"下载源码"；应加一个"下载安装包"——需要先 `assets` 查到 recommended asset，再 `download --release --asset NAME`（`cli assets` 已经有了）。或者在详情里给每个 asset 一个按钮。
3. **Web UI 与 WinForms 双壳**：两套壳共用 API/CLI。改 UI 时注意不要破坏 `ui/app.js` 里的 token 机制。
4. **token 设置**：WinForms 设置对话框现在走 `config-save` 环境变量（TOOLRADAR_SET_TOKEN / TOOLRADAR_SET_DIR），Token 用 DPAPI 加密存 config.json。
5. **v0.2 可选**：Tauri（若装 Rust toolchain）；定时推送桌面通知；每周报告；偏好页（语言/主题）在 WinForms 里补上；README 中文摘要（翻译 API 可选）；Hacker News/其他源扩召回。
6. **测试补充**：`download_asset` 用本地 HTTP server 的 fake asset 做集成测试；matcher 的 `_task_pairs` 边界（纯中文短词/纯英文/混合）再补几条。

## 目录速查

- 核心：`toolradar/*.py`（纯标准库，无 pip 依赖）
- 界面：`ui/index.html`、`ui/app.js`、`ui/style.css`
- 参考：`_ref/starpick`、`_ref/GitSonar`、`_ref/reporead`、`_ref/gitvoyager`
- 产物/截图：`output/`
- 文档：`README.md`（用户向）、本文件（开发向）
- 启动：`ToolRadar.cmd`（桌面），或 `python -m toolradar.cli serve`（网页），`python -m toolradar.cli mcp`（MCP）
