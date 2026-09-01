# Agent Browser Automation

**状态核对日期：** 2026-08-25

面向 AI Agent 的通用 Web 浏览器自动化服务。用户用自然语言描述目标，Agent 通过 MCP 调用稳定 Tool；Workflow Engine 匹配并执行已发布流程；Browser Runtime 解析网页目标、识别控件并通过 Playwright Python async API 操作 Chromium。

核心系统不绑定任何具体平台。除 Docker/进程生命周期、健康检查和日志读取等 Environment 能力外，用户业务任务以真实网页为唯一操作面：Agent 探索页面或回放固定 Workflow，Browser Runtime 通过 Playwright 操作 Chromium。

> 本文同时描述目标架构和当前实现。P0-P4 已完成。P5 已完成受控 test-write、ResourceLedger、CleanupPlan 学习发布，以及首个业务级 `metadata_table_create` Tool。该 Tool 创建 OpenMetadata Table 元数据，不执行数据库 SQL；真实 OpenMetadata smoke test 尚未执行。

> 方向修正（2026-08-25）：`metadata_table_create` 的直接 API 路径保留为阶段性原型，但不作为后续能力扩展方式。下一阶段优先实现通用 Click/Fill/Select/Submit 网页操控和统一任务路由；除 Environment Tool 外，不再为新的用户业务任务增加绕过页面的平台专用 HTTP/API Tool。固定脚本统一使用 published Workflow 表达。

### 0.0 下一阶段目标：给定任务，固定回放或自动探索

目标用户体验是只输入自然语言任务，例如“帮我在数据平台创建一个表，表名为 XXX”，不需要提供 Tool 名、Workflow ID、selector 或详细执行步骤：

```text
用户任务
→ Agent Skill 提取 capability / inputs
→ 搜索 published Workflow
  ├─ 唯一匹配：workflow_run 确定性回放固定脚本
  └─ 未匹配：Browser Session 受控探索
       → observe
       → click / fill / select / submit / navigate
       → observe / assert 验证任务结果
       → trajectory 生成 Workflow draft
       → validate / verify / review / publish
→ 下次相同任务直接匹配 Workflow
```

职责边界：

- OpenCode Agent + Skill 理解自然语言、选择 capability、补齐业务参数，并在探索时依据页面事实决定下一动作；
- WorkflowMatcher 只负责匹配 published Workflow；匹配失败返回 `WORKFLOW_NOT_FOUND`，由 Agent Skill 切换到探索；
- Workflow + Runner 是“固定脚本”的正式形态，回放时 Agent 不逐步决定动作；
- Browser Runtime 负责目标解析、Control Handler 和实际 Playwright 操作，不理解整个用户任务；
- 除 Environment 生命周期能力外，新增业务任务必须通过浏览器页面完成。页面自身因 Click/Submit 发起的网络请求属于浏览器执行结果，不等同于插件直接调用平台 API。

下一阶段验收标准：

1. 对外提供分动作的 `click`、普通文本 `fill`、`select`、`submit` 浏览器 Tool，并继续支持 navigate/observe/固定步长 scroll/assert；
2. 支持链接、按钮、标签页、菜单、弹窗、普通输入框、原生 select 和常见 ARIA combobox 的至少一条真实 Playwright 回归；
3. Skill 固定执行“Workflow 优先，未匹配则探索”，且用户只提供自然语言任务；
4. 探索每一步使用最新 observation/revision，动作后重新观察，最终用页面后置条件判断任务成功；
5. 首次执行一个没有 Workflow 的 OpenMetadata 任务时能够探索完成并记录 trajectory；
6. 将该轨迹生成并发布为可回放 Workflow；第二次同类任务不再逐步探索，而由 Matcher + Runner 固定执行；
7. 新增业务能力不得以 OpenMetadata 专用 API Tool 代替网页操作。

## 0. 当前状态与快速验证

### 0.1 已实现的最小闭环

```text
workflow_run
→ WorkflowStore 加载 published Workflow
→ WorkflowMatcher 按 workflow_id/capability 和输入 Schema 唯一匹配
→ WorkflowRunner 解析 ${input.*}、步骤和 revision
→ PlaywrightBrowser.execute(WebAction)
→ Chromium 导航、观察和断言
→ artifacts/<run_id>/ 写入结果、步骤、结构化日志、Manifest 和浏览器事件证据
→ ToolResult
```

当前已经实现：

- `WorkflowRunRequest`、`ToolResult`、`WorkflowDefinition`、`WebAction`、`ActionResult`、`WorkflowResult` 等 Pydantic 模型；
- published Workflow 的加载、结构校验、输入校验和唯一匹配；
- Runner 的顺序执行、输入占位符解析、revision 传递、前后置断言和失败停止；
- precondition、action、postcondition 的独立 StepResult；
- Browser Session、动作锁、私有 Chromium 启动、allowed origin、revision、导航、观察和只读断言；
- role、label、placeholder、testid、text 和受限 CSS 的 Target Resolver 基础实现；
- `trace_id`、`request_id`、`run_id` 的分层关联与结构化 Tool 返回；
- 统一 Redactor，以及对 ToolResult、JSON artifacts、URL、异常和 Observer 事件的脱敏；
- `result.json`、`steps.json`、`browser-events.json`、`run.log.jsonl`、`manifest.json`、`failure.json` 和失败截图；
- Console、requestfailed、HTTP 4xx/5xx、pageerror、导航和脱敏 HTTP 时间线的限量证据，以及 DOM 摘要、敏感控件遮罩截图和 Evidence Manifest；
- OpenMetadata 页面可达与 session 状态两个 published readonly Workflow；
- OpenMetadata `/signin` 拒绝、已登录壳层验证或明确 skip 的 E2E；
- 声明式 Environment Store、HTTP/TCP 健康检查、安全子进程启动、限量脱敏日志、环境级锁和有次数上限的恢复；
- 环境与 Workflow 发现、低层只读 Browser Session、TestCase、Evidence、Diagnosis 和安全 Publishing MCP Tools；
- Explorer、Trajectory Recorder、Generator、内容哈希、双回放、独立审核、Policy Gate、原子发布、smoke test 和失败隔离/回滚；
- Environment 操作也会生成 `run_id`、artifact directory 和 Evidence Manifest；
- Workflow 并发配额和低层 Browser Session 配额；
- `demo-readonly` 受管进程环境、`openmetadata-local` 受控 Docker Compose 环境和正式 Agent Skill；
- `openmetadata-local` 的 `/signin`、LocalSSO Origin、登录控件和已登录标志配置，以及专用 `browser_auth_recover` 恢复流程；
- `browser_auth_prepare` 接收用户已在 Prompt 中提供的 identifier/password，并将其作为单次恢复可用的 Session 内存凭据；
- 只读 `browser_click` 仅允许当前页面观察到的同源语义链接导航；它不需要 test-write grant。普通文本填写、选择与提交仍必须经过受控 test-write 路径；
- 探索中连续三次 `BROWSER_ERROR` 或 `TARGET_NOT_FOUND` 会返回 `EXPLORATION_RETRY_EXHAUSTED`。该结果是浏览器路径的终点，不得降级到 Docker、数据库或平台 API；
- 只在认证恢复内部执行的 `secret_ref` 凭据填写；成功必须由 Auth Observer 验证，失败保持冻结；
- 受控 `test-write` 探索 Tool：把一个已认证 Session 绑定到一个测试资源，只允许声明为 browser-supported 的 capability 使用语义目标执行低风险点击、普通文本填写和一次 Create 提交；要求测试命名规则、幂等键、精确资源名写后断言并记录 ResourceLedger。测试资源可保留供人工检查，或通过重置本地测试环境清理；CleanupPlan 只用于可选的精确删除能力；
- CleanupPlan 自动学习与发布：从实时 Session 轨迹和观察事实泛化资源名，校验语义目标与 Origin，使用两个不同 Ledger 测试资源执行真实清理回放，经过内容哈希绑定的独立审核后原子写入 Environment；
- `metadata_table_create`：在已认证的 OpenMetadata Session 中一次创建 Table 元数据，校验测试前缀和列模型，通过精确 FQN GET 验证，写入 ResourceLedger，并可由 `resource_cleanup_run` 按 API 计划清理；
- 单元测试和真实 Playwright 集成测试。

