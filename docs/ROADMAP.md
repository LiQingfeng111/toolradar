# ToolRadar 待办与进度表

> 状态约定：`[x] 已完成并验证` / `[ ] 待办` / `[~] 部分完成`
> 最后更新：2026-12-26（第四轮：深色探索 feed、更新档+公告、检索/AI 说明）

## 一、已打通并验证（v0.1 基线）

> 2026-12-26 第三轮：完成 #4 无 Token 引导（状态栏 + 配额徽标）、打包发布
> （PyInstaller + 单文件壳，`build.ps1`，需要时可用自包含 .NET 发布）、
> GitHub Actions 发版工作流、文件握手。包在 `dist/ToolRadar/`（gitignored，
> 发版时由 CI 生成 zip）。
>
> 2026-12-26 第四轮：UI 重做（深色、探索 feed 无限滚动 + 刷一刷 + 三种排序口径、
> 更新档含版本对比与 release 公告）、`updates` 表与检查逻辑、`/api/feed`、
> `/api/updates*`、`docs/SEARCH_AND_AI.md`（检索与 AI 的诚实说明）。

| 能力 | 状态 | 验证方式 |
|---|---|---|
| GitHub 搜索抓取（多查询模板、去重、入库） | [x] | `cli discover` 真实数据 |
| 推荐评分 + 推荐理由（增速/活跃/偏好/反馈） | [x] | 列表输出含 `score_reason` |
| 项目详情（README + Release 懒加载缓存） | [x] | `cli detail` + 网页详情弹窗 |
| Release 资产匹配（平台/架构）+ 镜像回退 + SHA-256 | [x] | ripgrep / yt-dlp 实测下载 |
| 源码浅克隆 + 使用说明生成 + 下一步命令 | [x] | ripgrep 源码克隆 |
| 本地 HTTP API（127.0.0.1 + 每启动随机 token） | [x] | 401 守卫 + 各接口实测 |
| 网页 UI（列表/详情/下载/设置/搜索/筛选） | [x] | Playwright 截图 |
| **C# WinForms + WebView2 桌面壳** | [x] | 窗口显示真实今日推荐，截图 `output/csharp_shell_fifth.png` |
| **每日自动调度**（到点且当天未跑 → 触发抓取） | [x] | 调度触发真实跑通 30 个新项目；`last_discover_date` 防重复 |
| MCP stdio 服务（search/download/list） | [x] | JSON-RPC 三方法实测 |
| 单元测试（15 个） | [x] | `python -m unittest discover -s tests` |

## 二、待办（按优先级）

### P0 — 装上就能日常用
- [x] **打包发布**：`build.ps1` → PyInstaller 冻 `toolradar-core.exe` + `dotnet publish` 单文件壳 → `dist/ToolRadar/`；默认自包含 .NET 运行时（约 173MB），`-FrameworkDependent` 可产出 ~11MB 但需要 .NET 8 Desktop Runtime；`.github/workflows/release.yml` 在 tag 时自动构建并上传 zip。
- [ ] **下载完成后给"打开文件夹"**：现在只显示本地路径文本；在结果框里加一个按钮（走 WebView2 消息 `open-downloads` 已有；再传一个 `open-path` 参数/消息即可）。
- [x] **无 Token 引导**：顶部状态栏显示"Token：未配置 · 搜索限速 10 次/分钟 + 去设置 Token"；有 Token 时显示"GitHub 搜索剩余 N/30"徽标（`/api/quota` 走 `rate_limit` 缓存 120 秒）。已在打包版里验证。

### P1 — 体验与可信度
- [ ] **镜像与下载稳健性**：`downloads.py` 的镜像 URL 拼接是 `prefix + 原始 URL`；补一个"镜像返回 HTML 错误页"的明确识别提示（已有 512 字节启发式，需在 UI 里显示是哪条镜像失败）。
- [ ] **README 中文摘要**：接翻译 API（可选、默认关）或本地 LLM；摘要写入 `repos.summary`，匹配和列表都能用。
- [ ] **每周报告**：新增 `cli report --since 7d`，输出本周新入 + 增速 TOP + 你收藏的更新，可存 markdown。
- [ ] **测试补齐**：本地 HTTP 假服务测 `download_asset` 的镜像回退与校验失败；matcher 边界（纯中文短词/纯英文/混排）。

### P2 — 扩展到更多场景
- [ ] **第二个数据源**：Hacker News（Algolia API）或 HellogitHub，与 GitHub 结果合并去重。
- [ ] **Agent 主动提醒钩子**：现在只有"agent 调 MCP 才返回"。给 Claude Code / Codex CLI 生成 hook 配置（任务开始时调 `toolradar_search`），其他客户端走 MCP 或 AGENTS.md 说明；不能阻塞任务。
- [ ] **偏好画像升级**：gitvoyager 的 taste 模型（收藏 3x、下载 5x、浏览 1x、本地语言 5x）已部分实现；可加 star 增长曲线信号。

## 三、已知限制（诚实记录）

- 桌面壳首次构建需要 .NET 8 SDK（`dotnet build` 会还原 WebView2 包），运行需要 .NET 8 Desktop Runtime。
- 每日调度只在应用运行时生效（开着的 `serve` 或桌面壳）。应用没开的那天不补跑。
- 未做代码签名；Windows 可能提示未知发布者。
- 只写了 Windows 桌面壳；跨平台壳尚未实现。
