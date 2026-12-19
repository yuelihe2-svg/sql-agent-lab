# SQL Agent Lab

SQL Agent Lab 是一个三角色、只读 SQLite 问答应用。LangGraph 组织 Selector（筛选表与字段）、Decomposer（分解问题并生成 SQL）、Refiner（根据执行与类型检查反馈修复 SQL），中文网页展示角色输出、工具调用、运行记录和独立评测结果。

三个角色按条件运行：完整 schema 能放进上下文时跳过 Selector；没有执行或类型错误时不调用执行修复 Refiner。语义复核是默认关闭的实验选项。SQL 可以执行不代表答案正确；BIRD 评分通过单独执行参考 SQL 比较完整结果集合，忽略顺序和重复行。

## 安装与离线检查

协作者先克隆仓库并进入项目目录，再创建自己的 Python 环境；不要复制他人的 `.venv` 或本机配置。前端离线检查还需要安装 Node.js。数据库和模型不随仓库提供；可以先运行下面的离线测试或无模型页面预览，再配置自己的 SQLite 数据源。

在项目根目录使用 Python 3.13：

```powershell
py -3.13 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements-lock.txt
.\.venv\Scripts\python.exe -m pip install -e . --no-deps
.\check-offline.ps1
```

测试使用临时 SQLite 数据库、保存的模型回复和模拟传输。测试网络防护仅允许连接测试自行创建的本地 HTTP 服务，不允许访问云端 API 或本地模型服务。回归测试通过不代表真实模型准确率提升。

脚本会运行工作区、用户页和观察台的 Node 检查，以及完整的 pytest 套件。已安装 Playwright 和 Edge 时，可另运行 `python tests/browser_workspace_smoke.py --channel msedge --python .venv/Scripts/python.exe`，在临时空库中走一次上传、澄清、查询、复制 SQL、下载 CSV 和刷新恢复。

## 导入 Word 和 PDF 参考资料

在当前数据源的「数据库介绍」选择「导入参考资料文件」。DOCX 使用 Word 标题样式定位章节，普通表格保留表号、行号与首行字段。点击 Word 引用可打开当前版本的提取文本并定位到对应段落或表格行。文本型 PDF 的引用打开保存的原件并指定物理页码。两种引用沿用数据源权限和文档版本检查。

PDF 导入需要本机 PATH 中的 Poppler `pdftotext`，可用 `pdftotext -v` 检查。单个文件上限为 5 MiB，PDF 最多 120 页，提取后的引用文本和位置合计沿用 24,000 字符的存储上限。扫描页与无文本页需要先 OCR 或移除；Word 合并单元格及嵌套表格需要先整理为普通表格。同名文件可通过再次上传更新版本。

## 网页

本机已配置路径时，在项目根目录运行 `./start-web.ps1`。该脚本读取被 Git 忽略的 `.local/web-config.json`；其他机器可复制 `web-config.example.json` 后填写自己的目录。

```powershell
.\.venv\Scripts\python.exe -m sql_agent_lab.macsql.live_ui --data-dir <BIRD目录> --metadata <字段说明JSON> --output-dir <仓库外的新运行目录> --port 8780
```

打开 `http://127.0.0.1:8780`。可通过 `--analysis-dir <分析目录>` 读取历史分析表，通过重复指定 `--recorded-batch <批次目录>` 读取历史模型输出与 trace。读取记录不会重新调用模型或评测。点击运行按钮会调用已配置的本地 Ollama；网页启动本身不调用模型。DeepSeek 的命令行运行器位于 `sql_agent_lab.macsql.run_deepseek`，只有主动运行该命令才会使用 API。

数据、数据库、模型权重、API Key 和实验记录保存在仓库外。`.local` 用于本机迁移证明与配置，已被 Git 忽略。API Key 通过环境变量提供，不写进源码。

首页 `/` 是用户数据问答页：选择数据源、输入问题、查看结果。默认简洁视图展示执行状态和结果表格，SQL 可折叠查看；右上角切换详细视图后展开 SQL、调用次数、Token 和阶段事件。切换视图或查看历史只读取已有结果，不发起推理或重新执行 SQL。视图偏好保存在当前浏览器，查询内容仍由后端保存；侧栏显示最近 20 条普通问答。结果只展示工具返回的预览，更多行会标注，空结果不会伪装成失败。

工作区 `/workspace/` 使用本地 SQLite 保存对话。在配置里填写 `workspace_db`，或启动时增加 `--workspace-db <仓库外的 SQLite 文件>`，即可按数据源建立对话、查看结果、停止查询和查看库简介。页面轮询运行状态。工作区默认使用同一对话、同一数据源的有界历史和数据库业务说明。无模型验收见[工作区说明](prototypes/workspace-ui/README.md)。

工作区最多读取前 32 轮，当前问题和候选摘录共用 4,800 个 UTF-8 字节的预算。每个角色按实际提示词、Schema、业务说明、输出预留和安全余量再次裁剪历史。当前问题优先保留，失败轮次省略 SQL。当前问题本身超出模型输入预算时返回错误。

