# OpenMetadata Web UI 测试 — 问题总结

> 生成时间：2026-08-17（阶段一~四）/ 2026-08-18（阶段五表单测试追加）
> 测试工具：Playwright（驱动用户提供的 Chrome for Testing 151.0.7922.34）
> 目标环境：`http://localhost:8585`（OM 1.12.14）
> 数据来源：`readonly-results.json` + `fix-results.json` + 探查阶段记录 + `forms-results.json` + `forms2-results.json` + `forms3-results.json` + `forms4-results.json`
> Trace 回放：`npx playwright show-trace D:\HYT\metadata_test\.probe\<trace 文件>`（在 `D:\HYT\metadata_test` 下执行；可选 `trace.zip` / `forms-trace.zip` / `forms2-trace.zip` / `forms3-trace.zip` / `forms4-trace.zip`）

---

## 阶段一：环境准备与工具链问题

| 步骤 | 结果 | 问题与处理 |
|---|---|---|
| 1. 探查工作目录 `D:\HYT\metadata_test` | 只有一个 `opencode.json` | 无现成测试项目，无保存的登录态，需从零搭 |
| 2. 检查 `D:\HYT\playwright` | 是**未构建的源码仓库**（无 `lib/`，无 `node_modules`） | **无法直接 require**，与用户"直接调用这个就行"的预期不符；确认后改走"本地装官方包" |
| 3. 检查全局/已安装 | 全局无 playwright，系统无可用 chromium | 需新装 |
| 4. `npm install playwright` | 成功，v1.62.1 装入 `D:\HYT\metadata_test\node_modules\playwright` | 无问题 |
| 5. `npx playwright install chromium` 下载浏览器 | **卡死**：ms-playwright 缓存 5 分钟零增长，两次超时/中断 | Playwright 官方 CDN（`playwright.azureedge.net`）本机网络不通 |
| 6. 改用 `channel:'msedge'` 驱动系统 Edge | 成功（Edge v151） | 绕过下载，但非用户期望的"用下载的包" |
| 7. 用户提供 `C:\Users\20491\Downloads\chrome-win64.zip` | 解压到 `C:\Users\20491\AppData\Local\ms-playwright\chrome-win64\chrome.exe`，用 `executablePath` 驱动成功（`CHROME_OK 151.0.7922.34`） | 最终方案，稳定可用 |

**阶段结论**：工具链就绪，浏览器为用户提供本地包（非 Playwright 官方 CDN 下载）。

---

## 阶段二：登录与页面探查（4 轮）

### 探查轮 1（`probe.mjs`）—— 登录检测误判
| 步骤 | 结果 | 问题 |
|---|---|---|
| 打开 `http://localhost:8585` | 跳 `/signin`，页面只有"Sign in with LocalSSO"按钮 | **不是直接用户名/密码表单**，首轮按"直接有密码框"判断 → `needLogin=false` → 漏登 |
| 误判后继续读页 | 侧边栏 0、个人菜单抓到整条侧栏 | 登录态缺失导致后续全废 |

**修正**：改为先点 "Sign in with LocalSSO" → 跳 `sso.localhost:8000` 表单 → 再填凭据。重跑成功，落 `/my-data`。

### 探查轮 2（`probe2.mjs`）—— 个人菜单抓取器误匹配
| 步骤 | 结果 | 问题 |
|---|---|---|
| 展开侧栏 3 个父级子菜单 | Observability 4 项、Domains 2 项、Govern 4 项（真实） | **子菜单累积展开**：Domains 子项列表混入 Observability 的 4 项（展开前未收起上一个） |
| 抓个人菜单 | 抓到的是整条侧栏菜单（Home/Explore/.../Glossary/Classification/Metrics） | **下拉选择器误匹配**：侧栏 `ul` 带 `role="menu"`，被 `[role="menu"], [class*="dropdown"]` 抓到 |

**修正**：改用"排除 `left-sidebar` 后代 + 取 top-right overlay"的选择器（probe3 的 `user-profile-dropdown-overlay` 定位）。