当前明确未实现且不属于只读闭环：

- 通用 `browser_act`、任意 fill/select/submit，以及复杂 Control Handler；
- published Create/Save/Delete Workflow、自动清理和生产写入；
- Vault、OS Keyring 等外部 Secret 后端，以及真实 OpenMetadata 凭据登录 smoke test；
- Repair Supervisor 和自动代码修改闭环；
- 多页签、弹窗、iframe、下载、视频和包含敏感页面快照的 Playwright trace；
- 跨进程浏览器会话恢复和持久化任务队列。

其中通用 `click`、普通文本 `fill`、`select`、`submit`、交互 Workflow 和统一任务路由是下一阶段主线，不再归入不确定的远期规划。

因此 published Workflow 和普通 Browser Tool 仍只允许 `navigate`、`observe`、固定步长 `scroll` 和 `assert`。`scroll` 不接受坐标或目标，并且每次滚动都要消费一个最新页面观察。交互例外只有认证恢复，以及独立的 `browser_test_write_*` 受控探索链路；后者不是通用动作接口，不能替换绑定资源名、selector、操作类型或清理计划，也不能由 published Workflow 调用。

### 0.2 环境准备

#### 最小浏览器控制 profile

若只想验证 Agent → MCP Tool → Workflow 匹配/回放 → Playwright 的最小链路，使用：

```powershell
.venv\Scripts\python.exe -m agent_browser_automation --profile minimal
```

它只暴露 `environment_status`、`environment_ensure`、`workflow_run`、
`workflow_continue`、会话/认证/导航/观察/链接点击/断言/关闭，以及已声明的受控测试写入 Tool。
它不暴露 Ledger、Cleanup、发布、诊断或平台 API Tool。运行该 profile 的上层 Agent 也应移除 Shell、
文件读取、Docker、数据库客户端和通用 HTTP 工具，才能形成真正的纯浏览器链路。

#### OpenMetadata 向导演示 profile

本地演示 OpenMetadata 的多步创建向导时，使用：

```powershell
.venv\Scripts\python.exe -m agent_browser_automation --profile demo
```

`demo` 包含 `minimal` 的全部 Tool，并额外提供 `browser_demo_advance` 与
`browser_demo_submit`。在 Environment 显式声明 `demo_allow_observed_controls=true` 后，
它们可操作当前 observation 中唯一可见的向导控件（包括非语义可点击卡片和中间
`type=submit` 的“下一步”），不再要求为每个按钮维护名称白名单。它不会跳过认证、放宽
同源/版本校验，或绕过 ResourceLedger；最终“保存/创建/删除”仍必须绑定一个资源写入授权，
并以精确页面后置条件验证。

#### 极简本地表单 profile

不需要 Environment、认证、Ledger 或清理时，先在项目根目录运行：

```powershell
python -m http.server 8765 --bind 127.0.0.1 --directory demo/site
```

然后启动：

```powershell
.venv\Scripts\python.exe -m agent_browser_automation --profile simple
```

该 profile 只允许访问 `localhost` / `127.0.0.1`，并暴露 `browser_start`、观察、链接点击、
普通文本填写、原生下拉选择、提交、断言和关闭。演示页面为
`http://127.0.0.1:8765/`，提交表单后会在当前页面添加一条记录，用于最小写入自动化验证。

要求：

```text
Python                 >=3.11,<3.15
OpenMetadata           http://localhost:8585
项目私有 Chromium      browsers/chromium-1234/chrome-win64/chrome.exe
```

在 PowerShell 中执行：

```powershell
cd D:\HYT\metadata-browser-agent\agent-browser-automation

python -m venv .venv
.venv\Scripts\python.exe -m pip install -e ".[dev]"

$env:BROWSER_EXECUTABLE_PATH = "D:\HYT\metadata-browser-agent\agent-browser-automation\browsers\chromium-1234\chrome-win64\chrome.exe"
$env:BROWSER_HEADLESS = "true"
```

`pip install -e ".[dev]"` 从当前目录读取 `pyproject.toml`，以 editable 模式安装本项目，并安装正式依赖和开发依赖。第三方包默认来自 pip 配置的索引；未配置镜像时使用 PyPI。

先检查目标站点和浏览器：

```powershell
(Invoke-WebRequest -Uri "http://localhost:8585" -TimeoutSec 10 -UseBasicParsing).StatusCode
Test-Path $env:BROWSER_EXECUTABLE_PATH
```

预期分别返回 `200` 和 `True`。

### 0.3 手动执行真实 OpenMetadata Workflow

当前 published 示例为：

```text
workflow_id:      web.page.inspect.openmetadata.v1
capability:       web.page.inspect
allowed origin:   http://localhost:8585
steps:            navigate → assert-title → observe
```

在 PowerShell 中执行：

```powershell
$pythonCode = @'
import asyncio
import json

from agent_browser_automation.mcp.server import create_server


async def main():
    server = create_server()
    tools = await server.list_tools()
    print("Registered tools:", [tool.name for tool in tools])

    arguments = {
        "request": {
            "capability": "web.page.inspect",
            "request_id": "manual-openmetadata-test",
            "inputs": {
                "url": "http://localhost:8585",
                "expected_title": "OpenMetadata",
            },
        }
    }

    _, result = await server.call_tool("workflow_run", arguments)
    print(json.dumps(result, ensure_ascii=False, indent=2))


asyncio.run(main())
'@

$pythonCode | & .\.venv\Scripts\python.exe -
```

