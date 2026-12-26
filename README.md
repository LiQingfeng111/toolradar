# ToolRadar — GitHub 工具雷达

本地优先的 GitHub 工具发现 / 下载 / 使用说明 / Agent 推荐桌面应用（Windows 优先）。
**v0.1：技术栈已打通，核心链路可用；开发中，未到发布版。**

## 它解决什么

1. **探索**：卡片网格 + 封面图（语言色自动生成）+ 侧边条频道（推荐 / 本周新星 / 本月热门）+ 兴趣标签；四种排序口径（正在火 / 最新 / 高星 / 懂你）；「换一批」重排；无限滚动（`/api/feed` 分页 + `seen` 去重），本地库刷完时后台自动从 GitHub 再拉一批。推荐算法借鉴 Gitube：主题/语言画像（兴趣 5/3 分，行为 30 天半衰期：收藏 2.5 / 下载 3 / 查看 0.6 / 忽略 −3）→ 排序 `0.5·兴趣 + 0.25·热度 + 0.15·新鲜度` → 打散（同作者/同语言/同来源不扎堆）。
2. **更新**：跟踪你下载过的工具：已装版本 vs 最新版本、发布公告（release notes 清洗后展示）、一键下载新版本。
3. **下载**：一键下载 Release 安装包（自动匹配当前平台/架构，镜像回退、SHA-256 校验）或浅克隆源码，**全程显示下载到哪里**。
4. **看懂**：下载后自动生成 `使用说明.md`：识别技术栈与依赖、本机是否已安装对应运行时、从 README 摘录可用命令、列出压缩包内可执行文件。
5. **Agent 提醒**：通过本地 MCP 服务 / CLI 暴露 `toolradar_search`，agent 在任务中调用即可拿到相关工具与理由。