### 探查轮 3（`probe3.mjs`）—— 个人菜单准确抓取
| 步骤 | 结果 | 问题 |
|---|---|---|
| 点 `dropdown-profile` | 正确抓到 overlay：Switch Persona→"No persona assigned"[禁]、Roles→"Admin"[禁]、Inherited Roles→"Data Consumer"[禁]、Teams→"Organization"[可点]、Logout | 用 `.ant-dropdown-menu-item` 仍漏掉渲染为 `.ant-dropdown-menu-item-group-title` 的 Logout（probe-full 同样漏） |
| 首页主区 | 2 项：`welcome-screen-close-btn`、`Take a product tour`→`/tour`；4 文本块 | 无 |

### 探查轮 4（`probe-full.mjs`，合并版，用新 Chrome 重跑）
| 步骤 | 结果 | 问题 |
|---|---|---|
| 登录 | 落 `/my-data` | 无（login 加了 Enter 回退后稳定） |
| 个人菜单 | 抓到 4 项（漏 Logout） | 同轮 3 的 Logout 漏抓 |
| 子菜单 | Observability 4 / Domains 6 / Govern 10 | 同轮 2 的累积问题（数字虚高，去重后真实为 4/2/4） |

**阶段结论**：登录与功能清单确认完毕；已知 2 个脚本侧数据瑕疵（子菜单累积、个人菜单漏 Logout），均不影响最终清单（已交叉校正）。

---

## 阶段三：只读功能测试（15 用例）

脚本：`probe-readonly.mjs`（含 trace）。每用例点击前校验元素存在/可见/可用，禁用坐标点击，优先 `getByRole/getByTestId`。

### 首轮：登录失败导致全部废跑
| 步骤 | 结果 | 问题 |
|---|---|---|
| TC1 登录 | 落点停在 `http://sso.localhost:8000/login?...`（SSO 表单页） | `login()` 缺 `else press Enter` 回退；SSO 提交按钮文字未匹配 `/sign\s*in/i` → 表单未提交 |
| TC2~TC15 | 全部在未登录态跑，元素几乎全 "not found" | 登录失败的连锁后果 |

**修正**：`login()` 加 `else await pwd.press('Enter')` 回退。重跑 `post-login url http://localhost:8585/my-data`，登录稳定。

### 修正后：15 用例逐项结果

| # | 功能 | 操作 | 预期 | 实际 | 状态 | 出错/问题 |
|---|---|---|---|---|---|---|
| 1 | 登录首页 | LocalSSO 登录 | 到 /my-data、侧栏可见 | 到达 `/my-data`，侧栏可见 | 通过 | 无 |
| 2 | 导航与返回 | 点侧栏 Explore→返回 | 落 /explore 后返回 /my-data | Explore落地=true、返回=`/my-data` | 通过 | 无 |
| 3 | 搜索自动补全 | 搜索框填"user" | 出现建议下拉 | 首轮"建议=1"是误抓侧栏面板 | **数据瑕疵** | 修正补测：排除侧栏后下拉数=0 → 真实**无自动补全** |
| 4 | 列表与分页 | 进 /explore、点下一页 | 列表有数据、分页可点 | 列表链接=96、分页可见、下一页可点 | 通过 | 无 |
| 5 | 筛选 | 找 main 区 checkbox | 勾选后列表更新 | 未发现 checkbox 形式控件 | 当前环境不可用 | Explore 筛选疑为 tag/按钮形式，非 checkbox，未确认 |
| 6 | 排序 | 点排序触发器 | 展开排序选项 | URL 出现 `sortOrder=asc`（切换生效），但首轮"选项=8"是误抓侧栏+tabs | **数据瑕疵** | 修正补测：排除侧栏后下拉项数=0 → 真实**无字段选择下拉**，排序为升降序切换 |
| 7 | 列表→详情 | 点首项链接 | 进详情页、URL 变化 | 跳 `/settings/services/databases`，URL 变化=true | 通过 | 无 |
| 8 | 详情 tab | 点 role=tab | 切换后 active 变 | 2 tab，before=true/after=false，URL 变 `?tab=pipelines` | 通过 | 无 |
| 9 | 侧栏折叠 | 点 sidebar-toggle | 宽度变化 | 228→72→228 | 通过 | 无 |
| 10 | 帮助弹窗 | 点 help-icon | 非侧栏的帮助项 | 首轮"项=10"含误抓侧栏项 | **数据瑕疵** | 修正补测：真实项=Tour,Docs,API,Slack Support,Version 1.12.14 |
| 11 | 语言弹窗 | 点 language-selector | 语言选项列表 | 首轮"项=12"全是侧栏菜单项 | **数据瑕疵** | 修正补测：真实=19 种语言（English/简体中文/繁體中文/日本語/한국어/Français/Español/Português×2/Русский/Deutsch/العربية…） |
| 12 | 个人菜单 | 点 dropdown-profile | Organization/Logout | 4 项：No persona assigned[禁]、Admin[禁]、Data Consumer[禁]、Organization[可点] | 通过 | Logout 未被该抓取器捕获（渲染为 group-title），实际存在 |
| 13 | Glossary 树 | 进 /glossary 找树节点 | 展开后子节点 | 树无节点 | 当前环境不可用 | 无测试数据 |
| 14 | Lineage 页 | 点侧栏 Lineage | 页面加载、无写入 | 加载成功，title=`Lineage | OpenMetadata`，文本长 200 | 通过 | 内容稀疏（lineage 需先选实体） |
| 15 | Insights 列表 | 点侧栏 Insights | 列表加载 | 链接数=2 | 通过 | 无 |

