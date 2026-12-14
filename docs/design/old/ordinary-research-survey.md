# 普通文献调研：从本地查重到后台入库

已实现项目技能、同机 MCP 批量接收、回执查询、后台导入及 PDF / UTF-8 文本分流。下文代码调查描述改动前的 `9db77de`，用于追溯移除范围。新接口见 [MCP 定义](../../../src/agent_native_research_library/mcp_server.py)、[接收与后台导入](../../../src/agent_native_research_library/survey_intake.py) 和 [使用技能](../../../skills/ordinary-research-survey/SKILL.md)。

## 用户看到的流程

以“找近期 LLM 优化器论文，总结关键点”为例，主 agent 先查本地论文、段落和已有阅读笔记，记录已知方法、实验设置、证据和缺口，再将方法别名、基线、评测条件等检索词分给多个 subagent，同时覆盖作者博客、实现仓库和正式论文。各自用宿主的联网工具查找，按相关性筛选，按论文和版本查重，按需下载和阅读。主 agent 最终综合原论文的发现，写清时间范围、来源类别、证据出处和仍然缺少的对比。

主会话只需等候搜索、必要的阅读，以及新增材料的**可靠接收**。例如一篇新论文已有 PDF 和 Table 3 的实验数据，即使 RAGFlow 的队列里还有上百篇，主 agent 也可以根据该表回答。以后其他会话通过本地库检索已导入的论文和笔记。M3 刷新中主会话曾花约 45 分钟等待 fetch，另花约 17 分钟串行重放 161 条检索；这里改变的是交互依赖关系，实际节省的时间需要在普通调查任务中测量。[M3 运行记录](../../../reports/M3.md)

| 责任方 | 拥有的数据与操作 | 完成条件 |
| --- | --- | --- |
| 主 agent | 本地起点、关键词与分工、本轮目录、证据综合、最终提交 | 已得到足够证据；新增材料已接管，或向用户标明待提交位置 |
| Subagent | 自选来源、相关性判断、候选认领、原文文件与 JSON 草稿 | 将可核对的来源、版本、阅读范围、文件或失败原因交回主 agent |
| MCP | 管理长期库，接收本机共享目录中的材料，报告回执 | 接管后即使原目录删除、worker 尚未运行，材料仍可恢复 |
| Worker / RAGFlow | 绑定论文和版本、保存笔记、按格式建立文本索引或上传 PDF 解析并检索验证 | 分项记录导入与索引结果，解析失败仍可使用已归档的 PDF |

## 材料类别与正文格式

检索、查重、清单、入库回执和查询结果都应保留两个维度。条目的 `source_kind` 描述材料性质，首版采用 `paper`、`blog`、`repo_doc`、`web_doc`；版本的 `media_type` 描述实际接管的正文，支持 `application/pdf`、`text/markdown` 和 `text/plain`。无正文的候选省略该字段。GitHub 是发布平台；仓库中的 README、托管博客和论文可分别归入不同类别。相同实验的二次报道保留出处，避免在综合时重复计算证据。

| 输入 | 身份、版本和引文 | 入库与检索 |
| --- | --- | --- |
| PDF 论文或其他 PDF 文档 | 已知强标识或规范 URL；固定版本或文件摘要，引用页码/表号 | 复用 PDF 归档、RAGFlow/MinerU 解析和索引验证 |
| HTML 论文、博客、技术文档 | 宿主提取所读正文为 UTF-8 快照，记录原 URL、章节锚点或段落、作者、获取时间与已知发布日期。两种日期分开。规范 URL 标识来源，正文摘要标识快照；同 URL 的更新保留旧快照和笔记 | 直接归档 Markdown/纯文本，保存标题、段落及相关代码块；提交时不让 MCP 再访问 URL。只有链接、搜索摘录或摘要时记录实际覆盖范围 |
| GitHub 中的文档 | 仓库和文件路径标识来源，commit 和路径固定版本；保留原始文本、指向该 commit 的 URL 和行号或小节。分支 URL 是发现入口；无法确定 commit 时明确使用获取时的快照 | 直接接收单文件正文；文本路径同上。仓库里的 PDF 仍走 PDF 分支 |