对最近一轮成功的单表等值查询，可用“城市改为杭州，年份改为2023年”等追问同时替换已有条件。系统从该轮公开 SQL 重建查询状态，保留分组、排序等其余子句。遇到重复或缺失条件时先澄清。使用“另一个问题”或“换个话题”开始新话题。

在 `/observatory` 可以查看角色原始输出、工具调用、BIRD 评测与历史实验。首页的“开发者观察台”链接会携带当前运行 ID。`/analysis` 用于逐题分析。首页通过 `POST /api/start` 启动查询，通过 `POST /api/stop` 请求停止，并从轻量详情接口读取结果。首页启用 schema 检索，实验语义复核默认关闭。页面分别展示任务状态和正确性评测，Token 缺失时显示“未记录”。

结果表格上方的“结果说明”由前端 `basicAnswer(run)` 根据已有执行反馈生成，不调用模型或重新执行 SQL。明确完整的一行一列结果展示字段名和值；0、NULL、空字符串和没有返回行分别说明。多行结果说明行列数；截断或完整性未知的结果只描述预览，不把预览行数当作总数，也不根据自然语言或 SQL 文本推断业务含义。原有类型检查待复核时保留提醒。执行错误优先读取 SQLite 工具的 `feedback.message`，普通页面展示可操作的中文说明，详细视图保留原始错误。SQL 和表格始终作为核对依据。

代码阅读顺序为 `refresh()` → `renderRun()` → `basicAnswer()` → `renderBasicAnswer()`：轮询拿到状态与结果，纯函数判断结果形状，再通过 `textContent` 显示文字。这一层只负责展示，不改变任务状态、Agent 流程或评测分数。`test_user_ui.cjs` 覆盖零值、空值、空结果、截断、失败、类型提醒及 HTML 文本安全等边界。

无需模型的五种结果示例：`.\.venv\Scripts\python.exe -B tests/browser_lifecycle_fixture.py --standalone --answer-cases --root <仓库外的全新目录>`。打开打印的地址，从查询历史选择 `answer-scalar`、`answer-zero`、`answer-empty`、`answer-null` 或 `answer-failure` 对应的中文示例。它们由临时 SQLite 执行固定只读 SQL 后保存，查看示例不调用 Agent。失败示例故意引用不存在的字段；真实 Agent 有修复能力，不能保证用自然语言提出坏字段就一定得到失败结果。

无模型页面预览：`.\.venv\Scripts\python.exe -B tests/browser_lifecycle_fixture.py --standalone --showcase --root <仓库外的全新目录>`。这个测试夹具使用合成商店数据和固定 SQL 回复，并阻断所有出站连接。它只能验证界面和执行链路，不能验证自然语言理解能力。普通应用中的“开始查询”仍会调用真实本地模型。

### 工作区的个人记忆

在 `/workspace/` 左侧点数据库旁的 **⋯ → 我的记忆**。单人模式使用同一个本地身份。多人试用请启用账号登录，在独立浏览器配置文件中分别登录。个人设置保存在工作区 SQLite 中，升级到第 7 版时自动建表，业务库保持只读。

| 记忆 | 生效范围 | 修改和删除 |
| --- | --- | --- |
| 自动查询摘要 | 仅本对话、本话题。记录表名、首次与最近查询的字段或聚合、最近的年/城市/状态条件和次数 | 以最后成功执行的查询更新。在 SQL 详情的阶段记录里查看。发送“清空本次对话摘要”可停止沿用此前的条件与历史，历史消息仍可查看 |
| 金额小数位 | 同一账号、同一数据库的后续问答。识别金额列，预览保留 0 到 4 位，CSV 保留原值 | 选小数位并保存。选“原始精度”再保存可删除偏好。“保留三位小数”只改变本轮 |
| 个人口径纠错 | 同一账号、同一数据库，跨对话。显式保存术语和单行业务含义，问题包含该术语时匹配 | 点“编辑”更新说明。要改名请删除后重新添加。删除时清空当前条目的术语和说明，保留用于恢复核对的记录 |

例如把“有效订单”保存为“只统计已付款且未退款的订单”。新建对话问“有效订单是什么意思？”可核对定义，再问“查看2024年上海有效订单总金额”和“那杭州呢？”。工作区按当前账号和数据库读取口径。文档问答仍以资料为依据。不要在业务说明中保存密钥或个人敏感信息。

**配置数据源共享的业务指标**

上传数据库后点击「核对业务指标」，已有数据库从「数据库介绍 → 配置业务指标」进入。通过表单核对字段用途、单位、关联关系、筛选条件和扣减方式。输入年份和维度值后点击「预览结果」，核对无误再点击「确认并保存」。预览不写入配置。保存后可用“统计2024年上海净收入”“那杭州呢？”“年份改为2023年”验证连续追问。维护侧和普通账号的权限沿用现有规则。具体操作和支持范围见[业务语义层](docs/architecture/business-semantics.md)。

**个人口径怎样校验**

