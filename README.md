# Agent Browser Automation

面向 AI Agent 的通用 Web 浏览器自动化服务。用户用自然语言描述目标，Agent 通过 MCP 调用稳定 Tool；Workflow Engine 匹配并执行已发布流程；Browser Runtime 解析网页目标、识别控件并通过 Playwright Python async API 操作 Chromium。

核心系统不绑定任何具体平台。平台页面只作为最底层 Browser Runtime 的实际运行目标。

> 本文同时描述目标架构和当前实现。P0“巩固只读纵向链路”已经完成，当前下一阶段是 P1“环境启动与正式 Agent Skill”。目标是把环境启动、测试用例、证据、诊断、修复监督和 Workflow 学习作为三层执行核心周围的可选能力，最终封装成可由 Agent 调用的 MCP 插件。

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
- Browser Session、动作锁、私有 Chromium 启动、allowed origin、revision、导航、观察和只读断言；
- role、label、placeholder、testid、text 和受限 CSS 的 Target Resolver 基础实现；
- `trace_id`、`request_id`、`run_id` 的分层关联与结构化 Tool 返回；
- 统一 Redactor，以及对 ToolResult、JSON artifacts、URL、异常和 Observer 事件的脱敏；
- `result.json`、`steps.json`、`browser-events.json`、`run.log.jsonl`、`manifest.json`、`failure.json` 和失败截图；
- Console、requestfailed 和 HTTP 4xx/5xx 的限量、脱敏证据快照，以及 Evidence Manifest v1；
- OpenMetadata 页面可达与 session 状态两个 published readonly Workflow；
- OpenMetadata `/signin` 拒绝、已登录壳层验证或明确 skip 的 E2E；
- FastMCP `workflow_run` 注册；
- 单元测试和真实 Playwright 集成测试。

当前明确未实现：

- 对外可用的 `workflow_search`、`workflow_continue` 和低层 `browser_*` Tools；
- click/fill/select/submit 的正式执行与 Control Handler Registry；
- 登录、SSO、认证中断恢复和写操作冻结；
- ResourceLedger、Create/Save/Delete、写后验证和安全清理；
- Environment Orchestrator、TestCase/Compiler、Diagnosis、Repair Supervisor；
- Explorer、Recorder、Generator，以及由 Agent 审核但必须通过确定性 Policy Gate 的自动发布。

因此当前版本只允许 `navigate`、`observe` 和 `assert`。即使 Workflow 声明为只读，只要包含 click/fill 等动作也会被 Validator 拒绝。

### 0.2 环境准备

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

项目对外表现为一个 MCP 插件，但内部不把所有能力硬拆成新的“层”。稳定的浏览器执行主链仍然只有三层：MCP 接入、Workflow Engine、Browser Runtime。外部 Agent/Skills 负责跨 Tool 决策；环境、测试、证据、诊断、修复和 Workflow 学习是围绕主链工作的能力模块。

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

## 2. 第 1 层：MCP 通用接入层

这一层回答：

> Agent 可以调用哪些能力，请求是否合法，本次 Tool 调用应该返回什么结构？

### 2.1 Agent 是否参与

Agent 参与意图理解、Tool 选择和参数提取。Agent 不直接选择内部 Workflow 版本，也不参与 published Workflow 的逐步执行。

### 2.2 通用 Tool

当前已经注册：

```text
workflow_run
```

目标架构计划注册：

```text
environment_ensure
environment_status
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

repair_begin
repair_check
repair_evaluate
repair_finish

browser_session_start
browser_observe
browser_navigate
browser_act
browser_assert
browser_session_close

workflow_draft_create
workflow_validate
workflow_verify
workflow_review_submit
workflow_publish
```

- `workflow_*`：正常确定性回放；
- `environment_*`：启动服务、检查端口与健康状态、读取日志和执行受限恢复；
- `testcase_*` / `test_run`：校验测试模型、编译成 capability/inputs 并执行；
- `evidence_*` / `diagnosis_*`：读取标准证据清单并输出基于事实的诊断；
- `repair_*`：维护迭代上限、Git diff、重启与回归状态，不直接修改代码；
- `browser_*`：首次探索和排障，不能绕过 Browser 安全检查；
- `workflow_draft_*` / `workflow_validate` / `workflow_verify` / `workflow_review_submit` / `workflow_publish`：受控学习与自动发布；
- 尚未实现的 Tool 不能出现在 MCP `list_tools` 中。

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
    value: str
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

上表同时包含当前实现和目标组件：Target Resolver、Region、Safety Checks、基础 Observer 和 Session 已实现；Control Handler Registry、Auth Observer、导航时间线、pageerror 和自动截图策略仍未实现。当前失败截图由 Runner 以 best-effort 方式触发。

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

探索成功只能产生 draft；页面变化必须更新 revision。Agent 可以生成和审核 Workflow，但不能直接改写 `published/`、伪造 `approved=true` 或使用 `force_publish`。首个自主发布版本只允许 `readonly` 且动作限定为 `navigate`、`observe`、`assert`；发布后的 smoke test 失败时自动隔离新版本并恢复上一可用版本。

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
8. `[当前下一阶段/P1]` 环境与正式 Skill：实现 `environment_ensure/status/logs/restart`，打通“任务 → 启动环境 → 健康检查 → 浏览器访问”，并形成可复用 Agent Skill；
9. `[后续/P2]` 测试与只读 Workflow 学习：建立 TestCase 模型、Validator/Compiler、低层 browser Tools、Explorer/Recorder/Generator，以及“确定性校验 → 重复回放 → 独立 Agent 审核 → Policy Gate”的 readonly 自动发布；
10. `[后续/P3]` 证据与诊断：在 Manifest v1 基础上扩展 DOM/pageerror/HAR/导航时间线、跨前后端日志关联、失败问题包和 Diagnosis Engine；
11. `[后续/P4]` 认证与受控交互：Secret Provider、Auth Observer、click/fill、Control Handler Registry 和 LocalSSO E2E；
12. `[后续/P5]` Agent 驱动修复闭环与写操作：Repair Supervisor、最大迭代次数、Git diff/修改记录/测试证据留存、重启回归，以及 ResourceLedger、写后验证、补偿和安全清理；
13. `[最终交付]` 将 environment/browser/workflow/test/evidence/diagnosis/repair/publishing 能力稳定为 MCP Tools，并完成 OpenCode + OpenMetadata 演示验证。

近期不实现 DAG、向量数据库、复杂原值恢复或动态加载任意第三方代码。自动发布和自动修复是目标能力，但必须按上述只读范围、Policy Gate、迭代上限和可审计证据逐步开放。