必须使用管道把代码交给 Python。Windows PowerShell 下使用 `python -c $pythonCode` 可能重新处理双引号并产生 `SyntaxError`。

成功结果应包含：

```json
{
  "status": "passed",
  "phase": "verification",
  "data": {
    "completed_steps": ["navigate", "assert-title", "observe"]
  },
  "error": null
}
```

运行证据位于返回值中的 `artifact_directory`。其中 `result.json` 保存最终结果，`steps.json` 保存每一步动作和结果。

### 0.4 开发验证

```powershell
.venv\Scripts\ruff.exe check src tests
.venv\Scripts\pyright.exe
.venv\Scripts\pytest.exe -q -W error
```

当前基线为：

```text
Ruff       passed
Pyright    0 errors, 0 warnings
Pytest     all tests passed with warnings treated as errors
```

其中 integration test 使用临时本地 HTTP 页面，保证测试可重复，并覆盖导航重定向越界、断言失败和唯一可见目标约束；0.3 的手动调用才会直接访问 OpenMetadata `localhost:8585`。

## 1. 目标架构：三层执行核心与外围能力

项目对外表现为一个 MCP 插件，但内部不把所有能力硬拆成新的“层”。稳定的浏览器执行主链仍然只有三层：MCP 接入、Workflow Engine、Browser Runtime。外部 Agent/Skills 负责“自然语言任务 → Workflow 匹配 → 未命中探索”的跨 Tool 决策；环境、测试、证据、诊断、修复和 Workflow 学习是围绕主链工作的能力模块。

```mermaid
flowchart TB
  U["用户自然语言目标"] --> A["外部 Agent + Skills<br/>理解、选择 Tool、跨调用编排、语义审核"]

  subgraph P["MCP 插件"]
    subgraph L1["核心第 1 层：MCP 接入"]
      MCP["FastMCP Tools + Schema"]
      APP["Tool Service<br/>仅编排一次 Tool 内的确定性步骤"]
      MCP --> APP
    end

    subgraph CAP["外围能力模块（按需进入，不是额外执行层）"]
      ENV["Environment Orchestrator"]
      TC["TestCase / Validator / Compiler"]
      EV["Evidence Domain"]
      DG["Diagnosis Engine"]
      RS["Repair Supervisor"]
      WL["Explorer / Recorder / Generator<br/>Review / Policy Gate / Publisher"]
    end

    subgraph L2["核心第 2 层：Workflow Engine"]
      M["WorkflowMatcher<br/>唯一选择 published Workflow"]
      R["WorkflowRunner<br/>按定义执行、断言、停止"]
      M --> R
    end

    subgraph L3["核心第 3 层：Browser Runtime"]
      BR["BrowserAPI / PlaywrightBrowser<br/>revision、origin、目标、安全策略"]
    end

    APP --> ENV
    APP --> TC
    APP --> M
    APP --> WL
    R --> BR
    BR --> EV
    R --> EV
    EV --> DG
    DG --> RS
    WL --> M
  end

  INF["基础设施适配器<br/>Playwright / Chromium / Process / Docker / Git / Filesystem"]
  BR --> INF
  ENV --> INF
  RS --> INF
  A <-->|"结构化 Tool 调用与结果"| MCP
```

### 1.1 核心名词

| 名称 | 类型 | 一句话职责 |
| --- | --- | --- |
| Agent + Skills | 插件外部调用方 | 理解目标、选择 Tool、跨 Tool 编排、生成测试语义草稿和审核 draft |
| MCP 接入 | 核心第 1 层 | 注册 Tool、校验请求、调用单次 Tool Service、封装结果 |
| Tool Service | 第 1 层内部应用服务 | 在一次 Tool 调用内协调确定性组件，不代替 Agent 做开放式决策 |
| Workflow Engine | 核心第 2 层 | 唯一匹配 published Workflow、调度步骤、验证业务结果 |
| Browser Runtime | 第 3 层 | 解析目标、识别控件、管理 revision、执行和观察网页 |
| 外围能力模块 | 三层核心周围 | 环境、测试、证据、诊断、修复监督和 Workflow 学习 |
| Playwright Python | Browser 内部依赖 | 实际驱动 Chromium |
| Workflow | 可持久化流程定义 | 保存完成某项能力所需的步骤和断言 |
| WebAction | Runner 发给 Browser 的单步动作 | 表达导航、观察、点击、填写、选择、提交或断言 |
| ActionResult | Browser 对单步动作的结果 | 返回状态、revision、URL、观察和错误 |
| WorkflowResult | 整个 Workflow 的结果 | 汇总步骤、业务数据、资源、错误和证据路径 |
| ToolResult | 一次 MCP Tool 调用的结果 | 包含匹配、执行或补充输入等阶段结果 |
| Artifacts | 运行证据 | 保存结果、截图、Network 和 Console 事实 |

`Python async` 是异步执行方式，不是单独的一层。

### 1.2 分层边界

| 层 | Agent 是否参与 | 输入 | 输出 | 明确边界 |
| --- | --- | --- | --- | --- |
| Agent | 是 | 用户自然语言 | Tool 名称和业务参数 | 不选择 DOM、CSS、坐标和控件策略 |
| MCP 接入 | Agent 调用 | Tool 调用 | 结构化请求、`ToolResult` | 不做跨 Tool 开放式规划，不直接调用 Playwright |
| Workflow Engine | 回放时 Agent 不参与 | capability/Workflow ID、参数、Workflow、RunContext | `WebAction`、`WorkflowResult` | Matcher 才能选择 Workflow；不保存 Playwright 对象，不直接定位 DOM |
| Browser Runtime | 回放时不参与；探索时只能经低层 Tool 间接调用 | `WebAction`、当前 revision、RunContext | `ActionResult`、`PageObservation` | 不选择 Workflow，不判定整个业务流程是否成功 |
| 外围能力模块 | Agent 通过 Tool 使用 | 环境定义、测试模型、证据、diff、draft | 状态、计划、报告或发布结果 | 必须复用三层核心和统一安全策略，不能成为绕过通道 |
| Playwright / Chromium | 不参与 | Browser 底层调用 | 页面操作结果和浏览器事件 | 不参与 Tool、Workflow 或业务决策 |

### 1.3 通用模块与网页平台专用模块

平台核心保持通用，网页差异通过 Workflow 和 E2E 表达：

