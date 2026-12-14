# My Rules

## 通用规则

1. 优先使用codegraph获取代码库知识.
2. 自行使用uv管理所需依赖, 自行使用git管理代码库状态.
3. 避免在生成代码中使用SHA-256
4. 位于docs路径下的文档为事前制作的参考文档,并非权威, 实际执行中应当根据实际情况调整计划并对文档进行更新

## 跨模型审查

- 在一项完整的开发任务进行到需要review的阶段时, 使用 `$herdr` 在右侧pane 开启与当前模型非同一家族的agent cli,按照docs/review_prompt.md规则进行review,并且与reviewer沟通以解决问题. 

- 工作模型属于gpt家族时,review时应当开启claude,指定model/effort : opus-5.5/xhigh

- 工作模型属于anthropic家族时,review时应当开启pi,指定model/effort : gpt-6.3-astra/high

- 每一轮最多允许2次review回合,直到所有中等以上问题解决,或编写者一方认为没必要review为止. 需要新一轮reivew时,应当复用当前已经存在的review agnet窗口, 使用`/new`刷新reviewer的上下文并请求review.


## Research language policy

Write all project skill and agent prompts, templates, and persistent agent-authored research content in English. This includes domain dossiers, problem inventories, reading notes, novelty assessments, review records, experiment plans, and handoffs. Preserve original source text, verbatim quotations, bibliographic metadata, identifiers, and actual search queries as recorded. Communicate with the user in their preferred language without changing the language of the stored research artifacts.

## 关于miyabi

1. 设计,实现或测试过程中如果需要访问miyabi,可以通过 `pi-env-mcp`对`miyabi-g{*}`进行访问. 通过`miyabi-mcp`调用miyabi计算资源

## 参考项目

本地: ~/workspace/ref/auto-research/*
