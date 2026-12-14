# DeepInsight V1.0

DeepInsight 是一个本地单用户深度研究工作台，基于 LangGraph 和 FastAPI 实现。它能并行检索公开网页和个人文档，按证据缺口补查，并生成可以点击引用核对原文的报告。关闭页面后任务仍可执行。

[系统架构](docs/architecture.md) · [评测报告](evaluations/REPORT.md) · [评测脚本](benchmark.py)

## 快速开始

安装 Python 3.12 或 3.13，启动 Docker Desktop 的 Linux 容器引擎，并在本机环境中配置百炼环境变量 `DASHSCOPE_API_KEY`。

```powershell
git clone https://github.com/lzx6133-cloud-all/deep-insight.git
Set-Location deep-insight
.\Start-DeepInsight.cmd
```

首次启动会安装依赖、准备数据库和 Redis、拉取分析镜像并启动 API 与 Worker。保留启动窗口，在浏览器中访问 [工作台](http://127.0.0.1:8771/)。使用 `python start.py --no-browser` 可以跳过自动打开浏览器。

**数据与费用**　研究、文档向量化与精排会调用云端服务，可能产生费用。请勿上传敏感资料。服务仅供本机使用。

运行概览默认使用本机事件。可选配置 `LANGFUSE_PUBLIC_KEY`、`LANGFUSE_SECRET_KEY` 和 `LANGFUSE_BASE_URL` 启用模型调用追踪。密钥请通过环境变量提供。

## Windows PowerShell 启动

如需手动启动，请在 **API 和 Worker 两个终端** 配置中国内地百炼 DASHSCOPE_API_KEY，需可调用 qwen-plus、联网搜索、text-embedding-v4 和 gte-rerank-v2。以下命令在仓库根目录下运行。

首次准备环境与启动存储服务：

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe init_local.py
docker compose up -d knowledge redis
docker pull python:3.13-alpine
```

init_local.py 在 .env 写入随机数据库与 Redis 本地口令。保留该文件并避免提交。端口仅绑定 127.0.0.1，PostgreSQL + pgvector 使用 55433，Redis 使用 56379 的 DB 1。已有数据卷时不要重新生成口令。后续启动只需 docker compose up -d knowledge redis 并启动以下两个进程。

终端一运行 Worker，Windows 使用 solo，每个进程一次执行一份研究，任务内部仍可并行检索。

```powershell
.\.venv\Scripts\python.exe -m celery -A jobs:queue worker --pool=solo --loglevel=WARNING --without-gossip --without-mingle -n deep10@local
```

终端二运行 API 和队列投递循环。

```powershell
.\.venv\Scripts\python.exe -m uvicorn app:app --host 127.0.0.1 --port 8771
```

打开 http://127.0.0.1:8771 。不要重复启动同一端口。Ctrl+C 结束前台进程，docker compose stop 停止容器并保留数据。用 .\.venv\Scripts\python.exe import_runs.py 导入 runs 目录的旧报告，按文件 UUID 去重，不修改原文件。旧报告无完整执行日志。

## V0.6 数据分析与导出

- 安装依赖后执行 docker pull python:3.13-alpine。V0.6 沿用 V0.5 数据库和 Redis 队列，升级时停止旧版 Worker，避免旧版领取新任务。API 和 Worker 均需能访问 Docker。中文图表及 PDF 默认使用 Windows 的 C:/Windows/Fonts/msyh.ttc，可以设置 DI_FONT 指向可用的中文 TrueType 字体。
- 每个新完成的后台研究按实际引用的来源编号去重并统计。报告中展开「数据分析与图表」查看，也可为旧报告补生成。图表反映引用数量，不衡量来源可信度。分析服务不可用时保留正文。
- 附加 CSV 仅支持 UTF-8（含 BOM）、逗号分隔、有表头的两列，第一列为分组，第二列为数值。最多 512 KB、2000 行、20 组。可求和或计算算术平均，结果保留最多六位小数。例子如下。

```csv
示例地区,演示数值
华北,12.4
华北,0.6
华南,-7
```

- MCP 客户端通过 stdio 启动项目自带的 analysis_server.py，按会话发现工具和输入 Schema。ToolRegistry 校验参数，调用本地汇总工具及 MCP 分组统计工具。Docker 只运行 sandbox_stats.py 固定程序，使用标准输入传值，无网络、无宿主目录挂载，文件系统只读，非 root，限制 CPU、内存、进程数。未提供任意 Python 运行接口。CSV 不发往模型，数据库只保存最近一次分组结果，不保存原始 CSV。附加统计不参与正文核验。
- POST /analysis/{任务编号}/sources 生成来源分布。POST /analysis/{任务编号}/sum 或 mean 上传 multipart 的 file 字段。GET /exports/{任务编号}/docx 或 pdf 下载带图表的文件，analysis 或 csv 返回对应 PNG。Markdown 保留数据文本。图表以报告中的最新结果为准。
- Worker 可分别设置 DI_MODEL_GENERAL（规划、审核等）、DI_MODEL_SEARCH（联网检索）、DI_MODEL_WRITER（写作与复核）。三个主路由默认 qwen-plus。收到 429、5xx 或网络错误时改用 DI_MODEL_FALLBACK（默认 qwen-turbo）重试一次，仍受调用次数和 Token 预算约束。备用模型需要支持对应能力。模型配置沿用百炼的同一个密钥，价格估算没有区分不同模型。鉴权和参数错误不会自动切换。
- 运行测试前设置 $env:DI_TEST_DOCKER="1" 可执行真实 MCP 和 Docker 沙箱联调。
## V0.5 知识库与记忆

- 本机独立的 knowledge 服务与 V0.4 的数据库分开。旧版本用户如需导入历史，可同时启动 postgres 服务（55432），运行 .\.venv\Scripts\python.exe migrate_v04.py。只复制已完成的任务及事件，按任务编号去重，不修改旧库。
- 点击「知识库」上传可提取文字的 PDF（最多 100 页）或 Word DOCX（含表格）。单个文件最多 10 MB、160 个片段，不支持扫描件 OCR、加密文件和旧式 DOC。以原始内容 SHA-256 去重，库中保存文本、文档位置和 1024 维向量，不保存原文件。上传时提取的文字会发往百炼，不要上传敏感内容。
- 默认仅搜索网页。仅知识库模式跳过互联网检索，但问题和相关片段仍送往云端向量、精排和生成服务。联合模式可能将文档相关信息用于网络补查。三个模式共用模型核验流程。文档删除仅影响未来检索，不清除历史事件、已保存报告和快照。
- 搜索采用 BM25 和 pgvector 余弦距离两路各取前 20，RRF 常数为 60，融合前 12 条交给精排，最多保留 5 条。精排不可用时降级为融合排序。当前全库计算适用于本地小型库，联合模式分别为两类来源分配上下文。模型调用统计只计入研究生成与网络搜索，向量化和精排另行计费。
- 「使用记忆」默认关闭。开启后召回最近 5 条写作偏好以及最多 3 条关键词匹配的研究经验。经验只辅助规划，偏好参与写作，均不作为证据。仅知识库模式没有检索规划步骤。报告页可记住成功检索词 90 天。知识库的「长期记忆」菜单可编辑、删除或指定到期时间，同类同名记录保存时覆盖并递增版本，改名会创建新记录。过期记忆不再召回，打开列表时清理。忘记不会删除历史任务。
- POST /jobs 可传 scope（web、library、hybrid）与 memory_enabled（布尔值）。GET/POST /documents 列出或上传文件，DELETE /documents/{id} 删除。GET/POST /memories 列出或更新记忆，DELETE /memories/{id} 忘记。POST /experience/{任务编号} 保存检索词。
## 持久任务与恢复

- POST /jobs 提交 JSON，例如 {"question":"RAG 如何评测？","approval":true}。可传 request_id（UUID），重复提交相同请求会返回同一任务 id。换问题或审批设置复用同一个编号会返回 409。
- GET /jobs 查看最近 100 条。GET /jobs/{id} 读取状态和结果。GET /jobs/{id}/events 以 SSE 顺序回放，支持 Last-Event-ID。事件时间为数据库时间，同一任务的 seq 单调递增，不要求连续。
- POST /jobs/{id}/pause、resume、approve、cancel 分别请求暂停、恢复、确认计划、取消。人工确认只在初始计划之后生效，可确认或取消。运行中暂停在下一次检查点保存后生效，写作中可能直接完成。取消会立即撤销写入权限，正在执行的远程请求仍可能计费。
- PostgreSQL 保存任务、最新检查点、报告和事件。规划后、每批研究后和审核后保存状态。恢复重建任务依赖、来源、已见 URL、用量与检索统计。检查点之间的未提交工作可能重跑并重复计费，崩溃前未存入检查点的用量可能漏计。每次 Worker 执行限时 300 秒，等待人工操作不计时。
- API 按数据库状态每 2 秒检查待投递任务，未领取的消息 30 秒后可再次投递。Worker 原子领取任务，每 3 秒刷新 45 秒租约，过期后旧 Worker 无法继续写入。租约超时或向外抛出的网络传输异常最多自动重试 2 次，退避 2 秒和 4 秒。研究员内部已处理的失败仍按原有降级逻辑执行。接口不保证外部模型调用恰好一次。
- 重启后需要数据库、Redis、API 和 Worker 全部就绪。若只运行 API，任务会保持排队。历史记录默认长期保存在本机 Docker 数据卷中，请避免提交敏感信息。
## 调度与预算

- `workflow.py` 使用 LangGraph。Planner 生成最多 3 个子任务，若计划存在循环、缺失依赖或重复任务，回退到原问题。Supervisor 每批调度至多 2 个可运行任务，批次结束后再检查依赖。没有取得独立资料的上游会阻塞依赖它的任务。Reviewer 检查召回的证据，每轮可新增一个不同的查询，最多补查两轮。Writer 输出带引用的报告。
- `runtime.py` 实现受限的研究员行动循环。首轮固定搜索并读取网页。若不足两份正文，模型根据已读片段决定结束或换词再搜一次。每次搜索并发读取至多 5 个不同 HTTPS 网页，每个子任务最多保留 2 份正文，各截取前 12000 字符。URL 在同一次运行内去重。暂不支持跳转、动态渲染、付费内容和 PDF。
- 每次 Worker 执行最多 300 秒，研究预算为 18 次模型请求、6 次联网搜索请求。默认 `DI_TOKEN_LIMIT=50000`。每次发出请求前按服务端已返回的输入及输出用量检查，正在执行的调用仍可能超出阈值。达到阈值后不再调用模型。有可用资料时输出标记为 partial 的来源摘录，无资料时报错。用量记录中的 metered 是有用量回执的调用数。
- 可在启动前按实际计费方案设置环境变量 `DI_INPUT_PER_M`、`DI_OUTPUT_PER_M`（元/百万 Token）和 `DI_SEARCH_PRICE`（元/次搜索请求）。仅三项都设置且回执齐全时展示人民币估算，不含阶梯定价、缓存折扣等差异。问题和网页摘录会发送给百炼，调用可能产生费用，请勿提交敏感资料。

## 兼容接口（不经过任务队列）

- POST /research 接受 JSON `{"question":"研究问题"}`，通过 SSE 返回 kind 和 data。progress 是执行摘要，plan 是初始问题列表，task 按 id 更新依赖、状态和资料数量，context 是各阶段选取的原文字符和片段数，usage 是累计用量，source 为带编号的正文片段。以 done 或 error 结束。停止按钮断开连接并取消本地任务，已发送的请求可能仍计费。
- 完成时将报告、来源、任务列表、补查轮数和用量写入 runs/*.json。刷新不恢复会话，需提前下载 Markdown。

## V0.3 证据与上下文

- evidence.py 将清洗后正文分成不超过 440 字符的片段，按标点优先切分。用中文双字词和英文单词计算 BM25 分数，依据问题、任务和上轮缺口召回。对重复来源降权，以词集合相似度过滤近重复，保留含不同数字的候选片段。相似文本可能被误合并，早期过滤也可能遗漏证据。
- 前置任务资料上限 1000 字符，研究员观察上限 900，审核上限 4000，写作上限 5600。report.context 记录每次审核和写作的原始与选取字符数。这里只计算正文字符，不包含提示词、元数据等开销，不能换算为实际 Token 节省比例。
- 写作先引用当轮片段 id。服务端检查编号和常见百分比，再使用同一模型另一次请求复核结论与所附原文。未通过的结论不会进入正文。核验失败或全部被拒时只保留摘录。报告局限说明来自审核阶段，不属于复核后的结论。
- report.sections[].evidence 中的 source 对应 sources[].id，start 和 end 是相对该来源 text 的 Unicode 码点位置，左闭右开。点击编号高亮本次抓取的片段。Markdown 附带对应摘录，外部网页可能变化。此流程不保证原始来源权威性或事实真实。
- 本地单进程服务，无账号或完整网络隔离，请勿对公网开放。
## 验证

```powershell
.\.venv\Scripts\python.exe -m pip install pytest playwright
.\.venv\Scripts\python.exe -m pytest -q
.\.venv\Scripts\python.exe -m playwright install chromium
.\.venv\Scripts\python.exe smoke.py
```

设置 $env:DI_TEST_POSTGRES="1" 后运行 pytest 可包含 5 项数据库测试，需先启动 V1.0 API 初始化数据库。测试使用会话临时表，默认跳过这些测试。pytest 使用模拟数据，不消耗额度。smoke.py 需要先启动服务，会实际执行一次研究并验证进度、引用与下载。