**文本直通。** 接收时校验编码和大小，持久保存正文快照及其内容摘要，即可按版本和段落/行号读取。网页只取得部分正文时记录范围；作者、发布日期或 commit 不可核实时保留未知。建议首版在本库为原文建 SQLite FTS5 全文索引，分段时保留快照行范围；全文词索引与生成笔记的索引分开。文本不会排 PDF index job，也不依赖 RAGFlow、MinerU 或 OCR。普通 `search_local` 应能同时返回文本原文和 PDF 命中，标明类别、格式、版本、匹配方式和 locator；支持类别、项目过滤及跨路排名合并。RAGFlow 离线时仍返回文本结果并披露 PDF 检索缺口。首版文本检索按词匹配；文本向量召回不作为这次接收契约的前提。

**现有代码的格式假设。** `Archive.pdf_path`、远端文档名和 `import_pdf` 固定为 PDF，维护操作也按 digest 推算 PDF 路径；`read_paper` 通过远端 chunks 或本地 PDF 提供正文，`search_local` 的两路召回都经 RAGFlow。需给版本保存实际格式和归档路径，按格式分发读取、检索、重建和引文核对，保留旧 PDF 的路径。校验、备份、恢复和迁移要能覆盖文本快照；PDF 专用导出只选 PDF。复用既有 `summary` 版本、生成者、basis 和修订机制，全文依据绑定实际快照。博客或 README 的命令、摘录和章节要能回到该版原文核对。[归档](../../../src/agent_native_research_library/storage.py) · [本地检索与阅读](../../../src/agent_native_research_library/retrieval.py) · [引用核对](../../../src/agent_native_research_library/quotes.py) · [维护](../../../src/agent_native_research_library/maintenance.py) · [PDF 导出](../../../src/agent_native_research_library/export/pdfs.py)

## 结论的出处与时间

**按结论追溯实验。** 同一篇博客可以转述论文的吞吐数据，同时报告作者自己的部署测量。这两条结论要分别注明实验出处。复用笔记的 `key_claims[].text` 说明“谁报告或转述了什么”，`locator` 指向本材料中的位置；在该条目的清单里关联具体 claim 和上游来源链接、版本、表号或段落，随草稿持久接管。无需修改严格的 `SummaryContent` 或建立引用图谱。对于同一数据表的三次引用，综述只报告一次实验，另引博客解释或 README 中的配置。认定独立复测须能找到第二次测量的报告、条件和指标；出处不清时保留不确定性。

**按事件判断“近期”。** 分开保存首次公开时间、所读版本的更新时间以及实际获取时间，各自保留精度和来源。主 agent 将“何时”与具体变化一起写进答案。例如旧论文在时间窗外发布，窗口内有新版本引入了实现支持，可把“新增实现支持”列为近期进展。若只有当前 commit 的 README，则只声称该版已支持；断言首次引入需核对提交差异、合并记录或明确记载的版本发布说明。仅有抓取时间的材料仍可作背景，其发布日期保持未知。

## 旧链路退役

目标是从产品中彻底删除库内在线检索、检索账本和按标识联网抓取。联网发现和 PDF 下载由宿主 agent 承担；MCP 从本地查询和接收材料开始工作。第一步已撤下 [research-library](../../../skills/research-library/DISABLED.md) 和 [novelty-check-lib](../../../skills/novelty-check-lib/DISABLED.md) 的技能入口。以下是后续代码删除范围：

### 对普通搜索和入库的影响范围

**1. 撤下四个前台工具及其调用入口。** `search_online` 联邦检索、`get_related_papers` 在线追引文、`get_search_ledger` 读检索账本、`fetch_paper` 按标识排远程抓取，都可从普通流程移除。`search_online` 还会缓存发现的论文、日期、本地命中和搜索结果归属；今后由本轮缓存容纳候选，只为主 agent 选定的材料写长期记录。`get_search_ledger` 自身是读取接口，删除它不会自动停止这些写入。CLI 删除 `search --online` 及其专用参数、`ledger`、`fetch`、`fetch-many`，保留默认的本地 `search` 和项目过滤。同步清理 MCP 启动说明中的“通过 fetch_paper 抓取”、生成的 scout/search 提示与工具权限。[MCP 声明](../../../src/agent_native_research_library/mcp_server.py) · [服务层](../../../src/agent_native_research_library/service.py) · [CLI](../../../src/agent_native_research_library/cli.py)