### 阶段四：4 项修正补测（`probe-fix.mjs`）
针对首轮下拉抓取误匹配侧栏的 4 项，用"排除侧栏的下拉抓取器"重测：

| 修正项 | 操作 | 实际结果 | 状态 | 问题/说明 |
|---|---|---|---|---|
| 搜索自动补全 | /explore 搜索框填"user" | 排除侧栏后下拉数=0 | 当前环境不可用 | 输入关键字后**无自动补全下拉** |
| 排序选项 | /explore 点排序触发器 | 排除侧栏后下拉项数=0 | 当前环境不可用 | 无字段选择下拉；排序仅为升降序切换（URL `?sortOrder=asc`） |
| 帮助弹窗 | 点 help-icon | 项=Tour,Docs,API,Slack Support,Version 1.12.14 | 通过 | 真实帮助项，首轮是误抓 |
| 语言弹窗 | 点 language-selector | 19 种语言 | 通过 | 真实语言列表，首轮是误抓侧栏 |

---

## 阶段五：表单与交互测试（19 用例，4 轮，"填入后取消"模式）

> 测试目标：在不提交任何创建/编辑的前提下，覆盖当前环境真实可见的 Add/Edit 表单，验证字段元数据、必填校验、Cancel/返回行为。
> 约束：仅做"填入后取消"的可恢复测试；禁止删除、批量导入/编辑、系统配置、外部通知、生产采集等。
> 测试值：固定字符串 `zz-form-cancel-probe-NOTSAVED`，最多填 3 个文本字段后立即点 Cancel。
> 通用流程：登录 → goto 页面 → 找 Add/Edit 按钮 → 点击 → 捕获字段元数据 → 填值 → 点 Cancel/X → 验证弹窗关闭、未触发后端写操作。

### 轮次概览

| 轮次 | 脚本 | 用例数 | 通过 | 通过(候选/跳过) | 失败 | 当前环境不可用 |
|---|---|---|---|---|---|---|
| V1 | `probe-forms.mjs` | 8 | 5 | 0 | 1 | 2 |
| V2 | `probe-forms2.mjs` | 4 | 4 | 0 | 0 | 0 |
| V3 | `probe-forms3.mjs` | 3 | 0 | 1 | 1 | 1 |
| V4 | `probe-forms4.mjs` | 4 | 0 | 1 | 3 | 0 |
| **合计** | — | **19** | **9** | **2** | **5** | **3** |

### 通过的 Add 表单 Cancel 测试（7 个表单）