| 类型 | 目录/文件 | 当前职责 |
| --- | --- | --- |
| 通用核心 | `src/agent_browser_automation/` | MCP、Workflow Engine、Browser Runtime、通用断言和 artifacts |
| 通用测试 | `tests/unit/`、`tests/integration/` | FakeBrowser 或测试自建临时 HTTP 页面，不依赖 OpenMetadata |
| OpenMetadata Workflow | `workflows/published/web-page-inspect-v1.json` | OpenMetadata 页面可达与标题检查 |
| OpenMetadata Workflow | `workflows/published/openmetadata-session-inspect-v1.json` | `/signin` 稳定窗口和已登录侧栏目标检查 |
| OpenMetadata E2E | `tests/e2e/test_openmetadata_session.py` | 真实 localhost 环境中的 signin/authenticated 分支验证与明确 skip |
| 平台演示 | `demo/` | OpenMetadata/LocalSSO 环境材料，不得被核心包依赖 |

`url_not_matches`、`stability_ms` 和 `target_visible` 是通用执行原语；`*/signin*`、`a[href="/my-data"]` 与 `localhost:8585` 是 OpenMetadata 专用规则，只能出现在 Workflow 或 E2E 中。父目录历史页面快照仅用于选择稳定语义，不是构建或运行依赖。

业务交互也遵守同一边界：OpenMetadata 的按钮文案、表单字段、菜单和详情页规则进入 Workflow、探索轨迹或 E2E；通用 Python 核心只实现 Click/Fill/Select/Submit、目标解析和控件适配。除 Environment 生命周期管理外，不新增直接调用平台业务 API 的能力。当前 `metadata_table_create` 是需要在后续迁移为浏览器 Workflow 的阶段性例外。

## 2. 第 1 层：MCP 通用接入层

这一层回答：

> Agent 可以调用哪些能力，请求是否合法，本次 Tool 调用应该返回什么结构？

### 2.1 Agent 是否参与

Agent 参与意图理解、Tool 选择和参数提取。Agent 不直接选择内部 Workflow 版本，也不参与 published Workflow 的逐步执行。

### 2.2 通用 Tool

当前已经注册：

```text
environment_list
environment_status
environment_ensure
environment_logs
environment_restart

workflow_search
workflow_run
workflow_continue

testcase_validate
testcase_compile
test_run

evidence_get_manifest
evidence_failure_summary
diagnosis_analyze
resource_ledger_get
resource_ledger_list_pending
resource_cleanup_run

browser_session_start
browser_auth_prepare
browser_auth_recover
browser_test_write_begin
browser_test_write_click
browser_test_write_fill_text
browser_test_write_submit
browser_navigate
browser_observe
browser_assert
browser_trajectory
browser_suggest
browser_session_close

metadata_table_create

workflow_draft_generate
workflow_draft_create
workflow_validate
workflow_verify
workflow_review_submit
workflow_publish

cleanup_draft_generate
cleanup_draft_create
cleanup_validate
cleanup_verify
cleanup_review_submit
cleanup_publish
```

尚未注册、属于后续交互/修复阶段的 Tool：

```text
browser_act
repair_begin
repair_check
repair_evaluate
repair_finish
```

- `workflow_*`：正常确定性回放；
- `environment_*`：启动服务、检查端口与健康状态、读取日志和执行受限恢复；
- `testcase_*` / `test_run`：校验测试模型、编译成 capability/inputs 并执行；
- `evidence_*` / `diagnosis_*`：读取标准证据清单并输出基于事实的诊断；
- `resource_ledger_get`：按 `run_id` 读取脱敏的 `resource-ledger.json`；
- `resource_ledger_list_pending`：限量列出状态为 `needs-cleanup` 的测试资源，只读不清理；
- `resource_cleanup_run`：使用原始 Ledger、已认证 Session 和 Environment 固定计划执行一次显式补偿清理；
- `repair_*`：维护迭代上限、Git diff、重启与回归状态，不直接修改代码；
- `browser_auth_prepare`：把 Prompt 中已有的 identifier/password 注入已冻结可信 Session 的单次内存 Provider；
- `browser_auth_recover`：只对已冻结且绑定受信任 Environment Auth 配置的 Session 执行显式认证恢复；
- `browser_test_write_begin/click/fill_text/submit`：在已认证的非生产 Session 上绑定一个测试 Create 意图；验证 Environment 声明的 browser capability、命名规则、认证状态和精确写后断言，并记录 ResourceLedger；只接受语义目标并且最多提交一次。无网页路径时返回 `TASK_NOT_SUPPORTED_BY_BROWSER`，不得回退到 API。CleanupPlan 是可选的精确删除能力，不再是首次测试写入的前置条件；
- `metadata_table_create`：业务级单次调用；输入已有 Database Schema FQN、`codex-test-` 表名、列定义和幂等键，使用 Environment 白名单中的 API Token 调用固定的 `/api/v1/tables`，写后按 FQN 查询验证并登记 Ledger；Token 只在 Browser Runtime 动作执行时解析并进入动态脱敏规则；
- `browser_*`：首次探索和排障，不能绕过 Browser 安全检查；
- `workflow_draft_*` / `workflow_validate` / `workflow_verify` / `workflow_review_submit` / `workflow_publish`：受控学习与自动发布；
- `cleanup_draft_generate/create/validate/verify/review_submit/publish`：把实时探索事实泛化为 CleanupPlan draft；只有实时轨迹生成、两个不同 Ledger 资源均清理成功且独立审核通过后，才能原子写入 Environment；手工 create 的 draft 只能检查；
- 尚未实现的 Tool 不能出现在 MCP `list_tools` 中。

Environment Tool 不绑定 Browser Workflow，而绑定 `environments/*.json` 中的声明式环境定义。Tool 请求不能提交命令；只有定义中预先登记的 argv 才能以 `shell=False` 执行。服务分为只观察的 `external`、长期前台进程 `process` 和人工审核的一次性生命周期 `command`。`openmetadata-local` 固定控制已识别的 `docker-compose-quickstart` project，只使用 `up -d`、`stop` 和限量 `logs`，不执行 `down`、volume 删除或 prune。

OpenMetadata 认证恢复使用 Environment 中固定的 `secret_ref → 环境变量名` 白名单。启动 MCP Server 前由操作者设置测试凭据：

```powershell
$env:OPENMETADATA_LOCAL_USERNAME = "<test-user>"
$env:OPENMETADATA_LOCAL_PASSWORD = "<test-password>"
$env:OPENMETADATA_LOCAL_API_TOKEN = "<test-api-token>"
```

调用 `browser_session_start` 时提供 `environment_id=openmetadata-local`。如果凭据来自用户 Prompt，Agent 按下列顺序调用：

```text
browser_session_start
→ browser_auth_prepare(session_id, identifier, password)
→ browser_auth_recover(session_id)
```