**2. 切断两处绕过前台的旧行为。** 启用项目的 Claude capture hook 时，`WebFetch` 打开可识别的论文 URL（包括摘要页）会直接调用 service 排 fetch job；`WebSearch` 只写 discovered 观察。若发现记录也按新约定只留本轮，应把该调查的观察延后到最终提交。Codex 示例没有注册这一 hook。另一处是 `note-hint`：它会检查 fetch/status 回执并提醒另派阅读者。新流程已携带笔记，不再发此提醒；保留 `save_annotation`、笔记检索和实际阅读观察。[观察与排队](../../../src/agent_native_research_library/capture.py) · `src/agent_native_research_library/hints.py`（基线） · `integrations/claude/hooks.example.json`（基线） · `integrations/codex/hooks.example.json`（基线）

**3. 替换入库入口，保留解析队列。** 目前 `fetch` 与 `index` 是两类持久任务。淘汰 `handle_fetch` 中的标识解析、远程候选 PDF 查找、下载、仅用于供应商的限流和重试；保留 worker 租约、依赖故障恢复、`handle_index`、RAGFlow 上传/解析/验证、按版本查询状态及 `reindex`。新批量接收负责接管文件和草稿，后台按确切版本排索引。旧 `get_ingestion_status` 支持 job 和 version，但 job 返回经过 fetch 形状的 `_receipt`，需拆出通用状态与新条目状态。worker 只领取已注册类型；撤下 fetch handler 前须检查已有 queued、retry_wait、leased 的 fetch，先停生产者，再结清或显式终止，不能把未领取当作处理成功。[worker 类型与租约](../../../src/agent_native_research_library/worker.py) · [fetch/index 分界](../../../src/agent_native_research_library/ingest.py)

**4. 将原先随抓取完成的入库职责移到接收端。** 现有单文件 `import` 只能建立 `local:<digest>` 身份；已有 DOI 元数据的同一论文可能因此另建一条，按 DOI 查重仍会发现缺全文。新入口应接收别名、精确版本、原文 URL、来源日期及精度，把 PDF 和全文笔记绑定到同一版本。原 fetch 还记录下载来源与元数据副本，并检查 `max_archive_bytes`；单文件 import 只检查 `max_pdf_bytes`。新入口需执行总容量约束，重复字节只计一次，并保留可追溯的原文出处。原 `max_new_fetches_per_hour` 按联网 job 计数，无需作为本地检索的门槛。[归档逻辑](../../../src/agent_native_research_library/ingest.py) · [import 与回执](../../../src/agent_native_research_library/service.py) · [文件存储](../../../src/agent_native_research_library/storage.py)

**5. 保留本地搜索依赖的数据。** `search_local(project=…)` 根据 observations 选 paper ID，再选该库 dataset 中已索引的文档；`search_annotations(project=…)` 有自己的笔记项目过滤。因此仅保存 PDF、笔记或隐藏查询账本都不足以保证项目搜索正确。每个项目使用论文时要保留带 project/task 的真实观察，同一版本由两个项目认领时复用 PDF 与 index job，两个项目各自可找到论文。全文语义查询仍需要本库 RAGFlow 和 embedding；按标识查归档、按词找笔记、索引前返回 PDF 路径都有独立路径。RAGFlow 无法查询时，调查应注明本地语义覆盖缺口，继续可用的精确查重与宿主调查。[本地检索与项目过滤](../../../src/agent_native_research_library/retrieval.py) · [笔记](../../../src/agent_native_research_library/annotations.py)

### 整个模块删除前需要解开的依赖