> 检索与 AI：主链路是确定性规则（GitHub Search API + 分字段加权 + 同义词表），**AI 仍是可选增强**（`embeddings` 配置后才启用，默认关）。
> 推荐算法参考 [Andy7016/Gitube](https://github.com/Andy7016/Gitube)（MIT）：画像 / 召回 / 排序 / 打散，细节与我们的改进见 [docs/SEARCH_AND_AI.md](docs/SEARCH_AND_AI.md) 和代码注释。

## 快速开始

**打包版（推荐，不需要装 Python/.NET）**：下载 `ToolRadar-win-x64.zip` 解压后双击 `ToolRadar.exe`。
需要 WebView2 运行时（Windows 10/11 自带）。

**源码运行**：Windows 10/11、Python 3.10+、Git（下载源码时需要）；构建桌面壳需要 .NET 8 SDK。无 pip 依赖。

```bat
build.ps1                 :: PyInstaller 打包 Python 核心 + dotnet publish 桌面壳 → dist/ToolRadar
ToolRadar.cmd             :: 启动
```

首次启动会创建数据目录 `%LOCALAPPDATA%\ToolRadar`（数据库、配置）与下载目录 `%USERPROFILE%\Documents\ToolRadar`。
在「设置」里填入 GitHub Personal Access Token（只需公开仓库读取权限）；没有 Token 也能用，但搜索配额只有 10 次/分钟，推荐先配。

桌面壳是 C# WinForms + WebView2 窗口，加载的就是 `ui/` 那份网页界面（同一套 UI、同一套 API、同一个数据库）。
另有一份纯网页界面：`python -m toolradar.cli serve` 会打印带 token 的地址，浏览器打开即可。

### 命令行入口

```bat
python -m toolradar.cli discover                    :: 立即抓取一轮
python -m toolradar.cli list --limit 20             :: 看当前推荐
python -m toolradar.cli match "把网页转成 PDF"       :: 看 Agent 会拿到什么
python -m toolradar.cli download BurntSushi/ripgrep :: 自动选择 Release 或源码
python -m toolradar.cli serve --port 8765           :: 只起本地 API，打印带 token 的 UI 地址
python -m toolradar.cli desktop                     :: 桌面窗口
python -m toolradar.cli mcp                         :: MCP stdio 服务
```

## Agent 接入（MCP）

把 ToolRadar 加进任意支持 MCP 的客户端（Claude Code、Codex CLI、Cursor、Dsh 等），把 `cwd` 换成你的仓库路径：

```json
{
  "mcpServers": {
    "toolradar": {
      "command": "python",
      "args": ["-m", "toolradar.mcp"],
      "cwd": "C:\\path\\to\\ToolRadar"
    }
  }
}
```

MCP 工具：`toolradar_search(text, limit)`、`toolradar_download(full_name, kind)`、`toolradar_list(limit)`。
Claude Code / Codex CLI 也可用 CLI 直连：`python -m toolradar.cli match "<任务>" --limit 3`。

## 目录结构

```
toolradar/            核心（纯标准库，无 pip 依赖）
  config.py           配置 + DPAPI 加密 Token
  db.py               SQLite（WAL）
  github.py           GitHub REST 客户端（限速重试）
  collect.py          发现：查询模板 → 去重 → 打分 → 入库
  recommend.py        偏好模型与评分（含推荐理由）
  downloads.py        资产匹配 / 镜像下载 / 校验 / 源码克隆 / 使用说明生成
  playbook.py         下载后的下一步命令（直接运行 / 安装 / 运行）
  matcher.py          Agent 任务 → 本地工具匹配
  detail.py           README 与 Release 懒加载缓存
  server.py           本地 HTTP API（127.0.0.1 + 每启动随机 token）
  scheduler.py        每日定时抓取（到点且当天未跑则触发）
  desktop.py          桌面壳启动器（调用 apps/shell 的 C# 壳）
  mcp.py              MCP stdio 服务端（自实现 JSON-RPC）
  cli.py              命令行
apps/shell/           C# WinForms + WebView2 桌面壳（dotnet build）
ui/                   网页界面（原生 HTML/JS/CSS，无构建）
tests/                单元测试（python -m unittest discover -s tests）
docs/ROADMAP.md       待办与进度（含已知限制）
AGENT_NOTES.md        开发笔记（踩坑记录，给下一个接手的 agent）
```

## 为什么这么选

- **桌面壳 = C# WinForms + WebView2**：一份 UI 只维护网页版（`ui/`），桌面只多一个窗口壳。首次构建需要 .NET 8 SDK，`dotnet build` 会自动还原 `Microsoft.Web.WebView2`。打包版（`build.ps1`）用 PyInstaller 把 Python 核心冻成 `toolradar-core.exe`、用 `dotnet publish` 把壳打成单文件 exe。之前 PowerShell 版失败的原因与修复见 [docs/DECISIONS.md](docs/DECISIONS.md)。
- **调度在 Python 侧**：`scheduler.py` 随 `serve` 启动，桌面壳/网页壳/MCP 都能用；每天到点且当天未跑会触发一次抓取，用 `last_discover_date` 防重复。
- **不用 React/构建工具**：当前阶段原生 HTML/JS 已能完成全部交互，省掉 Node 运行时与打包环节。
- **纯标准库 Python**：不需要 pip 安装，Windows 上装好 Python 就能跑；MCP 用自实现的 stdio JSON-RPC，不引入 SDK 依赖链。
- **SQLite WAL**：收集器后台写、界面并发读，不互相阻塞。

## 当前状态与已知限制

- 每日自动抓取调度器**尚未接入**（目前是手动「立即抓取」+ 设置里的时间字段）。
- 桌面壳是精简版：有列表、详情、下载源码、收藏/忽略、设置；**没有**搜索框/筛选/分页（网页壳有）。
- 未做代码签名；Windows 可能提示未知发布者。
- 只写了 Windows 桌面壳；跨平台壳尚未实现。

待办清单见 [docs/ROADMAP.md](docs/ROADMAP.md)。