`browser_auth_prepare` 的请求模型使用 `SecretStr`，服务端不会把明文写入 ToolResult、trajectory、日志或 artifacts；临时 Provider 在下一次恢复尝试后立即清空，动态脱敏注册值保留到 Session 关闭。上游聊天客户端和 MCP 调用界面仍可能保存用户 Prompt/Tool 参数，本项目无法消除这部分外部留存。不得传入 selector、`secret_ref` 或任意动作。真实 OpenMetadata 凭据 smoke test 尚未执行，因此启用前仍需使用专用测试账号验证。

外部 Agent 根据 Skill 跨多个 Tool 调用组织“确保环境 → 编译测试 → 执行 → 取证 → 诊断 → 修改代码 → 重启 → 回归”。Tool Service 只负责一次调用内部的确定性协调。特别是 Repair Supervisor 只保存策略和状态，真正的代码修改仍由外部编码 Agent 完成。

### 2.3 Tool 注册

Tool 由项目开发者在 FastMCP Server 的 Python 代码中定义，Server 启动时注册。用户只配置和连接 MCP Server。

```python
def register_workflow_tools(
    mcp: FastMCP,
    workflow_service: WorkflowService,
) -> None:
    @mcp.tool()
    async def workflow_run(
        request: WorkflowRunRequest,
    ) -> ToolResult:
        """运行一个已发布的通用网页 Workflow。"""
        return await workflow_service.run(request)
```

Agent 通过 MCP `list_tools` 获取 Tool 名称、描述和输入 Schema。

### 2.4 输入输出

```python
class WorkflowRunRequest(BaseModel):
    workflow_id: str | None = None
    capability: str | None = None
    inputs: dict[str, object]
    request_id: str
    trace_id: str | None = None

class ToolResult(BaseModel):
    status: Literal[
        "passed",
        "failed",
        "needs-input",
        "needs-review",
    ]
    phase: Literal[
        "validation",
        "matching",
        "safety",
        "execution",
        "verification",
        "cleanup",
    ]
    trace_id: str
    request_id: str
    run_id: str | None = None
    data: dict[str, object] | None = None
    error: ToolError | None = None
    next_action: NextAction | None = None
    artifact_directory: str | None = None
    evidence_manifest: str | None = None
```

调用方可以传入 `trace_id` 串联多个 Tool；未传入时 `workflow_run` 自动生成。`request_id` 标识一次 Tool 请求，`run_id` 只在唯一匹配并真正进入 Runner 后生成。匹配失败仍返回 `trace_id` 和 `request_id`，但没有 `run_id` 或运行目录。

`ToolResult` 不一定代表浏览器已经执行：

- `needs-input`：尚未执行，需要补充参数或选择；
- `needs-review`：可能已经执行，但结果或清理状态不确定。

## 3. 第 2 层：Generic Workflow Engine

这一层回答：

> 使用哪个已发布流程，按什么顺序执行，怎样算成功，失败后怎样停止和清理？

### 3.1 Agent 是否参与

- **确定性回放**：Agent 不参与步骤决定，Runner 严格执行 published Workflow；
- **首次探索**：没有匹配流程时，Agent 只能通过低层 browser Tool 在白名单动作内选择下一步；
- **生成**：Recorder 保存事实轨迹，Generator 生成与轨迹绑定的 draft；
- **审核**：独立 Agent 调用接收结构化 draft、验证报告和回放证据，提交语义审核结论；
- **发布**：Agent 不能直接写 `published/`。只有不可由 Agent 绕过的 Validator、重复回放和 Policy Gate 全部通过，PublishService 才能原子发布。

### 3.2 内部模块

```mermaid
flowchart LR
  Q["WorkflowRunRequest"] --> M["Matcher<br/>查找 published 流程"]
  S[("WorkflowStore")] --> M
  M -->|"唯一匹配"| R["Runner<br/>步骤、验证、清理"]
  M -->|"多个候选"| N["needs-input<br/>返回候选差异"]
  M -->|"没有匹配"| F["WORKFLOW_NOT_FOUND<br/>返回 Agent"]
  F --> E["Agent + 低层 browser Tools<br/>受控探索"]
  E --> T["TrajectoryRecorder"]
  T --> G["WorkflowGenerator"]
  G --> V["WorkflowValidator"]
  V --> P["重复回放 + 独立 Agent Review<br/>+ Policy Gate + PublishService"]
  P --> S
  R --> L["ResourceLedger"]
  R --> O["WorkflowResult"]
```

| 模块 | Agent 是否参与 | 输入 | 输出 |
| --- | --- | --- | --- |
| Matcher | 不直接参与 | capability/ID、参数、环境和安全上下文 | 唯一 Workflow、`needs-input` 或 `WORKFLOW_NOT_FOUND` |
| Runner | 不参与 | Workflow、参数、RunContext | WebAction、WorkflowResult |
| Explorer | 受控参与 | 用户目标、PageObservation | 下一条白名单 WebAction |
| Recorder | 不参与 | 动作、revision、页面状态 | 原始轨迹 |
| Generator | 可辅助参数化，受 Schema 约束 | 原始轨迹 | draft Workflow |
| Validator | 不参与 | draft | Schema、安全、断言和清理检查结果 |
| Review | 独立 Agent 参与语义审核 | 内容哈希绑定的 draft、验证与回放报告 | 结构化审核结论，不能直接发布 |
| Policy Gate / Publisher | 不参与 | draft 与全部签名/哈希绑定报告 | 原子发布、拒绝或隔离 |
| Store | 不参与 | Workflow 和状态变化 | drafts/published/disabled 文件 |

`WorkflowMatcher` 是唯一的 Workflow 选择器。TestCase Compiler、Tool Service、Agent 和 Skill 都只能给出 `workflow_id` 或 capability/inputs，不能绕开 Matcher 直接挑选某个实现。

### 3.3 Matcher 的职责

Agent 先选择 MCP Tool；Tool 提供 capability；Matcher 选择实现该 capability 的内部 Workflow。

```text
只加载 published
→ 精确 workflow_id（如果指定）
→ 精确 capability
→ 风险策略
→ 明确权限和环境事实
→ Pydantic 输入兼容性
→ 确保结果唯一
```

- 一个候选：交给 Runner；
- 多个候选：返回 `needs-input` 和候选差异；
- 没有候选：返回 `WORKFLOW_NOT_FOUND`，再决定是否允许探索。

Matcher 使用结构化 metadata，不使用自然语言描述猜测：

```json
{
  "id": "web.form.create.basic.v1",
  "status": "published",
  "capability": "web.form.create",
  "risk": "test-write",
  "required_inputs": ["name"]
}
```

### 3.4 Workflow 模型

```python
class WorkflowDefinition(BaseModel):
    id: str
    version: int
    status: Literal["draft", "published", "disabled"]
    capability: str
    risk: Literal["readonly", "test-write", "delete"]
    input_schema: dict[str, object]
    targets: dict[str, TargetSpec]
    steps: list[WorkflowStep]

class WorkflowStep(BaseModel):
    id: str
    precondition: Assertion | None = None
    action: WebAction
    postcondition: Assertion | None = None
    resource_effect: ResourceEffect | None = None
```