| 若整块删除 | 对保留入口的实际影响 | 处理范围 |
| --- | --- | --- |
| `search/` 和 `config.search` | 每次初始化 `Library` 都会用 `configure_intervals(cfg.search.min_interval_s)`，包括只做本地查询的进程；maintenance 和 audit 在模块加载时也导入 provider | 解除启动依赖；同步处理使用这些 provider 的 `refresh-dates` 和 `audit --online`，保留有独立用途的本地审计、日期字段与重建索引。配置模型拒绝未知字段，删除旧配置项时同步处理现有 YAML 和模板。[初始化](../../../src/agent_native_research_library/library.py) · [配置](../../../src/agent_native_research_library/config.py) · [维护](../../../src/agent_native_research_library/maintenance.py) · [审计](../../../src/agent_native_research_library/audit.py) |
| `ledger.py`、查询表与所有观察 | `read_paper`、`record_access` 共用 ledger 中的 task 标签校验；dossier 的时效统计、查新状态和历史导入读写查询表。项目内论文检索读的是 observations | 抽出公共标签校验。停止查询 API 和新查询写入；查新、dossier 的历史呈现及旧迁移单独处理。删除接口无需清空论文、笔记、观察或历史数据。[ledger](../../../src/agent_native_research_library/ledger.py) · [dossier](../../../src/agent_native_research_library/dossiers.py) · [历史导入](../../../src/agent_native_research_library/novelty_import.py) |
| `worker`、`ingest.py`、`security.py` 或整个笔记模块 | 归档 PDF 还依赖 index handler、解析恢复、目录约束和错误脱敏；本地检索与原文阅读也使用版本、标识和笔记代码。索引成功还会为该版本调用 pending evidence 校验 | 按 handler、工具和调用点删除；保留与在线 provider 无关的能力。研究脚本 `ingest_corpus`、历史 live gates 和 M3 transfer 直接依赖旧接口，应退役或改用提交文件；它们不在普通会话的运行路径。[索引实现](../../../src/agent_native_research_library/ingest.py) · [路径约束](../../../src/agent_native_research_library/security.py) · [迁移脚本](../../../scripts/m3_transfer.py) |

**安装边界。** 在本次检查的机器上，Claude 用户目录中的两个旧技能都链接到另一个 `main` 工作树，已安装的 `literature-scout` 和 `literature-search` 也仍含旧工具名。当前工作树撤下技能只影响指向本树的安装。检查到的用户级 Claude settings 没有本项目示例的 WebFetch capture 配置；项目级或其他宿主配置须各自核对。发布时同时核对运行中的 MCP 指令、实际技能链接和生成的 agent 定义。`src/agent_native_research_library/agents_install.py`（基线）

**改动前的基线验证。** 在独立临时注册库中禁止 socket 连接，将上述四个旧 service 调用设为触发即报错，仅给 worker 注册 index handler。单文件导入后删除输入文件，仍能读归档路径、在解析前保存并搜索全文依据的笔记；使用 FakeRagflow 和模拟 embedding 指纹完成索引后，按项目搜索命中该论文。数据库中 fetch job 与 search_runs 均为 0。同一实验复现了已有 DOI 未关联，以及将归档总上限设为 1 字节后单文件 import 仍接收 PDF。这验证了现有组件的依赖边界；批量接收、实际外网下载和真实解析服务仍须在实现后验收。

## 代码盘点

