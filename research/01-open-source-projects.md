# 调研 1/5：开源 Text-to-SQL 项目模式

> 观察日期：2026-09-05。项目状态会变化；这里不维护 star 排名，也不把外部项目的
> 自述当成本仓库实测结果。

## 外部观察

- [Agno Dash](https://github.com/agno-agi/dash) 把 table usage、人工注释、已知查询、
  机构知识、learnings 与 runtime context 分成六层。其 learnings 会自动保存错误模式与
  修复，说明“上下文”和“运行后记忆”应当作为独立数据来管理。
- [WrenAI](https://github.com/Canner/WrenAI) 当前将自身描述为供 Agent 使用的 open
  context layer，强调可版本化的业务语义、示例、memory、governance、schema retrieval、
  value profiling 与 eval runner。2026-05 后 engine 已合并进同一仓库，因此旧的
  `wren-engine`/WrenAI 二分描述已经过时。
- [Vanna](https://github.com/vanna-ai/vanna) 的 GitHub 仓库由 owner 于
  **2026-03-29** 归档并设为只读。它把 DDL、文档和 question-SQL 对作为可检索训练材料的
  模式仍有参考价值，但归档状态不能用来推断该模式本身的优劣。

这些项目的产品规模、权限模型和数据源范围与本仓库不同；本报告不复述易变的连接器数量、
活跃度标签或 leaderboard 宣称。

## 本仓库可观察行为

sqlwhisper 已实现 database-scoped context：实时 schema metadata、可选 catalog/glossary、
种子 few-shot 与审核后的 runtime memory。三种模式共享 `ContextService` 和只读
`SQLService`。上下文从 manifest 解析；静态 sidecar 各限 1 MiB，memory 限 8 MiB 与
10,000 条非空审计记录，Agent 读取还受总截止时间约束。

运行时成功记录默认 `unverified`。人工批准/拒绝写入 append-only audit event；批准绑定
原记录内容摘要，并要求 database ID 和 schema fingerprint 匹配。这个行为比 Dash 的自动
学习更保守，目的是让记忆实验可审核、可复现。

## 本仓库设计默认值

- 小而明确的上下文清单代替完整语义层产品。
- 词法检索、业务术语和已验证 SQL 示例是学习实验的最小组合。
- 记忆必须经人工审核；不会把一次成功执行自动当作可信知识。
- 所有 SQL 都进入同一静态校验与只读执行边界，编排模式不能绕过。

这些是本地设计选择，不表示所有 Text-to-SQL 系统都应采用相同架构。