目标规则保存在 Workflow 中，而不是写入平台专用 Python 模块：

```json
{
  "targets": {
    "form.name": {
      "region": "dialog",
      "strategies": [
        {"kind": "role", "role": "textbox", "name": "Name"},
        {"kind": "label", "value": "Name"}
      ]
    }
  },
  "steps": [
    {
      "id": "fill-name",
      "action": {
        "type": "fill",
        "targetRef": "form.name",
        "value": "${input.name}"
      }
    }
  ]
}
```

### 3.5 WorkflowRunner 的职责

Runner 将静态 Workflow 安全、确定、可验证地执行成一次运行：

```text
1. 接收唯一匹配的 Workflow 和参数
2. 解析当前 Step 和参数占位符
3. 检查前置条件
4. 写操作前登记 ResourceRecord
5. 调用 Browser.execute(WebAction)
6. 接收 ActionResult 和页面事实
7. 独立执行后置业务断言
8. 成功则继续；失败则停止、分类或清理
9. 输出 WorkflowResult 并写入 Artifacts
```

Runner 不定位 DOM，也不调用 Playwright。点击成功不等于业务成功，Create/Save/Delete 后必须重新检查最终对象或页面状态。

### 3.6 WorkflowResult

```python
class WorkflowResult(BaseModel):
    status: Literal["passed", "failed", "needs-review"]
    workflow_id: str
    run_id: str
    completed_steps: list[str]
    failed_step: str | None = None
    data: dict[str, object] | None = None
    resources: list[ResourceRecord] = []
    error: WorkflowError | None = None
    artifact_directory: str
```

## 4. 第 3 层：Browser Runtime

这一层回答：

> 当前 WebAction 在当前页面和 revision 下，怎样安全地解析目标并通过 Playwright 执行？

目标解析、区域、控件处理、认证观察和安全检查全部是 Browser Runtime 的内部组件，不再拆分额外架构层。

### 4.1 Agent 是否参与

- published Workflow 回放时不参与；
- 探索时只能通过低层 MCP Tool 间接请求 WebAction；
- 每个动作都要通过 origin、revision、区域、控件和风险检查。

### 4.2 统一动作协议

Workflow 与 Browser 之间只使用一套动作和结果协议：

```text
WebAction → ActionResult
```

```python
class TargetSpec(BaseModel):
    region: Literal[
        "page",
        "main",
        "sidebar",
        "dialog",
        "overlay",
        "toast",
    ]
    strategies: list[LocatorStrategy]
    expected_control: str | None = None

class FillAction(BaseModel):
    type: Literal["fill"] = "fill"
    target: TargetSpec
    secret_ref: SecretRef
    risk: RiskLevel
    expected_revision: int | None = None

WebAction = Annotated[
    NavigateAction
    | ObserveAction
    | ClickAction
    | FillAction
    | SelectValueAction
    | SubmitAction
    | AssertAction,
    Field(discriminator="type"),
]
```

返回：

```python
class ActionResult(BaseModel):
    status: Literal["passed", "failed"]
    action_type: str
    revision_before: int
    revision_after: int
    current_url: str
    observed_value: object | None = None
    observation: PageObservation | None = None
    error: AutomationError | None = None
```

### 4.3 BrowserAPI

```python
class BrowserAPI(Protocol):
    async def start(self) -> None: ...
    async def close(self) -> None: ...
    async def execute(
        self,
        action: WebAction,
        context: RunContext,
    ) -> ActionResult: ...
    async def observe(self) -> PageObservation: ...
    async def screenshot(self, path: str) -> None: ...
```

Runner 直接调用：

```python
result = await browser.execute(
    action,
    context,
)
```

### 4.4 Browser 内部组件

```mermaid
flowchart LR
  A["WebAction"] --> B["PlaywrightBrowser.execute"]
  B --> V["Revision / Origin / Risk 检查"]
  V --> T["Target Resolver"]
  T --> R["Region Model"]
  R --> C["Control Handler Registry"]
  C --> P["Playwright Python"]
  P --> O["ActionResult + PageObservation"]
  N["Network / Console / Page Error"] -.-> O
```

| 内部组件 | 职责 |
| --- | --- |
| Target Resolver | 按 role、label、placeholder、testid、文本和受限 CSS 解析目标 |
| Region Model | 限定 page、main、sidebar、dialog、overlay、toast |
| Control Handlers | 处理 select、combobox、contenteditable、menu、tree 等控件 |
| Auth Observer | 观察登录页、身份提供方、回调、401、refresh 失败和会话中断 |
| Safety Checks | 检查 allowed origin、revision、动作风险和禁止操作 |
| Observer | 收集 Network、Console、导航、页面错误和截图 |
| Session | 管理 Browser、Context、Page、revision 和动作锁 |

上表同时包含当前实现和目标组件：Target Resolver、Region、Safety Checks、Session、最小 Click Control Handler Registry、通用 Auth Policy/Observer、认证冻结、环境变量白名单 Secret Provider、专用认证恢复与显式解冻、pageerror、导航时间线、脱敏 HTTP 时间线、DOM 摘要和失败截图敏感控件遮罩已经实现；复杂 Control Handler、外部 Vault/Keyring Provider 和真实 OpenMetadata 凭据 smoke test 仍未完成。失败截图仍由 Runner 以 best-effort 方式触发。

### 4.5 目标解析

推荐顺序：

```text
可访问角色 + 可访问名称
→ label 关联
→ placeholder
→ test id
→ 稳定文本
→ 受限 CSS 回退
```

例如：

```json
{
  "type": "fill",
  "target": {
    "region": "dialog",
    "strategies": [
      {"kind": "role", "role": "textbox", "name": "Name"},
      {"kind": "label", "value": "Name"}
    ]
  },
  "value": "PW_TEST_record"
}
```

执行含义：只在当前 dialog 中，优先查找名为 Name 的 textbox；如果未命中，再按 label 查找；唯一定位后填写指定值。

### 4.6 控件适配

```text
browser/controls/
  native_select.py
  aria_combobox.py
  contenteditable.py
  menu.py
  tree.py
  inline_editor.py
```

```text
真实 <select>        → NativeSelectHandler
role=combobox        → AriaComboboxHandler
contenteditable      → ContentEditableHandler
role=tree            → TreeHandler
搜索型下拉框         → SearchDropdownHandler
```

Agent 和 Workflow 不决定控件类型，由 Browser 根据真实 DOM/ARIA 事实选择 Handler。

### 4.7 revision、认证和观察

页面导航、弹窗变化、下拉打开、列表刷新或 React 重渲染后 revision 递增。旧 revision 的 target 必须返回 `STALE_REFERENCE`。

