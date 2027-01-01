# My Rules

## 通用规则

1. 优先使用codegraph获取代码库知识, 在每次git commit后运行codegraph sync进行代码图的同步.
2. 自行使用uv管理所需依赖, 自行使用git管理代码库状态.
3. 避免在生成代码中使用SHA-256
4. 位于docs路径下的文档为事前制作的参考文档,并非权威, 实际执行中应当根据实际情况调整计划并对文档进行更新

## 隐私与数据保护

本项目提供了只要能访问研究库所在服务器的Linux用户都可以使用研究库这项功能, 但当前不会设计或实现严格的隐私保护, 私人数据保护, 私人/共享数据分离等功能. 有隐私需求的用户请部署于私人服务器或自行开发相关功能.

## Literature acquisition and reading

**Collect broadly, ingest asynchronously, read autonomously, and investigate as needed.** The MCP provides literature infrastructure, not a prescribed research process. Apply these principles to the library and all research skills:

- Search and reuse authorized local holdings first. Supplement externally as the question warrants, respecting scope, privacy, access rights and provider terms. Count distinct relevant works across both sources. `min_papers` is a breadth target, not a stopping rule or a reason to pad results. Report genuine shortfalls.
- Try to obtain every relevant original lawfully available, including works the agent will not read. Reuse matching intact editions; try lawful alternatives and report unresolved gaps. Do not stop collecting at the target.
- Hand verified downloads to durable background intake as they arrive. Allow immediate, traceable access to verified originals without waiting for the batch, archival processing, parsing or indexing. Distinguish queued, accepted, archived, indexed and actually read. Accepted jobs survive the research session under library policy.
- The research agent decides what to skip, skim, read closely or revisit, in which representation and when to follow up. No full-text or deep-reading quotas, mandatory sections or fixed reading sequence. Attribute claims to the exact sources and scope actually checked; never present discovery, download or another agent's summary as verification.
- Use a soft task token budget: stop new exploration at the observed budget, allow in-flight work and necessary synthesis, and disclose overruns and metering gaps. Enforce a hard concurrent Scout limit and preserve configurable Scout and reviewer models and effort. No task-level caps on candidate counts, downloads, bytes, download concurrency or runtime. Use adaptive backpressure; never bypass safety controls, existing grants or explicit stops. These design rules do not expand runtime permissions.

## 跨模型审查

- 在一项完整的开发任务进行到需要review的阶段时, 使用 `$herdr` 在右侧pane 开启与当前模型非同一家族的agent cli,使用open-code-review-delegate skill进行review, 通过markdown文档输出和读取review reports,并且与reviewer沟通以解决问题. 

- 工作模型属于gpt家族时,review时应当开启claude,指定model/effort : fable-5.2/xhigh

- 工作模型属于anthropic家族时,review时应当开启pi,指定model/effort : gpt-6.3-astra/xhigh

- 每一轮最多允许2次review回合,直到所有中等以上问题解决,或编写者一方认为没必要review为止. 未经用户同意不得连续开启多轮review

- 需要新一轮reivew时,应当复用当前已经存在的review agent窗口, 使用`/new`刷新reviewer的上下文并请求review.


## Research language policy

Write all project skill and agent prompts, templates, and persistent agent-authored research content in English. This includes domain dossiers, problem inventories, reading notes, novelty assessments, review records, experiment plans, and handoffs. Preserve original source text, verbatim quotations, bibliographic metadata, identifiers, and actual search queries as recorded. Communicate with the user in their preferred language without changing the language of the stored research artifacts.

## 关于miyabi

1. 设计,实现或测试过程中如果需要访问miyabi,可以通过 `pi-env-mcp`对`miyabi-g{*}`进行访问. 通过`miyabi-mcp`调用miyabi计算资源

## 参考项目

本地: ~/workspace/ref/auto-research/*