| # | 表单 | URL | 字段数 | 必填字段 | Cancel 结果 |
|---|---|---|---|---|---|
| 1 | Add Glossary | `/glossary`（按钮 `testid=add-glossary`，图标 plus） | 3 | `root/name` (aria) | 弹窗关闭 ✓ |
| 2 | Add Classification | `/tags` | 5 | —（label 含 `*` 但 DOM 无 `required`） | 弹窗关闭 ✓ |
| 3 | Add Metric | `/metrics` | 7 | `root/name` (aria) | 弹窗关闭 ✓ |
| 4 | Add Domain | `/domain` | 7 | —（同上） | 弹窗关闭 ✓ |
| 5 | Add Data Product | `/dataProduct` | 7 | —（同上） | 弹窗关闭 ✓ |
| 6 | Add Alert | `/observability/alerts`（按钮 `testid=create-observability`） | 3 | `Name` (aria) | 弹窗关闭 ✓ |
| 7 | Add Test (Test Library) | `/test-library` | 9 | Name, Entity Type, Test Platforms | 弹窗关闭 ✓ |

**共同结果**：填入测试值 → 点 Cancel → 弹窗一次性关闭，无二次确认弹窗、无残留、未触发后端写操作。

### 通过的探查/枚举（4 项）

| # | 操作 | URL | 结果 |
|---|---|---|---|
| 8 | Glossary Add 按钮发现 | `/glossary` | 找到 `testid=add-glossary` 图标按钮，点击后表单打开并成功 Cancel |
| 9 | Explore 按钮枚举 | `/explore` | 列出 21 个可见按钮，确认无 Add Service 入口 |
| 10 | Explore Service 过滤 | `/explore` | 点击快速过滤按钮成功，页面按钮构成无变化（仍 21 个） |
| 11 | bulk-edit-table 显式跳过 | `/database/local_postgres.demo_db` | 确认按钮可见可点，按约束未点击 |

### 失败用例与根本原因（5 项，均非 OM 业务功能 bug）

| # | 用例 | URL | 失败现象 | 根本原因分类 |
|---|---|---|---|---|
| 12 | V1 Metrics Cancel 未找到 | `/metrics` | V1 找不到 Cancel 按钮 | 脚本检测过严（V2 加 fallback 即通过） |
| 13 | V3 Service 详情页 Edit Service | `/service/databaseServices/local_postgres` | 点击 manage-button 后未出现 modal 表单 | 用例设计错误（manage-button 是 3 点菜单非 Edit Service 入口） |
| 14 | V4 edit-owner 内联编辑 | 同上 | Cancel 后 dropdown 残留 | OM 用 inline editor（dropdown），无 Cancel 按钮；判定标准与 UI 模式不匹配 |
| 15 | V4 manage 菜单 Escape 不关闭 | 同上 | 按 Escape 后下拉仍开 | 脚本焦点控制不当（列举菜单项后焦点丢失），OM 是否有键盘可访问性问题无法证伪 |
| 16 | V4 edit-description | `/database/local_postgres.demo_db` | 字段数=0；modal 关闭但 dropdown 残留 | OM 用富文本编辑器（react-quill / contenteditable），脚本读不到标准 input/textarea；混合性质 |

### 当前环境不可用（3 项）

| # | 用例 | URL | 原因 |
|---|---|---|---|
| 17 | V1 Glossary Add 按钮 | `/glossary` | V1 用 `getByRole('button', {name: /add glossary/i})` 匹配失败（按钮是图标 plus 无文字）；V2 改用 testid 即找到 |
| 18 | V1 Explore Add Service | `/explore` | 21 个可见按钮中无 Add Service 入口（OpenMetadata 1.12 创建 Service 应从 `/settings` 或具体 service 类型列表进入，未探查） |
| 19 | V3 Database manage-button | `/database/local_postgres.demo_db` | 点击 manage-button 后打开的是 dropdown 菜单而非 modal 表单 |

### 新增问题清单（OM 侧）

#### P1 — "Add Alert" 按钮打开的不是 Alert 规则表单（中）
- **复现**：登录 → `/observability/alerts` → 点 "Add Alert" 按钮（testid=create-observability，文字"Add Alert"）
- **预期**：打开 Alert 规则配置表单（含 Trigger / Filter / Action 字段）
- **实际**：表单字段为 `displayName`(必填)、`timeout`(placeholder="Connection Timeout (Seconds)")、`readTimeout`(placeholder="Read Timeout (Seconds)")，疑似 AlertingDestination / SMTP Connection 配置表单；modal 标题为空
- **URL**：`http://localhost:8585/observability/alerts`
- **截图**：`tc07-form-alert-add-after-cancel.png`、`tc6-form-alert-add-after-cancel.png`
- **错误原文**：无后端报错
- **说明**：可能 OM 1.12 设计如此（先建 Destination 再建规则），需 UI 团队确认