Network 和 Console 只提供事实：

| 事实 | 输出分类 |
| --- | --- |
| refresh 失败、401、跳登录页 | `AUTH_SESSION_INTERRUPTED` |
| 明确 HTTP 403 | `PERMISSION_RESTRICTED` |
| DOM 类型与动作不匹配 | `AUTOMATION_CONTROL_TYPE_ERROR` |
| 元素持续动画或遮挡 | `UI_STABILITY_ISSUE` |
| 前端资源或翻译错误 | `RESOURCE_OR_I18N_DEFECT` |

认证中断后，Browser 返回事实；Runner 冻结写入、最多重登一次，并只验证上一写操作是否生效，禁止直接重复 Save/Delete/Create。

## 5. Workflows 与 Artifacts

### 5.1 Workflow 存储

```text
workflows/
  drafts/       探索生成，不能正式回放
  published/    审核通过，Matcher 可以选择
  disabled/     已停用，不能执行
```

Workflow 保存 capability、输入 Schema、TargetSpec、步骤、断言、资源影响和清理策略。禁止保存临时 target ID、Playwright Locator、密码、Cookie、Token 或 Authorization。

### 5.2 Artifacts 存储

当前实现会生成：

```text
artifacts/<run_id>/
  manifest.json
  run.log.jsonl
  result.json
  steps.json
  browser-events.json
  screenshots/
  failure.json             仅失败时
```

`run.log.jsonl` 以一行一个 JSON 事件记录 Runner、步骤、Browser 启停、证据和清理时间线；每条记录包含 `trace_id`、`request_id`、`run_id` 和 `workflow_id`。`manifest.json` 是 Evidence Manifest v1，列出证据类型、相对路径、内容类型、脱敏/截断状态和完成状态。

`browser-events.json` 保存限量的 Console、requestfailed 和 HTTP 4xx/5xx 摘要；统一 Redactor 会清理敏感字段、Bearer、URL 用户信息、query 和 fragment。更完整的证据域仍计划增加：

```text
artifacts/<run_id>/
  network.har
  page-errors.json
  navigation-timeline.json
```

Artifacts 保存“本次运行发生了什么”，并必须脱敏。

## 6. 当前已实现 Workflow 的执行示例

当前示例检查 OpenMetadata 页面：

```mermaid
sequenceDiagram
  participant U as 用户
  participant A as Agent
  participant M as MCP
  participant W as Workflow Engine
  participant B as Browser Runtime

  U->>A: 检查 OpenMetadata 页面
  A->>M: workflow_run(web.page.inspect, url, expected_title)
  M->>W: WorkflowRunRequest
  W->>W: 匹配 published Workflow并校验参数
  W->>B: navigate localhost:8585
  B-->>W: ActionResult
  W->>B: assert title contains OpenMetadata
  B-->>W: ActionResult
  W->>B: observe
  B-->>W: PageObservation
  W->>W: 保存 result.json 和 steps.json
  W-->>M: WorkflowResult + artifacts
  M-->>A: ToolResult
  A-->>U: 页面访问和标题验证成功
```

另一个 published Workflow `web.session.inspect.openmetadata.v1` 用于判断新鲜 Browser 是否处于已登录页面：

```text
navigate localhost:8585
→ 在 2 秒稳定窗口内拒绝 */signin*
→ 断言侧栏唯一可见 a[href="/my-data"]
→ observe
```

该 Workflow 只判断页面状态，不执行登录。`/signin` 和 `/my-data` 规则属于 OpenMetadata 专用配置；延迟否定 URL 断言和目标唯一可见检查仍是通用 Browser 能力。

## 7. 没有 Workflow 的执行示例

```mermaid
flowchart LR
  A["Agent 提交目标"] --> M["Matcher"]
  M -->|"WORKFLOW_NOT_FOUND"| S["Agent 根据 Skill 发起探索"]
  S --> E["低层 Browser Tool<br/>受控调用 Browser Runtime"]
  E --> R["Recorder 记录动作、revision 和结果"]
  R --> G["Generator 去噪和参数化"]
  G --> D["保存带内容哈希的 draft"]
  D --> V["确定性 Validator"]
  V --> X["干净会话重复回放"]
  X --> H["独立 Agent 语义审核"]
  H --> P["不可绕过的 Policy Gate<br/>+ 原子 PublishService"]
  P --> Y["下次由 Matcher + Runner 回放"]
```

探索成功只能产生 draft；页面变化必须更新 revision。Agent 可以生成和审核 Workflow，但不能直接改写 `published/`、伪造 `approved=true` 或使用 `force_publish`。首个自主发布版本只允许 `readonly` 且动作限定为 `navigate`、`observe`、固定步长 `scroll`、`assert`；发布后的 smoke test 失败时自动隔离新版本并恢复上一可用版本。

## 8. 谁决定什么

| 决策 | 负责组件 |
| --- | --- |
| 用户想做什么 | Agent |
| 调用哪个 MCP Tool | Agent |
| 哪个 published Workflow 实现 capability | WorkflowMatcher |
| 业务步骤和顺序 | Workflow + Runner |
| 怎样算业务成功 | Workflow Assertion |
| 目标在当前页面哪里 | Browser Target Resolver |
| 控件采用哪种策略 | Browser Control Handler |
| target 是否过期 | Browser revision |
| 怎样真正点击和输入 | Browser Runtime + Playwright |
| Network 和 Console 出现什么 | Browser Observer |
| 任务 passed/failed/needs-review | WorkflowRunner |
| 测试语义草稿与跨 Tool 顺序 | 外部 Agent + Skill |
| 测试模型是否合法、怎样编译 | TestCase Validator / Compiler |
| 一次 Tool 内部怎样协调组件 | Tool Service |
| 失败证据如何归一化 | Evidence Domain |
| 失败原因候选与证据引用 | Diagnosis Engine |
| 修复迭代上限、diff 与回归状态 | Repair Supervisor |
| 代码怎样修改 | 外部编码 Agent |
| draft 的语义审核 | 独立 Agent Review |
| Workflow 是否允许发布 | 确定性 Policy Gate + PublishService |
| 怎样向用户说明结果 | Agent |

## 9. 目标目录结构

