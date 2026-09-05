# SQLite Text-to-SQL 学习实验室：当前规划

> 初版 2026-08-26；Agent 学习实验室扩展于 2026-09-05。任务级设计见
> [`docs/superpowers/plans/2026-09-05-agent-learning-lab.md`](docs/superpowers/plans/2026-09-05-agent-learning-lab.md)。

## 目标与边界

项目用于研究同一套 SQLite 上下文与安全执行服务在三种编排方式下的行为：默认的
`workflow`、模型原生工具循环 `agent`、可选的 LangGraph `StateGraph`。输入可以是中文或
英文；输出包含原始 SQL、校验/执行结果、确定性本地回答与公开轨迹。

项目从源码 checkout 运行，保持 Python >=3.10、SQLite、本地单用户和
Anthropic/OpenCode 两条 provider 路径。wheel 不打包数据、评测集或仓库脚本。Web 服务、
多方言、多 Agent 产品、聊天历史与持久图 checkpoint 不在当前范围。

## 已实现架构

```mermaid
flowchart TD
    Q[问题] --> C[ContextService<br/>manifest + metadata + glossary + examples]
    C --> W[workflow 固定流程]
    C --> N[agent 原生工具循环]
    C --> G[langgraph StateGraph]
    W --> S[SQLService]
    N --> T[六个有界工具] --> S
    G --> T
    S --> V[sqlglot 单条只读 SQL + 标识符校验]
    V --> E[SQLite mode=ro + authorizer + timeout]
    E --> A[本地确定性回答<br/>可选 LLM 润色]
```

`workflow` 是默认对照；`agent` 与 `langgraph` 共用决策、工具 dispatch、prompt、预算和
`PipelineResult`。LangGraph 是 `langgraph` optional extra，不是基础依赖。工具模式要求
所选模型原生支持工具调用。

## 固定的设计默认值

- Agent 总预算：8 次模型决策、12 次工具调用、3 次 SQL 提交、120 秒（含重试）。
- Schema 上下文：最多 12,000 字符；不超过 50 列时使用全 schema，更宽时以词法 top 3 表
  为种子并补齐连接种子表的最短路径。
- Runtime 执行：缺省自动添加最多 200 行的 `LIMIT`；只读连接、authorizer 与超时共同保护。
- `--no-execute`：不提供值搜索；SQL 只校验，不执行，不输出数据事实。
- 回答：默认 `local` 确定性渲染；`--summary llm` 才调用模型润色。
- 轨迹：公开模型/工具事件、耗时、用量、结果和 stop reason，不输出隐藏推理。
- 费用：只为本地价格表命中的模型估算；未知模型保持 `null`/未知。

## 数据库上下文

清单字段固定为 `database_id`、`db_path`、`catalog_path`、`glossary_path`、
`few_shot_path`、`learnings_path`。相对路径以清单目录为基准；除数据库 ID 和路径外的
sidecar 可缺省。manifest、catalog、glossary 与 few-shot 文件各限 1 MiB；memory 限
8 MiB 与 10,000 条非空审计记录；Agent 读取还受整个运行的剩余截止时间约束。

默认电商库由 `sqlwhisper init-db` 确定性生成，使用 `AgentConfig` 中的 `data/` 默认路径。
Chinook 使用 `data/chinook/context.json`；`scripts/setup_chinook.py` 从仓库内固定且校验哈希的
SQL fixture 离线建库。两套评测集均为 20 个情景的中英配对，共 40 条。评测按完整题集的
`scenario_id` 排除重合种子，并冻结剩余 few-shot；Chinook 种子原本就与评测场景分离，
电商的两类旧场景重合则在评测时排除。

## 记忆可信边界

种子 few-shot 是仓库维护的可信语料。运行时成功记录先标为 `unverified`，只有人工批准且
匹配 `database_id` 与 schema fingerprint 的记录才会进入检索。批准时再次校验 SQL；批准
或拒绝以 append-only review event 保存，并绑定原记录内容摘要。后续编辑原记录会使批准
失效，旧格式记录不自动获得信任。

评测始终关闭实时学习，避免题间污染。需要研究记忆时，调用者必须通过
`--memory-snapshot FILE` 提供包含原记录与审核事件的完整 JSONL 快照；评测器把该文件复制
为 run 内只读工件并记录哈希。

## 评测契约

评测参数包括 `--context`、`--eval-set`、`--modes`、`--no-values`、
`--memory-snapshot` 与 `--summary`。每次运行创建唯一目录，逐题写入 `results.jsonl`，并保存
脱敏配置、Git revision、模型、输入 SHA-256 与状态 metadata。中断和额度耗尽保留已有行及
comparison 工件；`--out` 兼容文件只在完成后写入。

EX 重新执行模型的原始 `raw_sql`，不采用宿主添加的 `LIMIT`。评测最多读取 10,000 行，
发生截断必定失败；Agent 未成功完成 `finish` 时，即使最后 SQL 正确也不计 EX。逐条工件
同时保留模型 `raw_sql` 与实际校验/执行 SQL。报告同时给出 executable rate、schema
recall、repair、模型/工具 calls、tokens、latency 与已知 cost；`comparison.json` 与
Markdown report 保存逐模式、逐题比较。完整实验命令见
[`docs/experiments.md`](docs/experiments.md)。

## 研究解释原则

`research/` 中的论文数字是带日期、带来源的外部观察，不是本仓库实测结果。仓库默认值是
为可复现学习而做的设计选择，不宣称为通用最优。不会根据易变排行榜、star 数或未执行的
在线模型评测发布准确率结论。

## 完成状态

基础 workflow、安全校验、双 provider、共享上下文、Chinook 数据、原生工具 Agent、可选
LangGraph、审核记忆、可靠评测与三个实验协议均已实现。发布前的完成标准是：离线回归、
两套 context gold 自检、脚本化 LangGraph 等价检查、wheel 内容检查及独立代码审阅通过；
任何实时模型结论都必须来自单独记录的 API 运行工件。
