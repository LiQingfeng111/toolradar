# ToolRadar 待办与进度表

> 状态约定：`[x] 已完成并验证` / `[ ] 待办` / `[~] 部分完成`
> 最后更新：2026-12-26

## 一、已打通并验证（v0.1 基线）

| 能力 | 状态 | 验证方式 |
|---|---|---|
| GitHub 搜索抓取（多查询模板、去重、入库） | [x] | `python -m toolradar.cli discover`，真实数据入库 |
| 推荐评分 + 推荐理由（增速/活跃/偏好/反馈） | [x] | 列表输出含 `score_reason` |
| 项目详情（README + Release 懒加载缓存） | [x] | `cli detail` + 网页详情弹窗 |
| Release 资产匹配（平台/架构）+ 镜像回退 + SHA-256 | [x] | ripgrep / yt-dlp 实测下载成功 |
| 源码浅克隆 + 使用说明生成 + 下一步命令 | [x] | ripgrep 源码克隆 + 技术栈识别 |
| 本地 HTTP API（127.0.0.1 + 每启动随机 token） | [x] | 401 守卫 + 各接口实测 |
| 网页 UI（列表/详情/下载/设置） | [x] | Playwright 截图 |
| WinForms 桌面窗口（列表/详情/收藏/忽略/设置） | [x] | PrintWindow 截图 + 数据渲染 |
| MCP stdio 服务（search/download/list） | [x] | JSON-RPC 三方法实测 |
| 单元测试（12 个） | [x] | `python -m unittest discover -s tests` |

## 二、待办（按优先级）

### P0 — 装上就能日常用
- [ ] **每日自动调度**：`Config.daily_hour` 已存在；在 `server.py` 起后台线程，每分钟检查"到点且当天未跑"则触发 `collect.run_discovery`，并把上次运行时间写进 `meta`。注意事项：别用系统计划任务，避免权限和残留。
- [ ] **WinForms 补"下载安装包"按钮**：目前只有"下载源码"。`cli assets` 已能取推荐资产；加按钮 → 调 `assets` → 对 recommended 项执行 `download --release --asset NAME`，完成后弹结果（窗口里显示来源 URL 时必须先 schema 校验，只接受 https）。
- [ ] **WinForms 偏好设置**：语言 / 主题两个输入框 → `config-save`（已支持 TOOLRADAR_SET_DIR；加 languages/topics 环境变量即可）。保存后触发一次重打分。
- [ ] **无 Token 时的引导**：现在只打印 401/限速文字；在窗口顶部加一条状态栏（"Token：未配置 / 搜索剩余 N"），点它打开设置。

### P1 — 体验与可信度
- [ ] **镜像与下载稳健性**：`mirror_prefixes` 可配置已实现，但 `downloads.py` 的镜像 URL 拼接只做了 `prefix + 原始 URL`；补一个"镜像返回 HTML 错误页"的明确识别提示（已有 512 字节启发式，需在 UI 里显示是哪条镜像失败）。
- [ ] **README 中文摘要**：接翻译 API（可选、默认关）或本地 LLM；摘要写入 `repos.summary`，匹配和列表都能用。
- [ ] **每周报告**：新增 `cli report --since 7d`，输出本周新入 + 增速 TOP + 你收藏的更新，可存 markdown。
- [ ] **测试补齐**：本地 HTTP 假服务测 `download_asset` 的镜像回退与校验失败；matcher 边界（纯中文短词/纯英文/混排）。

### P2 — 扩展到更多场景
- [ ] **第二个数据源**：Hacker News（Algolia API）或 HellogitHub，与 GitHub 结果合并去重（starpick 的做法）。
- [ ] **Agent 提醒做成主动钩子**：现在只有"agent 调 MCP 才返回"。应给 Claude Code / Codex CLI 生成 hook 配置（任务开始时调 `toolradar_match`），其他客户端走 MCP 或 AGENTS.md 说明；注意不能阻塞任务。
- [ ] **网页壳与桌面壳的 UI 统一**：两套壳都在用；如果 WinForms 成为主入口，网页壳保留给调试即可。
- [ ] **偏好画像升级**：gitvoyager 的 taste 模型（收藏 3x、下载 5x、浏览 1x、本地语言 5x）已部分实现；可加 star 增长曲线信号。

## 三、已知限制（诚实记录）

- 桌面壳目前是"精简可用版"：列表 + 底部按钮 + 设置；没有搜索框、没有分页、没有筛选（网页壳有）。
- WebView2 桌面壳路线失败：本机 controller 创建报 `0x800700AA`（ERROR_BUSY），官方 issue #2446 说明是同 user-data 的浏览器进程占用；已放弃，改纯 WinForms。若以后要 WebView2，先排除占用或改用 Tauri。
- 每日调度目前只靠手动"立即抓取"。
- 未做代码签名；Windows SmartScreen 可能提示。
- 所有外部命令（git clone、装依赖）都只提示，不自动执行——这是有意的。