```text
.opencode/skills/
  agent-browser-automation/
    SKILL.md                    Agent 使用通用 MCP Tool 的指导
src/agent_browser_automation/
  __main__.py
  config.py
  mcp/                          第 1 层：通用接入
    server.py
    schemas.py
    tools/
      workflow_tools.py
      browser_tools.py
      environment_tools.py
      testcase_tools.py
      evidence_tools.py
      diagnosis_tools.py
      repair_tools.py
      publishing_tools.py
  application/                  单次 Tool 调用的确定性服务
  environment/                  服务启动、健康检查、日志和受限恢复
  testing/                      TestCase 模型、Validator、Compiler 和执行计划
  evidence/                     Evidence Manifest、采集索引和统一脱敏
  diagnosis/                    基于证据的失败分类与原因候选
  repair/                       迭代策略、Git diff 和回归状态监督
  publishing/                   draft 验证、回放、审核凭证、Policy Gate 和发布
  workflow/                     第 2 层：通用流程
    action.py
    types.py
    matcher.py
    runner.py
    explorer.py
    trajectory_recorder.py
    generator.py
    validator.py
    store.py
    result.py
  browser/                      第 3 层：浏览器运行
    browser_api.py
    playwright_browser.py
    target_resolver.py
    regions.py
    observer.py
    session.py
    controls/
      base.py
      native_select.py
      aria_combobox.py
      contenteditable.py
      menu.py
      tree.py
      inline_editor.py
  shared/
    artifacts.py
    errors.py
    classifications.py
    run_context.py
    redaction.py
    tracing.py
    structured_logging.py
    evidence_manifest.py
    resource_ledger.py
    paths.py
workflows/
  drafts/
  published/
  disabled/
artifacts/
tests/
  unit/
  integration/
  e2e/
demo/                           最底层浏览器测试环境与数据
```

上图是目标目录，不代表这些目录当前均已存在。当前源码仍主要由 `mcp/`、`workflow/`、`browser/` 和 `shared/` 组成；新增模块应按阶段渐进落地，不能先创建空目录后宣称能力完成。

## 10. 技术栈

```text
Python                核心实现语言
FastMCP / MCP SDK     向 Agent 暴露通用 Tools
Pydantic              请求、Workflow、WebAction、Observation 和 Result Schema
Playwright Python     浏览器自动化
async / await         异步执行模型
pytest                单元、集成和端到端测试
Ruff + Pyright        代码质量和类型检查
JSON                  Workflow 持久化
```

## 11. 最小安全与发布规则

- 不保存密码、Cookie、Token、Authorization 或浏览器存储；
- 禁止任意 JavaScript、未授权 origin 和临时 Playwright ref；
- 写入对象必须符合运行时安全策略；
- 删除只能作用于本次运行登记且允许清理的对象；
- draft 至少包含业务断言、影响说明和清理策略才能发布；
- published 版本不能被探索过程直接覆盖；
- 自动发布必须绑定不可变 draft 内容哈希、确定性验证报告、干净会话重复回放结果和独立 Agent 审核结论；
- Agent 无权直接写 `published/`、修改 Policy Gate、跳过回放或强制发布；
- 首期自动发布仅限 readonly；发布使用原子写入，失败 smoke test 必须自动隔离或回滚；
- 入口未发现只报告当前范围事实，不直接判定产品缺陷；
- 只有明确 403 或权限提示才能分类为 `PERMISSION_RESTRICTED`；
- 认证中断后冻结写入，禁止直接重复 Save/Delete/Create；
- Save/Delete/Create 等高风险按钮禁止 `force`。

## 12. 实施状态与后续顺序

1. `[完成]` 公共 Pydantic 模型、错误分类和 RunContext；
2. `[完成]` Browser API、PlaywrightBrowser、revision、origin 检查和 Session 锁；
3. `[部分完成]` Target Resolver、Region 和 Observer 基础能力；Console/异常 Network 的安全证据持久化已完成；
4. `[完成]` 只读 Workflow Store、Matcher、Runner、断言和基础 Artifacts；
5. `[完成]` FastMCP Server 和 `workflow_run`；
6. `[完成]` 固定只读 OpenMetadata Workflow 和真实 Chromium 验证；
7. `[完成/P0]` 巩固只读链路：安全回归、行为基线、Observer 持久化、OpenMetadata session Workflow、run 级 JSONL 日志、trace id、统一 Redactor 和 Evidence Manifest v1；
8. `[完成/P1]` 环境与正式 Skill：声明式 Store、四个 Environment Tool、HTTP/TCP 健康检查、受管子进程与命令、限量脱敏日志、有限恢复、真实 OpenMetadata Compose 适配器、demo 和正式 Skill 均已完成；真实重启和只读 Browser smoke test 已通过，OpenCode MCP 连接已验证；
9. `[完成/P2]` 测试与只读 Workflow 学习：TestCase 模型/Compiler、低层 browser Tools、Explorer/Recorder/Generator，以及“确定性校验 → 双回放 → 独立 Agent 审核 → Policy Gate → smoke/回滚”的 readonly 自动发布；
10. `[完成/只读 P3]` 证据与诊断：环境与 Workflow Manifest、DOM 摘要、pageerror、导航与脱敏 HTTP 时间线、失败摘要查询和 Evidence-cited Diagnosis Engine；完整 HAR 的 headers/body、跨后端日志自动关联和重型 trace 因敏感信息风险继续关闭；
11. `[完成 P4 认证批次]` 认证与受控交互：风险模型、最小 Click、Environment Auth Policy、Session 一次性 Prompt Secret Provider、认证冻结、专用准备/恢复 Tool、受控凭据 Fill、验证后显式解冻、LocalSSO 双 Origin E2E 和泄漏回归均已完成；
12. `[P5 CleanupPlan 自动学习基础完成]` 增加非生产 Write Policy、单资源/单提交 test-write、幂等 ResourceLedger、显式清理，以及六个 cleanup 学习发布 Tool；实时轨迹自动泛化 draft，经语义/Origin/Policy 校验、两个不同测试资源真实清理和独立审核后原子写入 Environment；OpenMetadata 尚未运行这条真实学习链路；
13. `[下一阶段/最高优先级]` 通用网页操控与任务路由：公开分动作 Click/Fill/Select/Submit，补齐 Control Handler 和交互 Workflow 回放；更新正式 OpenCode Skill，使自然语言任务先匹配 published Workflow，未命中时自动进入 Browser 探索，成功后记录轨迹并沉淀固定 Workflow；
14. `[下一阶段验收]` 在 OpenMetadata 上选择至少一个没有现成 Workflow 的任务，首次由 Agent 通过真实网页完成探索并验证，随后发布 Workflow；第二次以不同业务输入匹配并固定回放，全程除 Environment Tool 外不直接调用平台 API；
15. `[后续]` 将阶段性 `metadata_table_create` API 原型迁移或替换为浏览器探索/Workflow 示例，再继续 Repair Supervisor 和更广泛写操作；
16. `[最终交付]` 将 environment/browser/workflow/test/evidence/diagnosis/repair/publishing 能力稳定为 MCP Tools，并完成 OpenCode + OpenMetadata 演示验证。

近期不实现 DAG、向量数据库、复杂原值恢复或动态加载任意第三方代码。自动发布和自动修复是目标能力，但必须按上述只读范围、Policy Gate、迭代上限和可审计证据逐步开放。