#### P2 — Classification / Domain / Data Product 表单必填字段未被 DOM 标记（中）
- **复现**：打开 Add Classification（或 Add Domain / Add Data Product）表单，读取 `root/name` 字段
- **预期**：DOM 上有 `required="true"` 或 `aria-required="true"` 属性
- **实际**：DOM 无任何 required 标记，仅在 label 文本中显示 `*`（如 label=`"Name\n *"`）；自动化工具与辅助技术无法识别为必填
- **URL**：`http://localhost:8585/tags`、`/domain`、`/dataProduct`
- **截图**：`tc-02-form-classification-add-after-cancel.png` 等
- **错误原文**：无（仅 DOM 属性缺失）
- **说明**：无障碍 / 自动化可访问性问题

#### P3 — Explore 页面缺少 "Add New Service" 入口（低）
- **复现**：登录 → `/explore` → 找 Add Service 按钮
- **预期**：列表页提供 "Add New Service" 按钮
- **实际**：21 个可见按钮中无 Add Service；唯一匹配的是右侧筛选面板里的 `testid=add-domain`（每行"添加域"图标）；点 "Service" 快速过滤后页面无变化
- **URL**：`http://localhost:8585/explore`
- **截图**：`tc-08-service-add-nobutton.png`、`tc3-explore-service-filter.png`
- **错误原文**：无
- **说明**：功能可用性/发现性问题，可能 Service 创建入口在 `/settings`

#### P4 — Service 详情页 Edit 入口点击后未打开表单（低）
- **复现**：访问 `/service/databaseServices/local_postgres` → 点击 `manage-button`（testid=manage-button）
- **预期**：打开编辑表单
- **实际**：manage-button 是 3 点菜单，打开下拉菜单（含 5 项：Announcements/Rename/Import/Export/Delete），非 modal 表单；其他候选 `edit-owner`/`edit-tier` 是 inline editor
- **URL**：`http://localhost:8585/service/databaseServices/local_postgres`
- **截图**：`tc2-manage-menu.png`、`tc1-service-edit-owner-after-cancel.png`
- **错误原文**：无
- **说明**：UI 设计而非 bug；inline editor 关闭需点击外部而非 Cancel

#### P5 — manage 三点菜单 Escape 未关闭下拉（低，存疑）
- **复现**：service 详情页点 manage-button 打开下拉 → 按 Escape
- **预期**：下拉关闭
- **实际**：下拉仍开（dropdown=true）
- **URL**：`http://localhost:8585/service/databaseServices/local_postgres`
- **截图**：`tc2-manage-menu.png`
- **错误原文**：无
- **说明**：可能含 OM 键盘可访问性问题，但脚本焦点未控制好，无法证伪

#### P6 — 富文本编辑器非标准表单元素（低）
- **复现**：database 详情页点 `edit-description` → 读取字段
- **预期**：出现 `<input>`/`<textarea>` 元素
- **实际**：字段数=0；OM 用 react-quill 富文本编辑器（contenteditable div），辅助技术无法识别字段
- **URL**：`http://localhost:8585/database/local_postgres.demo_db`
- **截图**：`tc3-form-db-edit-desc-after-cancel.png`
- **说明**：OM 设计选择，可访问性差但功能正常

### 因权限/数据/风险限制跳过的操作

| 跳过项 | 位置 | 原因 |
|---|---|---|
| `bulk-edit-table` 按钮 | `/database/local_postgres.demo_db`（testid=bulk-edit-table，文字"Edit"） | 禁止批量编辑（约束） |
| manage 菜单 "Import" 项 | service 详情页 3 点菜单 | 禁止批量导入（约束） |
| manage 菜单 "Delete" 项（danger=true） | 同上 | 禁止删除（约束） |
| manage 菜单 "Rename / Announcements / Export" 项 | 同上 | 与本测试目标无关，未逐项点击 |
| `/settings` 下任何 Add/Edit | 未访问 | 禁止修改系统配置（约束） |
| Explore 的 `add-domain`（每行） | `/explore` 右侧筛选面板 | 实际是"为该实体添加 Domain"内联动作，非"创建 Domain"入口 |
| Add Service 表单实际提交 | 未提交 | 未提供专用测试数据，仅做"填后取消" |
| 所有 Add 表单的 Submit 按钮 | 各 Add 表单 | 同上，全部走 Cancel 路径 |

