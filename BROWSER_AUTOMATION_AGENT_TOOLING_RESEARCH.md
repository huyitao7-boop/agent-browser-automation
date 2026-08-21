# 面向 Agent 的开源网页自动化工具调研


## 1. 结论

```text
MCP                         Agent 发现和调用工具的协议
Playwright / CDP / WebDriver  实际控制浏览器的技术底座
Browser Use / Stagehand       在底座上加入 LLM 规划、自然语言动作和恢复能力
```

## 2. 项目对比

| 项目 | GitHub Star | 许可证 | 主要维护组织 | MCP 状态 | 最适合的场景 |
| --- | ---: | --- | --- | --- | --- |
| [Chrome DevTools MCP](https://github.com/ChromeDevTools/chrome-devtools-mcp) |  48.3k | Apache-2.0 | Google Chrome DevTools 团队 | 原生 MCP Server | 本地 Web 调试、网络/性能/内存诊断 |
| [Playwright MCP](https://github.com/microsoft/playwright-mcp) |  35.6k | Apache-2.0 | Microsoft Playwright 团队 | 原生 MCP Server | 通用网页自动化、E2E、跨浏览器验证 |
| [agent-browser](https://github.com/vercel-labs/agent-browser) | 40,733 | Apache-2.0 | Vercel Labs（Vercel） | CLI 为主，也提供 MCP Server | Coding Agent 高吞吐执行、受控浏览器操作 |
| [Browser Use](https://github.com/browser-use/browser-use) |  107.5k | MIT | Browser Use, Inc. | SDK/CLI 为主，也提供 MCP Server | 开放式网页任务、确定性流程失败后的 Agent fallback |
| [WebdriverIO MCP](https://github.com/webdriverio/mcp) |  200 | MIT | WebdriverIO 社区 / OpenJS Foundation | 原生 MCP Server | 同时覆盖 Web、iOS、Android 的自动化 |
| [Browserbase MCP Server](https://github.com/browserbase/mcp-server-browserbase) | 约 3.4k | Apache-2.0 | Browserbase | 已归档，不再维护 | 不建议作为新项目依赖 |

### 2.1 开源主体与商业服务边界

- **Browser Use**：核心库由 Browser Use, Inc. 维护；Browser Use Cloud、Stealth Browser、专用模型等为托管商业能力。
- **agent-browser**：由 Vercel Labs 开发，开源 CLI/MCP 可本地运行；也可以选择接入 Browserbase、Browser Use 等外部云浏览器 Provider。
- **Browserbase / Stagehand**：Stagehand SDK 由 Browserbase 维护；Browserbase 是云浏览器基础设施服务。旧的 `mcp-server-browserbase` 已在 2026-07-20 被归档，官方说明其仅保留作历史参考。
- **WebdriverIO MCP**：不是单一商业公司的产品。WebdriverIO 由 OpenJS Foundation 持有并实行社区治理，维护者来自多个组织。

## 3. 使用方式和能力差异

| 工具 | 浏览器范围 | 控制页面的方式 | 特色能力 |
| --- | --- | --- | --- | --- |
| Chrome DevTools MCP | Chrome/Chromium | 页面快照、截图、DevTools 数据 | Console、Network、Performance Trace、Lighthouse、Heap、PWA、扩展 |
| Playwright MCP | Chromium、Firefox、WebKit | 结构化 accessibility snapshot | 隔离 Context、跨浏览器、存储状态、确定性交互 |
| agent-browser | 默认 Chrome/Chromium；另有 iOS Safari WebDriver 路径 | 语义 ref / snapshot | 原生 Rust CLI、工具 profile、session、域名限制、CLI+Skill+MCP |
| Browser Use | 以真实浏览器会话为基础 | 交互元素状态、截图和 Agent 推理 | 可由 Agent 自主规划、重试、恢复任务 |
| WebdriverIO MCP | Chrome、Firefox、Edge、Safari、iOS、Android | WebDriver/Appium 元素与会话 | 连接 Selenium Grid、Appium、已有 WebDriver 或 WebView |

### 3.1 Chrome DevTools MCP 与 Playwright MCP


- **Chrome DevTools MCP** 的目的是让code agent使用网页控制工具。它除了点击、输入和导航，还暴露网络请求、控制台、性能追踪、Lighthouse、内存、PWA 与扩展相关工具。适合 Agent 一边调试页面一边修改代码。
- **Playwright MCP** 的目的是让 LLM 用 Playwright 控制网页。它通过结构化 accessibility snapshot 操作页面，重点是稳定、可重复的网页自动化与多浏览器覆盖。

示例任务路由：

```text
“页面登录失败，分析是前端、接口还是 Cookie 问题”
  -> Chrome DevTools MCP

“以测试账号走完创建实体、编辑、删除并验证结果”
  -> Playwright MCP
```

### 3.2 agent-browser 与 MCP-first 工具

`agent-browser` 可作为 MCP Server 使用，但其核心设计是 Agent 可调用的 CLI。它提供 `core`、`network`、`debug`、`react`、`mobile` 等工具 profile，可避免将所有浏览器工具一次性暴露给模型。

适合的使用方式：

```text
Coding Agent -> agent-browser CLI / Skill
通用 Agent  -> agent-browser MCP（按任务加载 core、network 等 profile）
```

当宿主 Agent 对 CLI 的调用、输出截断和文件结果处理较好时，CLI 往往比完整 MCP 工具 schema 更省上下文；但若宿主只支持 MCP，则直接启用其 MCP 模式即可。

### 3.3 Browser Use

Browser Use 既能提供低层浏览器控制，也能通过 `retry_with_browser_use_agent` 让一个自主 Agent 重新尝试完整任务。它更像 Agent 框架，而非单纯的浏览器驱动。

推荐的生产模式是：

```text
Playwright / Chrome DevTools 的确定性步骤
              ↓ 失败
受域名、步骤数、预算和权限限制的 Browser Use fallback
              ↓ 仍失败
人工确认或人工处理
```
