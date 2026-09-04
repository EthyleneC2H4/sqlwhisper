# SQLite Text-to-SQL 学习项目规划

> 生成于 2026-08-26 · 基于 5 份并行调研报告（`research/`）· 详细任务级计划见
> [`docs/superpowers/plans/2026-08-26-text2sql-agent.md`](docs/superpowers/plans/2026-08-26-text2sql-agent.md)

## 1. 项目目标

构建一个便于阅读、运行和实验的 SQLite Text-to-SQL 项目：**自然语言（中/英）→ 静态校验的只读 SQL → 沙箱执行 → 有界自纠错 → 自然语言答案**，附双语评测集与可复现评测脚本。

项目仅保证从源码仓库通过 `uv sync`、`uv run` 使用。默认 catalog、glossary、few-shot 与评测集只适配内置电商示例库；`--db` 仅用于兼容 schema 调试。项目保持 SQLite-only、单用户、本地可信数据和 Anthropic/OpenCode 双后端，不以 RBAC、多租户、多方言或正式线上 baseline 为目标。

## 2. 调研结论（详见 research/）

| 调研域 | 关键结论 |
|---|---|
| 开源项目 | Vanna 已归档但其「DDL+文档+QA 对」检索范式仍是标准；Dash 的错误学习存储、text2sql-framework 的极简循环值得借鉴 |
| 方法论文 | 无需训练的 Top 技术：M-Schema 表示(+2~5%)、执行反馈修复循环(最大单点增益)、few-shot skeleton 检索、校准提示；对强模型过度剪枝 schema 反而有害 |
| 基准评测 | Spider 1.0 已饱和失去区分度；自建评测应：执行比对(非字符串)、多重集语义、float 规范化、分层报告、防污染 |
| 框架选型 | **手写循环胜出**——本项目是确定性 workflow 而非开放式 agent；LangGraph 能力过剩且抽象税高 |
| LLM 实践 | 分环节模型路由；adaptive thinking 显著提升 SQL 正确率；confidence 用 enum（结构化输出不支持数值约束）；prefill 已废弃 |

## 3. 技术栈（锁定）

```
Python 3.12 + uv          anthropic (官方 SDK)      sqlglot (静态校验)
pydantic v2               sqlite3 stdlib (只读沙箱)  pytest
openai (可选第二后端，见下方修订)
```

明确不引入：LangChain / LangGraph / LlamaIndex / DSPy。

> **修订（2026-08-26）**：应用户要求新增 OpenCode Zen 免费档后端
> （`TEXT2SQL_PROVIDER=opencode`，OpenAI 兼容协议，官方 `openai` SDK 直连，
> 非 shim 层）。Anthropic 仍是默认后端；两后端共享同一 duck-typed 接口
> （generate_json/generate_text/usage ledger），流水线对其无感知。免费档上游
> 不稳定（503/空响应），客户端层加了瞬时错误重试。

## 4. 架构

```mermaid
flowchart LR
    Q[用户问题 中/英] --> L[Schema Linking 词法+CJK bigram]
    R[(few_shot.jsonl<br>+learnings.jsonl)] --> G
    L --> S[M-Schema 渲染] --> G[SQL Generator<br>Claude 结构化输出<br>{sql, confidence, assumptions}]
    G --> V[sqlglot Validator<br>语法/语句类型/标识符白名单/自动 LIMIT]
    V -- 通过 --> E[只读执行器<br>mode=ro + authorizer + 行数上限 + 超时]
    V -- 拒绝 --> G2[修复轮: 错误原文回喂]
    E -- 执行错误/空结果 --> G2
    G2 -. ≤3 次尝试 .-> G
    E -- 成功 --> SU[Answer Summarizer<br>haiku 档·跟随问题语言]
    E -- 失败轨迹 --> LR[Learning Store<br>成功沉淀回 few-shot 池]
    SU --> A[自然语言答案]
```

核心设计原则：

1. **确定性 workflow**：控制流全部由代码状态机掌握，LLM 只负责单阶段生成（Anthropic《Building Effective Agents》对固定管线场景的建议）
2. **三层只读防线**：URI `mode=ro` → sqlglot 白名单校验 → SQLite authorizer 运行时拦截
3. **有界自纠错**：总尝试 ≤3 次（研究结论 >3 会过度纠正），错误原文完整回喂
4. **实验性学习**：成功 QA 对可作为启发式样本沉淀进 few-shot 池；这不是模型训练，也不保证单调改进，可通过配置关闭
5. **模型路由**：主生成 opus-5（可配 sonnet-5 省成本），总结/轻环节 haiku-4.5；prompt caching 降低重复 schema 成本

## 5. 目录结构

```
src/text2sql_agent/
  config.py llm.py schema.py linking.py retriever.py generator.py
  validator.py executor.py summarizer.py learnings.py pipeline.py cli.py
scripts/make_sample_db.py        # 确定性示例库（电商，26 列）
data/  ecommerce.db catalog.json glossary.md few_shot.jsonl learnings.jsonl
eval/  questions.jsonl run_eval.py                 # 40 题双语 + 多重集执行比对；报告为本地生成物
tests/                           # 全离线回归测试
research/                        # 五份调研报告
docs/superpowers/plans/          # 任务级实施计划（16 Tasks，TDD）
```

## 6. 里程碑

| # | 里程碑 | 状态 |
|---|---|---|
| M1 | 前沿调研（5 域并行） | ✅ 完成 |
| M2 | 架构方案与实施计划 | ✅ 完成 |
| M3 | 骨架+配置+示例库 | ✅ 完成 |
| M4 | 核心流水线组件与离线回归测试 | ✅ 完成 |
| M5 | 双语评测集（40 题 gold 全验证）+ 评测器 + 免费额度耗尽终止语义；运行报告仅作为本地生成物 | ✅ 完成 |
| M6 | 双语 README、CLI 入口与 gold 自检收尾 | ✅ 完成 |

## 7. 风险与对策

- **子代理上下文爆炸**（本会话已发生 4 次）：实施阶段内联执行为主；LLM API 绑定细节以 claude-api 技能文档为准，不凭记忆写
- **gold SQL 与生成数据不一致**：评测集构建含逐条真库验证回路 + dry-run 自检 fail-fast
- **成本失控**：评测前预估调用数与费用并打印；支持 sonnet/haiku 降档配置

### 7.1 已知取舍（2026-08-26 收尾评审：18 项对抗验证确认，修复 8，暂缓 10）

收尾前的多维代码评审（5 视角 × 对抗验证）确认了 18 项缺陷，高/中危已全部修复
（见 git b1028f1）。以下 10 项为低危或收益递减项，**有意暂缓**：

- validator 标识符解析的跨 scope 精度：`alias_to_table` 为语句级共享，同名别名在
  不同子查询中可能解析到错误表（false accept）；alias-context 判断用语句级别名集合；
  CTE/派生表的列重命名（`AS` 列表）被忽略；双引号字符串字面量按 sqlite 方言仍可能
  被解析为标识符。影响面：偶发放行幻觉列 / 拒绝合法冷门写法——沙箱执行层兜底，
  不会产生错误数据写入。
- `UsageLedger` 只记成功调用：重试循环中烧掉的配额不计入成本统计（观测性缺口，
  不影响计费正确性——免费档成本本就是 $0）。
- eval 崩溃题 `attempts=0`：unhandled 异常发生在 attempt 记账之外，无法还原预算消耗。
- 上述均已在代码注释标注；若后续扩展多方言或多租户场景需优先补齐。