---

## 被测系统观察到的错误（按规则仅记录，不分析根因、不调 API 重试）

### HTTP 错误（被动监听 response 事件，非主动调用）
| 状态 | URL | 出现次数 | 触发场景 | 阶段 |
|---|---|---|---|---|
| 404 | `http://localhost:8585/images/governance.png` | 多次 | signin 页加载时引用 | 三/五 |
| 404 | `http://localhost:8585/images/data-collaboration.png` | 多次 | signin 页加载时引用 | 三/五 |
| 4xx | `http://localhost:8585/api/v1/dataContracts/entity?entityId=900bf2aa-...&entityType=database` | 1 | 探查 database 详情页时触发 | 五 |
| 4xx | `http://localhost:8585/api/v1/dataContracts/entity?entityId=f33dc507-...&entityType=databaseService` | 1 | 探查 service 详情页时触发 | 五 |
| 4xx | `http://localhost:8585/database/local_postgres.demo_db` | 1 | 探查 database 详情页时触发（页面仍渲染 30 个按钮，疑似 SPA 客户端兜底） | 五 |

**说明**：signin 页静态图片 404 为已知非阻断问题；阶段五新增 3 条 4xx 均为探查详情页时被动监听到，按规则不排查后端根因。

### Console 错误（去重）
| 类型 | 内容 | 说明 |
|---|---|---|
| 资源加载 | `Failed to load resource: ... 404 (Not Found)` | 对应上述图片 404 |
| i18n | `i18next: key not found "label.notification-template"` | 翻译键缺失，多次，非阻断 |

### Page Errors（未捕获 JS 异常）
- **无**

---

## 问题分类汇总

### A. 工具链/环境问题（5 项）
1. `D:\HYT\playwright` 是未构建源码，无法直接 require
2. Playwright 官方 Chromium 下载卡死（CDN 不通）
3. 早期无凭据/无保存会话，阻塞登录
4. 首次探查工作目录为空，需从零搭测试
5. 模型不支持读图，截图仅存档

### B. 脚本侧数据瑕疵（3 项，均已修正）
1. **子菜单累积展开**：Domains/Govern 子项列表混入前一个父级的子项 → 去重后真实 4/2/4
2. **下拉抓取误匹配侧栏**：通用 `[role="menu"]`/`[class*="dropdown"]` 选择器抓到侧栏 `ul` → 改用排除 `left-sidebar` 的选择器
3. **个人菜单漏 Logout**：`.ant-dropdown-menu-item` 抓不到渲染为 `group-title` 的 Logout → 已知，实际存在

### C. 登录流程问题（2 项，均已修正）
1. /signin 非直接表单，需先点 "Sign in with LocalSSO" → sso.localhost:8000 表单
2. SSO 提交按钮文字不匹配正则 → 必须加 `else press Enter` 回退

### D. 被测系统功能层面（3 项"当前环境不可用"）
1. Explore 搜索无自动补全下拉（输入关键字后无建议）
2. Explore 筛选非 checkbox 形式（真实控件形式未确认）
3. Glossary 树无测试数据（树无节点）

### E. 被测系统后端错误（2 类，非阻断）
1. signin 页静态图片 404（governance.png / data-collaboration.png）
2. i18next 翻译键缺失（label.notification-template）

### F. 无 pageErrors（未捕获 JS 异常）：0

### G. 表单与交互测试新增问题（6 项，见阶段五详细清单）
1. **P1 — "Add Alert" 打开的是 Connection Timeout 表单**（中，UI 文案与表单内容不一致）
2. **P2 — Classification / Domain / DataProduct 表单必填字段 DOM 无 required 标记**（中，无障碍/可访问性）
3. **P3 — Explore 页面缺少 Add New Service 入口**（低，发现性）
4. **P4 — Service 详情页 manage-button 是三点菜单非 Edit 表单**（低，UI 设计）
5. **P5 — manage 菜单 Escape 未关闭下拉**（低，存疑，可能键盘可访问性）
6. **P6 — edit-description 用富文本编辑器，无标准表单元素**（低，可测性）

