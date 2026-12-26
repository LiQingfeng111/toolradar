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
- 桌面壳：`desktop.py` 纯 WinForms（菜单 + ListView + 底部按钮：详情/下载源码/收藏/忽略/浏览器打开 + 设置）。已验证窗口能显示真实数据（PrintWindow 截图见 `output/winforms_v2.png`）。
- Agent：`mcp.py` 自实现 stdio MCP（initialize/tools/list/tools/call），工具：toolradar_search / toolradar_download / toolradar_list；`matcher.py` 中英同义词 + 字段权重匹配。已用 JSON-RPC 实测三个 call。
- CLI：`python -m toolradar.cli`：init / discover / list / match / download / detail / assets / favorite / dismiss / config-save / serve / desktop / mcp。
- 测试：`tests/test_core.py` 10 个用例（资产分类、匹配、评分、Token DPAPI 加密），全过。
- WebView2 路线的结论见下。

## 关键踩坑记录（已修，别再踩）

1. **WebView2**：环境能创建，但 controller 创建必报 0x800700AA（ERROR_BUSY）。
   Microsoft 官方 issue #2446 确认是同一 user-data 文件夹对应的浏览器进程仍在
   /卡住。我们 159 runtime 在本机被系统组件占用着，换新用户目录、显式 browser 路径、
   WPF、C# 宿主都试过，仍是 busy。**因此桌面壳改成纯 WinForms ListView。**
   Web UI 仍可用：`python -m toolradar.cli serve` 打印带 token 的地址。
   如果以后要 WebView2，先确保 runtime 不共享 user data 且无僵尸进程，或者直接用 Tauri。
2. **README 返回**：`Accept: application/vnd.github.raw+json` 返回正文（不是 JSON），必须按文本解；否则 JSONDecodeError。
3. **资产匹配**：正则要先匹配 `x86[_-]64 / x64 / amd64`，再匹配 32 位，否则 `x86_64` 被当成 i686（曾把 ripgrep 推荐成 32 位包）。
4. **Windows PowerShell 的 JSON**：大输出（> 5k）从 native 进程读取时曾被截断导致 ConvertFrom-Json 报 293 错。修复：在 ProcessStartInfo 上设置 `StandardOutputEncoding = UTF8` + WorkingDirectory。所有 CLI→PowerShell 调用都走 `Run-Cli`。
5. **同名目录**：先下载了 release zip 再下源码时，`git clone` 到同一目录会失败。修复：源码放 `<target>/<owner>__<repo>/repo`。
6. **DB 锁**：不要在循环里 `db.connect()` 后不 commit/close；`upsert_repo` 前要持有连接并 commit。SQLite WAL + timeout=30 已配。
7. **端口**：`desktop`/`serve` 传 0 让系统选端口（避免 "port in use" 直接崩）。
8. **WinForms 窗口截图**：桌面会话前台窗口可能是别的应用，用 `PrintWindow`（user32）可截到控件内容；截图脚本见成品终端命令。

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