| 环节 | 可以直接复用 | 需要改变的地方 |
| --- | --- | --- |
| 本地起点、精确查重 | `search_local` 查已索引内容；`search_annotations` 按词找已有笔记；`get_paper(id_or_alias)` 提供版本、归档状态和笔记 | 无需新搜索 API。命中论文元数据后继续比对版本和 digest；向量检索零结果不能推出 PDF 缺失。已有匹配版本但未索引时仍可读归档 PDF。[本地检索与阅读](../../../src/agent_native_research_library/retrieval.py) · [get_paper](../../../src/agent_native_research_library/service.py) |
| 在线搜索与分工 | 宿主的联网工具和通用 subagent；项目的标识规范化逻辑可供同机 helper 使用 | 普通调查用新技能调度。现有 `literature-scout` / `literature-search` 的工具清单及提示依赖 MCP 搜索、抓取和账本，无法直接充当联网下载者。若日后增加专用宿主 agent，模板源在 `agents_install.py`，`integrations/claude/agents/` 是生成样例。`src/agent_native_research_library/agents_install.py`（基线） · [标识](../../../src/agent_native_research_library/identifiers.py) |
| PDF 导入 | CLI `research-library import` 已实现受限目录、大小和 PDF 头检查、BLAKE2b 内容归档、登记观察、按版本和 dataset 排 index job | `service.import_pdf` 目前同步接收一个路径，以 `local:<digest>` 和 `local/unversioned` 建档，MCP 未暴露批量导入。提取共用的文件接管逻辑，增加支持来源、论文标识和版本的后台导入。私人本地文件继续走现有入口；不能把所有导入都当作公开下载。[服务](../../../src/agent_native_research_library/service.py) · [归档](../../../src/agent_native_research_library/storage.py) · [MCP 工具](../../../src/agent_native_research_library/mcp_server.py) |
| 阅读笔记 | `SummaryContent`、`validate_content`、`save_annotation`、版本校验、修订、幂等和搜索都已存在。原笔记自带 model、agent、basis 和 generated 标记 | Subagent 产出同一格式的草稿，后台拿到真实的 paper/version ID 再保存。现有 `paper-note` 使用 fetch 回执里的 ID 和归档路径并立即保存，且本地私有导入不触发 `note_request`；普通调查直接携带已写好的草稿，无需再派一次阅读。[笔记实现](../../../src/agent_native_research_library/annotations.py) · `integrations/claude/agents/paper-note.md`（基线） |
| 长期身份、去重、解析 | `upsert_paper` 处理别名冲突；`attach_artifact` 按论文、来源、版本标签和摘要识别相同版本及字节冲突；`Archive.adopt` 按内容复用字节；index handler 支持恢复、轮询和最终探测 | 新增批次/条目持久回执与导入 handler，继续复用已有 index job。不同 URL 的文件内容相同可以共用存储；索引去重仍以确认过的版本和 dataset 为单位。[注册库](../../../src/agent_native_research_library/registry.py) · [worker handlers](../../../src/agent_native_research_library/worker.py) · [索引流程](../../../src/agent_native_research_library/ingest.py) |
| 宿主策略与自动 capture | 现有人工合并的 Claude/Codex 策略、可选 Claude hook、可独立分发的项目技能 | 普通调查应分流到新技能。Claude hook 会把识别出的 `WebFetch` 论文 URL 再排进 `fetch_paper`；现阶段用宿主搜索配合直接保存 PDF 的下载工具。退役时删除 hook 的远端抓取副作用，保留有独立用途的观察记录。[capture 分类与入队](../../../src/agent_native_research_library/capture.py) · `integrations/claude/hooks.example.json`（基线） |

## 本轮缓存和阅读笔记

本轮缓存归主 agent 管理，在本轮目录中创建。并行搜索只共享候选和处理状态，无需把每个网页命中写入长期库。

| 遇到的候选 | 本轮动作 | 最终提交 |
| --- | --- | --- |
| 本库已有目标版本的原文，或有足够的已核对证据 | 复用；如需核对其他页，直接读对应版本原文 | 仅提交有新增价值的笔记，指定已有版本 |
| 本库只有元数据、只有旧版，或完全缺失 | 按目标版本认领并下载。正文不可得时保留真实来源与可读范围 | 新原文可不带笔记；仅凭摘要写的笔记标为 abstract |
| 同一候选已被认领 | 附上新别名、来源或要核对的问题，继续查其他论文 | 主 agent 合并结果，原持有人失败或已退出才重派 |
| 网络或本地查重失败 | 明记哪个操作失败；保留可用证据及待核对身份 | 后台再次做长期身份校验，避免本轮暂定匹配污染库 |

认领键优先用双方可核对的强标识，并保留版本标签。不同 arXiv 版本可以分别认领；强标识未知时以规范来源 URL 暂记；GitHub 文件同时核对仓库、路径和提交，保留行号作为引用位置。由主 agent 单写裁定，或在同一文件系统以原子创建实现“查询并占用”。普通共享 JSON 的读、改、写有丢失更新的风险。每个持有人单独写结果，下载完成后再把临时文件重命名为最终文件。别名发现有先后，允许少量重复下载；汇总和后台都要核对标识。同名、不同版、标识冲突的条目不按标题自动合并。

阅读笔记沿用 summary schema v1。下面是字段示意，方括号内为阅读时替换的内容。候选来源、日期和调研者自己的横向比较放在外层清单或最终答复，`SummaryContent` 会拒绝未知字段。