### H. 表单测试失败用例根本原因分类（5 项）
1. 脚本检测逻辑过严（V1 Metrics Cancel，V4 edit-owner 判定标准）— 2 项
2. 用例设计错误（V3 Service Edit 误识别 manage-button）— 1 项
3. 脚本焦点控制不当（V4 manage Escape）— 1 项
4. OM 用非标准控件（V4 edit-description 富文本编辑器）— 1 项，混合性质

### I. 表单测试跳过项（8 项，均按约束主动跳过）
1. `bulk-edit-table`（禁止批量编辑）
2. manage 菜单 "Import"（禁止批量导入）
3. manage 菜单 "Delete"（禁止删除）
4. manage 菜单其他项（与本测试目标无关）
5. `/settings` 下任何 Add/Edit（禁止修改系统配置）
6. Explore 的 `add-domain` 内联动作（非创建 Domain 入口）
7. Add Service 实际提交（未提供专用测试数据）
8. 所有 Add 表单的 Submit 按钮（仅做"填后取消"）

---

## 测试结果总览

| 维度 | 数量 |
|---|---|
| 只读用例总数 | 15（+4 修正补测） |
| 表单与交互用例总数 | 19（4 轮） |
| 只读通过 | 11 |
| 表单通过 | 9 |
| 表单通过(候选/跳过) | 2 |
| 表单失败 | 5（均非 OM 业务功能 bug） |
| 表单当前环境不可用 | 3 |
| 当前环境不可用（只读） | 3（搜索补全 / 筛选 checkbox / Glossary 数据） |
| 失败 / 阻塞（只读） | 0 |
| 脚本侧数据瑕疵（已修正） | 3（只读阶段） |
| 被测系统 HTTP 4xx | 5 类（2 类 signin 图片 + 3 类详情页探查） |
| 被测系统 console 错误 | 2 类（图片 404 / i18n 翻译键） |
| 被测系统 JS 异常 | 0 |
| 表单测试新增 OM 侧问题 | 6 项（P1~P6） |
| 表单测试主动跳过项 | 8 项 |

---

## 证据文件速查

| 文件 | 内容 |
|---|---|
| `D:\HYT\metadata_test\.probe\readonly-results.json` | 15 用例详细结果（steps/actual/status/evidence） |
| `D:\HYT\metadata_test\.probe\fix-results.json` | 4 项修正补测结果 |
| `D:\HYT\metadata_test\.probe\snapshot-full.json` | 探查阶段合并结果（含 process 流程日志） |
| `D:\HYT\metadata_test\.probe\trace.zip` | 只读阶段 Playwright trace（可回放） |
| `D:\HYT\metadata_test\.probe\tc-01..tc-15-*.png` | 只读各用例截图 |
| `D:\HYT\metadata_test\.probe\fix-*.png` | 修正补测截图 |
| `D:\HYT\metadata_test\.probe\forms-results.json` | 表单测试 V1 详细结果（8 用例） |
| `D:\HYT\metadata_test\.probe\forms2-results.json` | 表单测试 V2 详细结果（4 用例） |
| `D:\HYT\metadata_test\.probe\forms3-results.json` | 表单测试 V3 详细结果（3 用例） |
| `D:\HYT\metadata_test\.probe\forms4-results.json` | 表单测试 V4 详细结果（4 用例） |
| `D:\HYT\metadata_test\.probe\forms-trace.zip` | 表单 V1 trace |
| `D:\HYT\metadata_test\.probe\forms2-trace.zip` | 表单 V2 trace |
| `D:\HYT\metadata_test\.probe\forms3-trace.zip` | 表单 V3 trace |
| `D:\HYT\metadata_test\.probe\forms4-trace.zip` | 表单 V4 trace |
| `D:\HYT\metadata_test\.probe\tc-XX-*.png` / `tcN-*.png` | 表单各用例截图 |
| `D:\HYT\metadata_test\.probe\probe-forms.mjs` ~ `probe-forms4.mjs` | 表单测试脚本源码 |
| `D:\HYT\metadata_test\HANDOVER.md` | 会话交接文档（环境/工具链/登录代码/功能清单） |