- 在 `orders` 表中，系统可以核对已付款、待付款、未付款、已退款和未退款等常用条件。只有字段和实际取值能唯一对应时才采用中文映射。例如 `status='paid'` 且 `is_refunded=0`。若退款只记录在另一张表里，系统会要求补充口径。
- 其他表和编码可以保存明确的等值条件，例如 `ledger.payment_code=1 且 ledger.refund_flag=0`。支持最多六个条件，用“且”或 `AND` 连接。建议写全表名、列名，用单引号包住字符串。只接受受限的文字或非负整数，不要把完整 SQL 填入个人口径。
- 工作区在执行前检查简单单表查询的 SQL 语法树，已有条件保持不变，仅补全缺失的筛选条件，再走原有的只读检查。已补全的字段会在结果旁显示。遇到冲突、重复条件、OR、子查询、不支持的联表或无法完整解析的定义，会要求澄清，不展示未经核对的查询结果。

**订单、明细和退款怎样统计**

工作区支持按订单编号核对部分联表统计。要求 `orders` 有单列主键 `id` 或 `order_id`，参与的 `order_items` 和 `refunds` 通过 `order_id` 声明指向订单的外键。个人口径只作用于订单筛选。结果中的统计口径会说明计数或扣减方式。

- 销售额按每笔订单计一次，同金额的不同订单均保留。按商品分类计数时，在每个分类内按订单编号去重。按分类统计销售额时，需说明是用明细金额，还是要分摊订单金额。当前支持明细金额汇总。
- 问“统计2024年上海全部订单的净销售额，只扣成功退款”，再问“那杭州呢？”和“年份改为2023年”。按订单年份和城市选取订单，每笔成功退款都计入所属订单的退款总额，再从该订单金额扣除。没有成功退款的订单也会保留。
- 退款表需要单列主键、可确认的成功状态以及非负数值金额。金额字段须使用相同单位。按退款发生日期统计、跨分类分摊、关联键不清或状态有歧义时先澄清。支持的问法和数据结构见[中文验收用例](docs/chinese-acceptance.md#订单明细和退款)。
- 校验范围是匹配到的个人筛选条件。列名和取值仍需用户核实，筛选通过不代表聚合、去重、关联关系或整份答案都正确。

每个账号在每个数据库最多保存 100 条有效设置。重复术语、旧版本编辑和删除会被拒绝，请重新打开核对。多个口径同时命中，或与已识别的固定指标重叠时先澄清。可用“本次按……”明确临时口径。个人设置只在工作区对话上下文开启时使用，关闭后不会读取或生成个人记忆。

摘要只覆盖可安全概括的简单单表查询，跳过复杂联表、不支持的条件和失败轮次。连续三次可摘要查询后，后续模型请求在可用空间内附带摘要，优先保留最近的 SQL。摘要作为不可信历史并计入摘录预算。编辑或删除纠错后，后续追问会截断相关旧版本历史。校验和返回结果前会检查口径版本，如有变化则要求重述问题。已产生的对话、运行记录和备份不会被改写。恢复旧备份时用 `--deletions-from` 合并同一工作区较新的删除记录，见下文。

离线回归见 [个人记忆测试](tests/test_personal_memory.py) 和 [口径校验测试](tests/test_memory_checks.py)。测试通过本地 HTTP 使用脚本模型和真实 SQLite，覆盖两个账号共享同一库、两个库使用同一术语、覆盖偏好、重置、过期编辑、冲突澄清和旧备份恢复，并核对实际执行的 SQL 和返回值。

### 一次问题怎样传到本地模型

1. `user_ui.html` 的 `startQuery()` 读取数据源 ID 和问题，通过 `fetch` 发送 `POST /api/start`。浏览器不提交数据库路径或参考 SQL。
2. `live_ui.py` 的 `Handler.do_POST()` 解析 JSON，交给 `Observatory.start()` 验证数据源与问题，构造 `Question('custom', db_id, question)`，保存任务并启动后台线程，立即返回运行 ID。
3. 后台 `work()` 管理任务生命周期，`_work()` 按 ID 找到 SQLite 文件，组装只读工具、上下文配置及 `LocalOllamaModel`，调用 `ReferenceMacSQLAgent.run(question)`。
4. Agent 读取 schema，按既有条件执行角色节点；`reference_baseline.py` 组织角色提示词，`run_local.py` 的适配器向本机 `127.0.0.1:11434/api/chat` 发送请求。网页当前固定使用已下载的 `qwen3:4b-instruct`、16,384 上下文、8 个 CPU 线程、禁用 GPU offload 和 thinking；适配器检查本地 GGUF，拒绝远程模型，不下载模型或回退到云端。
5. 模型返回文本，Agent 提取 SQL，由 Python 的 SQLite 工具检查和执行；模型不持有数据库连接。连接使用 `mode=ro`、`query_only` 和原有 SQL 限制。输出经过既有执行与类型检查，必要时才调用修复节点。
6. 后端保存工作流最终选中的 SQL 及其执行反馈。首页通过 `/api/user/runs` 读取最近 20 条普通问答，通过 `/api/user/run?id=...` 读取展示字段、Token 汇总及最近 100 个阶段事件。任务结束后页面停止重复请求该条详情。开发者观察台仍从 `/api/run` 读取完整记录。

真实接入使用正常的 `start-web.ps1` 或模块启动命令，不使用浏览器测试夹具。先确认 Ollama 已运行且已有指定模型；启动网页本身不推理，点击“开始查询”才开始。第一次加载模型和处理 schema 可能耗时。普通问答没有参考答案，不会触发 BIRD 评分；一次简单查询成功只能证明该次链路与结果，不能代表通用准确率。

## 独立 SQLite 接入与可选 BIRD 评测

数据库问答不要求 BIRD 文件。将 `sources.example.json` 复制到本机数据目录或被忽略的 `.local/` 中，填写已有 SQLite 文件路径：

```json
{"sources": [{"id": "shop", "name": "商店数据", "kind": "sqlite", "path": "D:/sql-agent-data/shop.sqlite"}]}
```

`id` 是稳定且唯一的标识，使用英文字母、数字、下划线或连字符；`name` 是页面名称，省略时使用 ID。相对路径以这份配置文件所在目录为基准。接入时只读检查文件和 schema，不复制、建表或修改数据库，也不调用模型。手工配置在服务启动时加载。启用工作区后，也可在左栏上传 SQLite 文件立即登记新数据源。

```powershell
.\.venv\Scripts\python.exe -B -m sql_agent_lab.macsql.live_ui --sources D:/sql-agent-data/sources.json --output-dir D:/sql-agent-lab-runs/standalone --port 8781
```

这个命令用于启动服务，启动前请确认端口未被占用。打开网页后选择“数据库问答”和数据源，输入问题。点击运行仍会调用本地真实模型；离线验收请使用下面的测试夹具。没有参考答案时不启动评测器，`score` 为 `null`，页面显示“未评测（无参考答案）”。执行成功不能证明语义正确。结果表格是执行工具返回的预览，受原有行数限制。

需要题库时额外传 `--data-dir <BIRD目录>`，在 `/observatory` 选择“BIRD 题库评测”。也可只传旧的 `--data-dir`，原配置继续可用。BIRD 适配器注册自己的数据库、加载题目和参考答案，并保留原有注释文件及数据库哈希校验。独立数据源与 BIRD 的 ID 冲突会报错，不会静默覆盖。BIRD 数据源也能接受普通问题，但普通问题不评分。字段说明仍可用 `--metadata` 传入，按数据库 ID 匹配；没有字段说明也可读取数据库自身的表、列和外键。

`start-web.ps1` 的配置新增可选 `sources`（数据源配置文件路径），`data_dir` 变为可选。现有 `.local/web-config.json` 不会被自动改写。

| 接口 | 输入或输出 | 责任 |
| --- | --- | --- |
| `GET /api/catalog` | `sources: [{id, name, kind, read_only}]`、`benchmark_available`、`questions` | 前端展示数据源与可用模式，不返回路径或参考 SQL；保留旧 `databases` ID 数组 |
| `POST /api/start` 普通问答 | `{"db_id":"shop","question":"有多少条记录？"}` | 只允许已注册 ID，构造普通问题，不执行参考 SQL |
| `POST /api/start` BIRD 评测 | `{"question_id":"1"}` | 从服务端题库取问题与参考答案；未启用 BIRD 时拒绝 |
| `GET /api/runs`、`GET /api/run?id=...` | 原有任务状态、事件、SQL、结果预览 | 继续复用任务生命周期管理 |
| `GET /api/user/runs`、`GET /api/user/run?id=...` | 普通问答历史、任务摘要和结果预览 | 首页使用，省去模型原文、工具输入和评测证据 |

两类启动请求继续支持原有 `retrieval`、`semantic_review` 选项。为兼容旧页面，以是否提供 `question_id` 区分模式；提供题号时由服务端确定问题内容和数据库。若同时提供 `db_id`，它必须与题目所属数据库一致。参考 SQL 不进入 `Question` 或模型上下文。

阅读顺序：`data_sources.py` 管理 SQLite 绑定，`bird_benchmark.py` 管理可选评测输入，`live_ui.py` 在应用边界组装二者，`live_ui.html` 的 `configureSources()` 根据目录接口更新选择框。Agent 编排、角色行为、只读执行工具和评分算法没有改变。这一步仍是单机应用接入，不代表已经支持任意数据库或生产环境的权限与并发隔离。

无模型浏览器验收：运行 `.\.venv\Scripts\python.exe -B tests/browser_lifecycle_fixture.py --standalone --root <仓库外的全新临时目录>`，打开打印出的随机端口。该模式不创建 BIRD 文件，注册两份合成 SQLite，选择不同数据源会分别返回 42 和 99；Agent 已替换且所有出站连接被阻断。创建该目录中的 `shutdown` 文件可退出测试服务。`tests/test_data_sources.py` 检查同一 HTTP/执行链路、失败边界和 BIRD 兼容性；`test_source_ui.cjs` 检查模式切换。

## 本地多人账号与删除对话

默认工作区继续使用本地单用户模式。在左侧选择“管理对话”，勾选要删除的对话，再选择“删除选中”。可以跨数据源选择。批量删除会先核对每一项，存在无权访问或仍在运行、排队的对话时，整批不会删除。删除后对话及其结果从应用隐藏，磁盘记录和已有备份仍按保留策略保存。

显式传入 `--accounts-config` 启用本地多人模式。账号配置是仓库外的 JSON 数组，每行对象使用固定 UUID `id`、显示名 `name`、高熵访问令牌的 SHA-256 十六进制摘要 `token_sha256`，以及允许使用的数据源 ID 数组 `sources`。保持 UUID 不变可保留归属。账号登录后只能使用获授权的数据源、查看和删除自己的对话。普通账号可以查看口径，上传数据库、修改知识、观察台和全局运行接口留在维护侧。审计保存在工作区的 `audit_event`，包含查询提交、数据源访问、拒绝及删除记录。有效会话最长 8 小时，服务重启后需要重新登录。

下面在 PowerShell 7 生成两份随机令牌及配置。将 `shop`、`archive` 改成实际数据源 ID。配置目录须在仓库外。

```powershell
function New-StudioAccount($Name, $Sources) {
  $token = [Convert]::ToHexString([Security.Cryptography.RandomNumberGenerator]::GetBytes(32))
  $hash = [Security.Cryptography.SHA256]::HashData([Text.Encoding]::UTF8.GetBytes($token))
  @{ token = $token; config = @{ id = [guid]::NewGuid().ToString(); name = $Name
      token_sha256 = [Convert]::ToHexString($hash).ToLowerInvariant(); sources = @($Sources) } }
}
$alice = New-StudioAccount 'Alice' @('shop')
$bob = New-StudioAccount 'Bob' @('archive')
@($alice.config, $bob.config) | ConvertTo-Json -Depth 4 | Set-Content D:/sql-agent-data/accounts.json -Encoding utf8
Set-Clipboard -Value $alice.token
.\.venv\Scripts\python.exe -m sql_agent_lab.macsql.live_ui --sources D:/sql-agent-data/sources.json --output-dir D:/sql-agent-data/team-runs --workspace-db D:/sql-agent-data/team.sqlite --accounts-config D:/sql-agent-data/accounts.json --port 8785
```

打开 `http://127.0.0.1:8785/workspace/`，粘贴令牌登录。在另一浏览器配置文件或退出后用 Bob 的令牌复测。令牌应通过受控渠道交给对应成员，避免写入项目或聊天记录。多人库后续启动或恢复都要显式提供账号配置，避免误切回无登录模式。该模式仍绑定本机回环地址，面向本地验收。团队远程部署还需接入组织身份认证和 HTTPS。

## 私有 HTTPS 网关与组织登录

组织模式使用 `--org-config`，与本地测试令牌模式互斥。Studio 继续监听
`127.0.0.1`。前置的组织登录网关负责完成 OIDC、终止 TLS 和维护浏览器会话。
这一模式的服务端授权通过离线 HTTPS 代理验收，实际组织身份服务的连接需要在私有环境另行验证。

**网关接入约定**

- 只向获邀成员开放 HTTPS 地址。网关必须先验证组织会话（包括发行方、客户端和回调状态），使用已验证的 OIDC `sub` 作为身份。应用通过配置将该身份绑定到固定的 Studio UUID。
- 对转发至 Studio 的请求，由网关覆盖以下四个请求头，丢弃浏览器提供的同名头。转发的 `Host` 固定为实际本机监听地址 `127.0.0.1:端口`。写请求保留浏览器的 `Origin`，Studio 会要求它严格匹配配置中的 HTTPS 地址。

  | 请求头 | 网关设置 |
  |---|---|
  | `X-SQL-Studio-Gateway-Key` | 服务端共享随机密钥，与 Studio 环境变量相同 |
  | `X-SQL-Studio-Issuer` | 已验证的 OIDC issuer |
  | `X-SQL-Studio-Subject` | 已验证的 OIDC subject |
  | `X-Forwarded-Proto` | `https` |

- 网关处理 `/auth/logout`。退出时应撤销网关会话、清除浏览器会话 Cookie，再回到组织登录入口。应用不会签发第二份会话。网关应采用 Secure、HttpOnly Cookie，并避免记录或返回共享密钥。
- 只让网关连接本机后端。网关保护整个站点及接口，团队成员通过 HTTPS 入口访问。
  将真实发行方、回调、证书和入站白名单配置到私有环境后，再用两位真实账号复验。

将以下结构保存为仓库外的 `org.json`。每个账号一条记录，换成实际的 UUID、subject 和数据源 ID。共享密钥通过受控方式分别配置到网关与 Studio 的 `SQL_STUDIO_GATEWAY_KEY` 环境变量，使用至少 32 个随机 URL 安全字符。

```json
{
  "origin": "https://studio.example.internal",
  "issuer": "https://login.example.internal",
  "accounts": [
    {
      "id": "2aae8387-5e46-4ee4-9420-071eb2405787",
      "subject": "verified-opaque-subject",
      "name": "Alice",
      "sources": ["shop"]
    }
  ]
}
```

```powershell
.\.venv\Scripts\python.exe -m sql_agent_lab.macsql.live_ui --sources D:/sql-agent-data/sources.json --output-dir D:/sql-agent-data/org-runs --workspace-db D:/sql-agent-data/org.sqlite --org-config D:/sql-agent-data/org.json --port 8786
```

**撤权与恢复：** 原子替换 `org.json`，从账号的 `sources` 移除数据源，或从 `accounts` 删除账号。保留的网关会话在后续请求上也会失去对应访问权，已保存的对话链接同样失效。排队任务在实际执行前再次核对授权。已开始的任务可能完成，撤权后无法通过应用再读取结果。后端绑定记录禁止把同一个 UUID 改配给另一个组织身份。该模式的工作区在重启和备份恢复后仍需使用 `--org-config`。变更 issuer、HTTPS 地址或共享密钥时重启服务。

**离线验收：** `tests/test_organization_gateway.py` 使用 OpenSSL 生成临时本地证书，通过真实 TLS 代理运行两个合成账号，覆盖登录、退出、撤权、旧链接以及禁止绕过网关。测试不接入实际 OIDC 服务。未安装 OpenSSL 的环境会跳过这条 TLS 测试。

## 本地工作区备份与恢复

先关闭使用该工作区的服务，备份期间避免修改业务库、工作区和运行目录。下面以三个仓库外路径为例，备份和恢复目的目录都必须是新目录。

```powershell
.\.venv\Scripts\python.exe -m sql_agent_lab.workspace.backup create --workspace-db D:/sql-agent-data/workspace.sqlite --output-dir D:/sql-agent-data/runs --sources D:/sql-agent-data/sources.json --to D:/sql-agent-backups/snapshot
.\.venv\Scripts\python.exe -m sql_agent_lab.workspace.backup verify --backup D:/sql-agent-backups/snapshot
.\.venv\Scripts\python.exe -m sql_agent_lab.workspace.backup restore --backup D:/sql-agent-backups/snapshot --to D:/sql-agent-data/restored
.\.venv\Scripts\python.exe -m sql_agent_lab.macsql.live_ui --workspace-db D:/sql-agent-data/restored/workspace.sqlite --sources D:/sql-agent-data/restored/sources.json --output-dir D:/sql-agent-data/restored/runs --port 8785
```

从 `http://127.0.0.1:8785/workspace/` 抽查原有对话、已保存结果、已上传数据源和指标口径。只有网页上传的数据源时，创建备份可省略 `--sources`。备份以 SQLite 快照保存工作区和业务库（包括已提交的 WAL 数据），复制已登记的知识文档与本地运行记录，并为文件生成 SHA-256 校验清单。备份目录可整体搬到其他位置，恢复会生成相对路径的数据源配置。它包含业务数据和问题记录，应按原数据的访问权限保管。

**删除状态与回滚：** 删除后制作的备份会保留删除状态。恢复早于删除的快照时，如果仍有同一工作区较新的元数据 SQLite，可以给恢复命令加上 `--deletions-from D:/sql-agent-data/workspace.sqlite`，先把后续删除并入恢复副本，再启动服务。如果较新的删除记录已经丢失，旧快照无法推断这些删除，不应直接用它开放给用户。

这是停服后执行的独立 SQLite 工作区备份。外部观察台归档、BIRD 数据目录和模型文件由各自的备份流程管理。恢复后的已完成结果可查看，旧执行中或等待中的任务不自动发起。正常服务重启仍按下一节的规则恢复等待任务。

## 任务生命周期：前后端如何连接

当前网页服务是单进程、单执行槽，普通查询按提交顺序排队，默认可等待 8 个任务。同一输出目录应只由一个服务写入。可用 `--queue-limit` 和 `--run-timeout` 配置队列上限及执行预算，默认 600 秒，不含等待时间。

一次运行保存四类文件：`manifest.json` 是启动配置，`task.json` 是应用任务状态，`trace.jsonl` 是逐步事件，`result.json` 是 SQL 执行与评测结果。基准题还会保存独立评测证据。任务完成不代表答案正确，例如 `task.state = completed` 可以同时对应 `result.score = 0`；`needs_review` 也属于已结束的任务，具体检查问题仍保留在结果中。

| 任务状态 | 页面含义 |
| --- | --- |
| `queued` | 尚未启动，可以立即取消 |
| `running` | 后台线程正在处理 |
| `stopping` | 已请求停止，等待当前操作返回 |
| `completed` | 任务正常结束；检查与评分另看结果 |
| `failed` | 执行、评测或保存过程失败，查看结束原因 |
| `stopped` | 已在协作停止检查点结束 |
| `interrupted` | 新版本地任务遗留未完成状态，当前服务没有对应工作线程 |
| `unknown` | 旧记录缺少可确定的任务状态 |

按以下顺序阅读代码，就能追踪一次网页操作：

1. `live_ui.html` 的运行按钮通过 `fetch` 发送 `POST /api/start`。
2. `live_ui.py` 的 `Handler.do_POST()` 把请求交给 `Observatory.start()`，它保存任务并返回运行 ID，有执行槽时按顺序启动后台线程。HTTP 请求不需要等模型完成。
3. 后台 `work()` 管理任务的开始与结束，`_work()` 保留原有模型、SQL 和评测执行过程。`_observe_stage()` 只观察既有事件，更新页面阶段，不改变 LangGraph 路由。
4. 网页每秒调用 `GET /api/runs` 和 `GET /api/run?id=...`。两个接口都返回 `task`，包含 `state`、`stage`、`started_at`、`updated_at`、`ended_at`、`stop_requested_at` 和 `error`。前端 `renderTask()` 把状态翻译成中文并更新按钮。
5. 停止按钮发送 `POST /api/stop`，请求体为 `{"id":"运行 ID"}`。`request_stop()` 先核对 ID，再记录停止请求并设置线程事件。重复停止不会重置请求时间，旧 ID 不会停止新任务。等待任务可立即取消。运行任务协作停止，已发出的本机模型请求通常要等返回或请求超时。SQL 使用取消检查和执行时限。执行预算用单调时钟检查，HTTP 请求使用剩余预算设置 I/O 超时；系统不会强制杀掉 Ollama 进程。超时结果不会作为答案发布。

`task_lifecycle.py` 中的 `change_task()` 限制状态变化，防止已完成的任务重新变成运行中。`Lock` 协调 HTTP 线程与后台线程；保存时先写临时文件再替换正式文件，避免接口读到半份 JSON。这个线程锁只在一个服务进程内有效。

重启时，用同一输出目录与工作区库启动，未开始的普通查询会恢复排队。已开始且没有最终结果的任务显示 `interrupted`，保留原文件。已取消的任务与基准题不自动执行。如果最终结果已保存、任务状态还没来得及保存，则根据结果恢复展示状态。旧记录缺少 `task.json` 时只做兼容展示。状态文件保存失败时，当前服务会展示内存中的状态及保存错误；这不等于数据已经成功持久化。

队列回归位于 `tests/test_service_queue.py`，覆盖 FIFO、容量、取消、超时、恢复和消息去重。离线交互可运行 `.\.venv\Scripts\python.exe -B tests/browser_lifecycle_fixture.py --queue-demo --port 8784 --root <仓库外目录>`，打开 `http://127.0.0.1:8784/workspace/`。在“离线数据 42”发送“离线慢任务”可占用执行槽，其他问题用固定只读 SQL 返回 42（“离线数据 99”返回 99）。慢任务执行预算为 30 秒。离线学习入口为 `tests/test_task_lifecycle.py`：用临时 SQLite 数据库和模拟 Agent，通过真实的本地 HTTP 接口验证运行、停止和查询。`test_task_ui.cjs` 检查真实页面函数的状态、按钮、计时和轮询行为。二者都不连接真实模型。

`test_task_races.cjs` 专门控制请求返回顺序，检查旧轮询不能覆盖已接受的停止操作。前端用操作版本号丢弃过期响应；状态文件保存成功时也会清除之前的保存失败提示。

手动浏览器验收可运行 `.\.venv\Scripts\python.exe -B tests/browser_lifecycle_fixture.py --root <仓库外的全新临时目录>`，打开它打印的随机端口地址。这个测试服务器使用模拟 Agent 和合成数据库，并阻断所有出站连接，不使用本机研究数据或 8780 服务。题目 2/3/4 分别模拟正常完成、答案错误和异常；题目 5 等待目录中的 `release` 文件，方便观察“运行中”和“停止中”。创建 `shutdown` 文件会让该测试服务器自行退出；移走该标记后，用同一目录重新启动可检查中断恢复。测试夹具不作为应用运行入口。

## 代码入口

- `src/sql_agent_lab/macsql/reference_core.py`：LangGraph、模型接口、状态与调用记账。
- `reference_baseline.py`：三个角色的提示词与工作流行为。
- `tools.py`：schema 检索、取值查询、SQL 编译与只读执行。
- `live_ui.py`、`live_ui.html`、`analysis.html`：本地服务与中文网页。
- `task_lifecycle.py`：应用任务状态与只读恢复展示；独立于 Agent 工作流状态。
- `tests/`、模块内 `test_*.py` 和 `fixtures/`：离线回归测试。

运行不依赖 AgentOpt。`make_agent_class(config)` 保留 `__init__(models)` / `run(input_data)` 接口，便于后续通过适配器接入模型组合搜索。当前项目不包含 AgentOpt 优化器与实时 Pareto 界面。

本实现参考 MAC-SQL 的角色设计，不是作者仓库的逐字复刻，也不宣称复现论文分数。来源与许可说明见 `NOTICE.md`。

## 开发约定

`main` 保存已验证的版本。每次开发从最新的 `main` 新建功能分支，小步提交，通过 Pull Request 说明问题、改动和离线验证结果，再审查合并。工程改造与 Agent 行为修改分开提交，便于追踪结果变化。

每位开发者使用自己的 `.local/` 配置和仓库外运行目录。不要提交密钥、真实数据库、模型权重或运行日志；固定的 `fixtures/` 是离线测试输入，使用范围见 `NOTICE.md`。运行普通测试不需要模型；真实模型验证和 BIRD 批量评测应单独约定。

工作区对话现在默认参考业务说明和当前对话上下文，不再显示面向用户的开关。底层 API 仍允许显式关闭以便离线对照；单次问答路径保持原默认行为。历史仍按对话与数据源隔离并受字节预算约束。

工作区会对缺少前文的部分中文追问先请求补充完整条件，不调用模型生成猜测 SQL。此检查仅覆盖明确的无前文指代，并非通用歧义识别。结果页区分无记录、空值和截断结果；这些检查不证明 SQL 的业务语义正确。

工作区的 SQL 详情支持复制语句。结果表格可下载为带 UTF-8 BOM 的 CSV，按钮和文件名会标明完整结果或预览。下载使用页面已有的行列。CSV 将空值写为 `NULL`，保留空字符串，并给可能被表格软件解释为公式的文本添加单引号。超出浏览器安全整数范围的数值以十进制文本传输，导入表格软件时可将标识符列设为文本。

查询中的停止请求会在 SQLite 进度回调处中断正在执行的语句。已经发给 Ollama 的非流式请求仍需等待返回。普通已注册库按只读模式执行查询，运行记录中的 `database_unchanged` 为 `null`。BIRD 数据源继续执行原有的固定版本校验。

工作区左侧“添加数据库”支持上传不超过20 MB的完整、未加密 SQLite 文件，同时填写名称及可选业务说明。文件与持久注册表保存于运行输出目录；重启时必须使用同一输出目录。业务说明保存在工作区知识存储中。“描述一下这个数据库”“数据库有哪些表”等明确请求直接读取结构回答，不调用模型生成查询；业务定义类问题返回已保存说明供核对，未配置说明时明确提示。此意图识别为有限规则，并非通用自然语言分类器。缺少前文的追问澄清后，紧接着的补充会与原问题一起送入查询流程；它不保证自动补齐所有业务条件。

## 协作开发

克隆 https://github.com/yuelihe2-svg/sql-agent-lab ，当前集成分支为 `main`，`docs/architecture-v1` 的产品功能已合入。先阅读 `AGENTS.md`、本 README 和 `docs/chinese-acceptance.md`，再从最新 `main` 建立自己的功能分支，通过 Pull Request 协作。不要提交数据库、模型、密钥、`.local/` 或运行记录。数据库与模型需每位协作者自行配置。

离线检查不需要模型。启动空工作区可使用：

```powershell
.\.venv\Scripts\python.exe -m sql_agent_lab.macsql.live_ui --workspace-db D:/sql-agent-data/workspace.sqlite --output-dir D:/sql-agent-data/runs --port 8782
```

打开 http://127.0.0.1:8782/workspace/ 后添加 SQLite 文件。本地推理使用 Ollama 的 `qwen3:4b-instruct`；启动网页本身不调用模型。当前定位为本机单用户开发版本，中文意图和追问识别仍有规则边界，不代表通用业务语义可靠性。

新协作者可先用 Windows PowerShell、Git 和 Python 3.13 启动空工作区：

```powershell
git clone https://github.com/yuelihe2-svg/sql-agent-lab.git
cd sql-agent-lab
py -3.13 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements-lock.txt
.\.venv\Scripts\python.exe -m pip install -e . --no-deps
New-Item -ItemType Directory -Force ../sql-agent-local | Out-Null
.\.venv\Scripts\python.exe -m sql_agent_lab.macsql.live_ui --workspace-db ../sql-agent-local/workspace.sqlite --output-dir ../sql-agent-local/runs --port 8782
```

打开终端给出的工作区地址，上传 SQLite 后可查看表结构、维护业务说明和浏览历史。需要让模型生成 SQL 时，启动本机 Ollama 服务，并执行 `ollama pull qwen3:4b-instruct` 安装模型。网页推理连接本机 `127.0.0.1:11434`。

开始开发：`git switch -c feat/your-feature`，完成后推送自己的分支并提交目标为 `main` 的 PR。直接推送需要仓库管理员邀请 GitHub 账号；仓库链接本身不授予写权限。

## PR 自动检查

`.github/workflows/offline-checks.yml` 在面向 main 的 PR、main 推送和手动触发时运行 Windows / Python 3.13 / Node 22 检查。检查名称为 `Python and Node offline tests`，执行6组 Node 测试与完整 pytest，不下载模型、不调用 Ollama、不运行 benchmark 命令。安装锁定依赖需要包仓库网络；Python 测试由 conftest.py 阻断非测试服务器连接。工作流只有仓库只读权限，不使用仓库密钥。

本地使用 `./check-offline.ps1` 复现；可用 `-Python` 指定解释器，`-BaseTemp` 指定仓库外尚不存在的临时目录。分支保护应在远程检查成功后，将上述检查名称配置为必需检查；仅有工作流文件不会阻止直接推送 main。