```json
{
  "kind": "summary",
  "basis": "fulltext",
  "basis_detail": "pp. 4–6, Table 3",
  "agent": "[实际阅读者]",
  "model": "[实际模型]",
  "content": {
    "one_line": "[一句话概述]",
    "problem": "[论文要解决的问题]",
    "main_method": "[作者采用的方法]",
    "key_claims": [
      {"kind": "result", "text": "[模型规模、基线、指标和观察结果]", "locator": "Table 3"}
    ]
  }
}
```

`basis=fulltext` 表示接触了实际正文，可对应 `read_scope=sections`；只有整篇确实读完才记 `full_text`。读摘要对应 `basis=abstract` 和 `read_scope=abstract_only`。下载、阅读和引用是独立的观察；需要记录时使用稳定事件键，不能从下载成功推导出阅读。库已要求 fulltext 笔记绑定到属于该论文且已归档的版本，后台须显式传入实际阅读版，而非默认选最近一版。笔记中的 quote 仍是作者声明的摘录，最终回答引用该结论所依据的原论文、博客段落或文档版本。[范围枚举](../../../src/agent_native_research_library/schemas.py) · [笔记写入约束](../../../src/agent_native_research_library/annotations.py)

## 已实现的交接契约

使用单个 `submit_survey(submission_id, project, items)` 接收本轮选中的材料。主 agent 从宿主工具清单确认能力。首版沿用同机 stdio 与允许导入目录，agent 把 PDF 或 UTF-8 原文写到双方都可读的指定目录，配置为空时返回明确原因。远端客户端上传是一项独立需求。

每项有稳定的 `item_id`、`source_kind`、作者/任务归属和下面三种载荷之一；允许一个条目同时携带多个来源及可选笔记。

| 条目 | 必要信息 | 后台动作 |
| --- | --- | --- |
| 新原文或新版本 | 文件、实际 `media_type`、可核对的来源、标识和版本，附标题及有来源的日期 | 归档对应字节并绑定版本和笔记；PDF 排解析，纯文本/Markdown 直接建文本索引 |
| 已有材料的新笔记 | `paper_id`、笔记及其依据；正文笔记须有实际阅读的 `version_id` | 校验归属并保存笔记，复用归档，不重新抓取或解析 |
| 值得保留但只读到摘要或元数据 | 公开来源、已知标识和元数据、实际阅读依据；笔记可选 | 保留元数据及有依据的笔记，保留实际覆盖范围；无原文时不建原文索引 |

**接收边界。** 按项校验输入、目录边界、文件类型和字节上限；下载来源仅作出处。由服务打开受限文件并以实际复制的字节计数、校验和计算摘要，避免文件或符号链接在检查后被替换。文件复制到库拥有的持久位置并落盘，随后用一次注册库事务保存条目、笔记草稿及可恢复的导入任务，再给该项 `accepted` 回执。回执含 submission ID、item ID、job ID 或拒绝原因。只记录调用方临时路径不足以返回成功。文件与 SQLite 无共同事务，先落盘、后写库；清理未引用的暂存件时避开仍在接收的写入者。该同步阶段只承担接管输入所必需的 I/O。

**重试和部分成功。** 使用 `(submission_id, item_id)` 和提交内容的规范化指纹校验幂等，指纹涵盖实际文件摘要、类别与格式、版本、来源和笔记。相同键和内容返回原回执；同键异内容报冲突。支持按 submission ID 只读查询已接管条目，以便在响应丢失后恢复，未经确认的本地材料继续保留。单个条目被拒绝不撤销兄弟条目。不同轮次或不同 agent 提交同篇，仍执行论文、版本及索引层去重，保留各自的项目归属。

**后台顺序。** 取得持久条目 → 规范化标识并绑定论文 → 绑定确切版本及已接管字节 → 校验和保存笔记与观察 → 按格式为该版本建立本库文本索引或排 PDF index job。每步的重放都要得到同一实体或有标记的冲突；正文笔记无需等待 RAGFlow。不同别名指向两篇已有论文时停在身份冲突，保留原件与草稿以供核对。来源和标签相同但字节变化时保留双方，返回实际关联的版本。最终分别报告笔记保存和索引状态，解析失败可以独立恢复。如果用户只需本轮综述，主 agent 收到接收回执即返回，无需轮询。

