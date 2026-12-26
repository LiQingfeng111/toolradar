# 技术决策记录（ADR）

> 每次改技术栈/方法都记在这里：为什么、换掉什么、带来什么、怎么验证的。
> 这是回应"你这个选择真的能达到目的吗"的凭证。

## ADR-001 桌面壳：WinForms + WebView2（被 ADR-002 取代）

**背景**：参考项目里 reporead 用 Tauri、starpick 用 pywebview、GitSonar 用
Python 内置网页壳。本机没有 Rust，装了会拖慢打通。

**决定**：WinForms + WebView2。

**实测失败**：环境能创建，但 controller 创建必报 `0x800700AA`（ERROR_BUSY）。
查 MicrosoftEdge/WebView2Feedback#2446：同一 user-data 目录的浏览器进程仍在，
就会被判 busy。我们试过换用户目录、显式运行时路径、WPF、C# 宿主，都失败。

**影响**：桌面壳只能退到纯 WinForms 列表。功能可用，但网页 UI 的完整交互
（搜索/筛选/详情弹窗）在桌面上没有，体验折损。

## ADR-002 桌面壳改为 C# WinForms + 正式 WebView2 SDK

**问题**：WinForms 列表达不到"UI 整洁、简单易懂"的目标；而 WebView2 本身的
报错不是 SDK 问题——是 Python 那套加载方式的问题（从 Office 插件里加载的
*旧版 SDK* + 非常规加载顺序 + 卡死的 PowerShell 进程链）。

**验证**：新建一个 .NET 8 `dotnet new winforms` 工程，加官方
`Microsoft.Web.WebView2` NuGet，写一个最简窗口 `EnsureCoreWebView2Async`
→ 成功渲染 https://example.com（截图 `output/csharp_wv2_probe.png`）。
同样的运行时（159.0.4402.78）在 C# 里正常。所以"WebView2 不可用"是伪结论。

**新架构**：
- C# WinForms 壳：一个 WebView2 窗口加载本地 UI（`ui/index.html`），
  把 Python 当 sidecar 起本地 API（`toolradar.cli serve`），用首页拿到的
  端口 + 每启动随机 token 拼出 URL 传给 WebView2。
- 桌面交互（打开下载目录、选目录）走 `window.chrome.webview.postMessage`
  给 C#，C# 用 `Process.Start`/FolderBrowserDialog 实现 → 不引 Node/Tauri。
- 构建：`dotnet publish -c Release -r win-x64 --self-contained false -p:PublishSingleFile=true`
  → 单个 exe（依赖 .NET 8 运行时；本机已装 SDK 8.0.428）。

**连锁反应（正面）**：UI 只维护一套（网页壳）；桌面壳只负责"窗口 + 桥"。
（负面）：分发时用户需要 .NET 8 Desktop Runtime；首次构建要 NuGet 还原。
**验证**：壳启动 → 窗口内显示今日推荐列表 → 点击"查看/下载"弹详情 →
下载按钮走 API → 成功后提示本地路径（待做，见 issue）。

## ADR-003 数据层：SQLite + 纯标准库 Python

**决定**：继续用 SQLite（WAL）；Python 核心保持标准库、不加依赖。

**为什么**：参考项目 starpick/GitSonar 用 SQLite 已证明切题；纯标准库意味着
用户不需要 pip install，Windows 上装 Python 就能跑。数据量（每日几十个新项目，
一年几万个）对 SQLite 毫无压力。

**风险**：SQLite 单写入者；我们只有一个采集线程 + 用户操作，WAL 足够。
**验证**：`discover` 真实跑通（30 个新项目落库）；单测 12 项全过。

## ADR-004 推荐：规则打分 + 反馈学习，不先上 LLM

**决定**：不调用 LLM 做推荐。打分 = star 增速 + 活跃度 + 语言/主题偏好 +
收藏/下载/忽略反馈；每条带"推荐理由"。

**为什么**：LLM 每天对几百个项目打分要花 API 钱、慢、不可复现；规则能解释
（UI 直接显示理由），而且 gitvoyager 的 taste 模型已证明"加权反馈"这条路
够用。LLM 留到 README 中文摘要（可选）。

**风险**：规则对新领域（没在偏好里的）召回弱；预留"发现模式"（不按偏好）。

## ADR-005 下载：Release 资产 + 浅克隆，不自动执行

**决定**：有 Release 下资产（平台/架构匹配、镜像回退、SHA-256）；无 Release
浅克隆源码；下载后生成 `使用说明.md` + 下一步命令。**不自动运行安装程序或
第三方脚本**——只给命令和路径。

**为什么**：自动执行用户不认识的代码风险太高；"告诉用户怎么用"已经完成
承诺。风险：用户多点一步。

## ADR-007 打包：PyInstaller sidecar + 自包含单文件壳

**问题**：用户不该装 Python 或 .NET 才能用。

**决定**：
- Python 核心用 PyInstaller 冻成一个 `toolradar-core.exe`（`--serve` / `--mcp` 两种模式，`ui/` 作为数据打包进去）。
- C# 壳 `dotnet publish -r win-x64 --self-contained true -p:PublishSingleFile=true` → `ToolRadar.exe`（约 155MB）。
- 壳优先用同目录的 `toolradar-core.exe`（打包态），找不到才回退 `python -m toolradar.cli serve`（开发态）。
- 握手：壳给 sidecar 一个临时文件路径（`TOOLRADAR_HANDSHAKE`），sidecar 原子写 `{port, token}`；比解析 stdout 更稳（打包 exe 的控制台管道不可靠）。

**连锁反应**：包 ~173MB（自包含 .NET 的代价）；`-FrameworkDependent` 选项可出 ~11MB 的包但需要 .NET 8 Desktop Runtime。CI（release.yml）在 tag 时自动构建出 zip。

## ADR-006 Agent 集成：MCP stdio 为主体，CLI 兜底

**决定**：自实现 MCP stdio（JSON-RPC），工具 `toolradar_search` /
`toolradar_download` / `toolradar_list`。不做各 agent 的 hook（版本差异大、
易被系统提示压掉）。

**为什么**：MCP 是跨客户端的事实标准（Claude Code / Codex / Cursor / Dsh 都
支持）；"任务中提醒"的触发权交给 agent 自己调工具，避免我们猜它的 API。
**风险**：agent 不主动调就无提醒——下一步可加 hook 配置生成（issue #7）。
