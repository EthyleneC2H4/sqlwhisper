# 调研报告 1/5：Text2SQL 开源项目全景（2026-08）

> 来源：并行调研 agent「开源项目」· 2026-08-26 · 基于 GitHub API 星标与仓库活跃度

## Snapshot

| Project | Repo | Stars | License | Status |
|---|---|---|---|---|
| Chat2DB | OtterMind/Chat2DB | ~28k | Modified Apache-2.0 (v5.3.0+) | Active |
| Vanna | vanna-ai/vanna | ~23.8k | MIT | **Archived Mar 29, 2026** |
| PandaAI | sinaptik-ai/pandas-ai | ~23.8k | MIT + proprietary ee/ | Slowing |
| DB-GPT | eosphoros-ai/DB-GPT | ~19.8k | MIT | Active |
| WrenAI | Canner/WrenAI | ~17.4k | Apache-2.0 core / AGPL app | Very active |
| SQLChat | sqlchat/sqlchat | ~5.8k | MIT | Slowing |
| SuperSonic | tencentmusic/supersonic | ~5k | Apache-2.0 + conditions | Active |
| SQLBot | dataease/SQLBot | ~6.7k | GPLv3 + restrictions | Very active |
| WhoDB | clidey/whodb | ~5k | Apache-2.0 | Active |
| Dataherald | Dataherald/dataherald | ~3.6k | Apache-2.0 | **Dead since Jul 2024** |
| Dash | agno-agi/dash | ~2.3k | Apache-2.0 | New (Jan 2026), active |

## 关键项目画像

### WrenAI（最成熟开源 GenBI）
- 语义层 MDL (Modeling Definition Language) + Wren Engine；22+ 数据源
- 索引 question-SQL 对、instructions、docs 供检索；输出 SQL+表+图表
- 差异化：治理（governed T2SQL）、非结构化文档入上下文、引擎级语义而非纯 prompt grounding

### DB-GPT
- AWEL（DAG 工作流编排框架）、SMMF 多模型管理、RAG 框架、GPT-Vis
- 分析 = plan → tool-call → sandbox-execute 循环，不是一次性 SQL
- DB-GPT-Hub 微调套件

### Vanna.AI（已归档，模式长存）
- RAG-only 无微调：训练 = 存三类工件 **DDL、文档、question-SQL 对** 到向量库
- 每个问题检索后构建 prompt；可插拔 LLM
- 教训：RAG 训练模式存活，公司转向闭源云服务

### SuperSonic（腾讯音乐 ChatBI）
- Headless BI：先定义语义模型（指标/维度/标签）
- LLM 输出中间语言 S2SQL，**语义层编译器确定性地编译 joins/派生公式**——不让 LLM 直接写高级 SQL
- 值词典 + 术语映射降低幻觉

### Dataherald（已死但有价值）
- 核心：按数据库嵌入检索 golden verified question-SQL 对 + 管理 curate 工作流 + confidence scoring

### 新兴项目（2025–2026）
- **SQLBot**（DataEase）：FastAPI+LangChain+pgvector RAG、术语库、MCP service——中文生态生产级 ChatBI 最佳参考
- **Dash**（Agno）：六层接地上下文 + **Learnings 存储（错误模式与修复）** + diagnose→fix→save 学习循环——最清晰的自改进记忆架构
- **QueryWeaver**（FalkorDB）：schema 表示为图，图驱动的 schema linking
- **databao-agent**（JetBrains）：Spider 2.0 DBT track 第一；Vega-Lite 图表
- **text2sql-framework**：极简主义 agent 只给一个 execute_sql 工具自行探索 schema 并自纠错

## 可采纳的十大模式

1. **在语义层而非裸 DDL 上生成**（WrenAI MDL、SuperSonic）：版本化指标/维度定义、列描述、同义词、join paths
2. **向量检索三类工件**：DDL、文档、verified question-SQL 对（Vanna 模式 + Dataherald curate 流程）
3. **必须闭环执行**：sqlglot/EXPLAIN 校验 → 只读执行 → 错误回喂修复 → 有界重试；单工具探索式 agent 已胜过固定流水线
4. **把学习持久化为数据**：错误模式/修复存储，每次查询前查阅、失败后更新（Dash）
5. **少量干净工具**（list_tables/get_schema/run_query/make_chart）由图框架编排
6. **宽 schema 结构化表示**：图索引 schema linking + 列值采样 + 术语词典注入 prompt
7. **可视化一等公民**：声明式图表 spec（Vega-Lite/ECharts）而非临时绘图代码
8. **治理从第一天开始**：只读 DB 角色、审计日志
9. **原生 MCP**：既作为 MCP server 暴露也消费 MCP 知识源
10. **LLM 藏在抽象层后**：不绑定单一厂商（Vanna 归档是前车之鉴）

## 对本项目的直接启示

- 必做：question-SQL few-shot 检索、执行反馈自纠错、错误模式学习存储（Dash 模式的轻量版）
- 选做（视规模）：语义层（本项目样例库小，DDL+注释即可）、图索引 schema linking
- 架构参照：text2sql-framework 的极简单工具循环 vs 传统固定流水线——需结合方法论文报告定夺