## 实施顺序与验收

1. **本次交付。** 项目内提供普通调查技能及发现入口，能复用本地资料、并行调查、形成 PDF 与笔记清单。MCP 按项返回持久回执；未接管的材料留在本轮目录。现有单文件 CLI 导入缺少公开身份与批量笔记契约，不能作为“整批已接管”的凭据。
2. **实现交接。** 在 service/MCP 层加入接收与回执查询；在 registry/migrations 与 worker 增加持久条目及可重放的导入处理。归档层增加格式信息，PDF 继续使用现有 index handler，文本直接建可恢复的本地索引。沿用 annotation schema。测试使用实际共享目录、临时库和现有 FakeRagflow，无需占用生产解析队列。
3. **端到端验收。** 用两个 subagent 命中同一版本、另有一篇仅元数据和一份同文新版的任务，检查一个认领者下载、元数据条目可补全文、新版保留、已有版新增笔记且不重排索引。暂停 worker 提交批次；确认后删除调用方目录、重启 worker，应能从库方材料归档、保存笔记并索引。覆盖回执丢失后重试、同键内容变化、错误路径、别名冲突、一项失败其余可用。验证 Claude capture 配置下不会再创建 fetch 任务，且已删除的工具不再出现在 MCP 和 CLI 入口。
4. **度量。** 分别记录“发起任务到给出有出处的答复”“提交到接收回执”“接收到可检索”的耗时，以及重复下载/解析次数。在解析器积压或停机时，前两项不应随队列长度增长；第三项体现后台能力。比较时同时核对答案中各结论的版本、来源和阅读范围，以免用减少证据覆盖换取更短耗时。

**混合材料验收。** 用一份 PDF 论文、一篇含中文技术词的博客快照和一份固定 commit 的 README 提交同一项目。原文查询可按类别过滤，笔记和引文各自指向正确版本的页、段或行。关闭 RAGFlow 后提交两份文本，要求仍能归档、读取并通过正文中的词检索到，远端上传与解析调用均为零。修改同 URL 的博客或更新仓库文件后再次提交，旧笔记仍能定位到旧快照；同一快照重放不会重复建索引。重启和恢复后仍能检索文本，导出 PDF 时不会把 Markdown 当作 PDF。


### 用研究问题验收检索和引用

用合成的小语料避免依赖外部网站。论文 PDF 的表 3 报告某优化器在给定精度和批量下节省显存；中文博客的“适用条件”段转述表 3 并解释限制；固定 commit 的 README 在参数表中写明示例参数 `optimizer_state_dtype`，另处转引同一表。记录每个目标位置及预期原文，执行以下任务：

| 用户任务 | 验收时检查 |
| --- | --- |
| “`optimizer_state_dtype` 在哪里配置？” | 用完整参数名查询，返回该 commit 的 README 参数行。从答案引用打开后可看到同一行及上下文，即使默认分支已修改。 |
| “这种优化器在什么条件下能降低显存占用？” | 用中文自然语言发起普通调查。允许 agent 从问题提取中文术语、英文等价词和参数名。答案给出表 3 中的适用条件，附 PDF 版本与页/表；博客解释可打开到所读快照的小节。三个来源共同引用表 3 时只算一次实验，README 只支持其实际记录的配置。 |
| “最近新增的是算法还是软件支持？” | 设置论文早于时间窗、README 更新在窗内。仅提供 README 时，答案只确认该版已有此配置；再提供明确引入它的提交差异时，可以给出新增支持的版本和日期。获取时间始终不能单独支撑“近期首次发布”。 |

上述为实现后的验收标准。精确参数查询检查本地索引对下划线和定位的处理；自然语言任务检查检索、关键词改写及最终引用整条链路。用例中的结论必须能打开到原文位置，单纯找回标题不足以通过。

## 实施与实测结果

历史在线搜索、抓取入口及自动排队 hook 已撤下。调查改用同机批量接管，原文仍在调用方目录时校验和复制，后台按版本保存笔记并分流索引。实测对照了论文表格、固定提交的文档及实现，记录了第一次权限阻塞和一次接管后的后台恢复。[普通文献搜索实测](../../../reports/ordinary_research_survey.md)
