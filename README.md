# sqlwhisper 🗣️→💾

> Whisper your data into existence — 把自然语言低语成可执行的 SQL。

一个面向 SQLite 的生产级 Text2SQL Agent：自然语言（中/英）→ SQL → 沙箱执行 → 自然语言答案。
确定性手写工作流，不依赖任何 agent 框架；核心依赖只有 `anthropic`、`openai`、`sqlglot`、`pydantic`。

```bash
uv tool install .        # 或 pipx install .
sqlwhisper ask "VIP 客户一共有多少位？"
```

> 架构与选型依据见 [PLAN.md](PLAN.md) 与 [research/](research/)（开源格局、评测方法学、
> 方法论文、框架取舍、模型选型五份调研报告）。

## 架构

```mermaid
flowchart LR
    Q[自然语言问题] --> L[词法 Schema Linking]
    L --> S[M-Schema 渲染<br/>+ 业务术语表 Evidence]
    Q --> R[BM25 Few-shot 检索<br/>含学习库成功案例]
    S --> G[Claude 结构化输出<br/>SQL + confidence + assumptions]
    R --> G
    G --> V[sqlglot 静态校验<br/>SELECT-only / 标识符白名单 / LIMIT]
    V -->|失败·带原始报错回传| G
    V --> E[SQLite 只读沙箱执行<br/>URI mode=ro + authorizer + 超时]
    E -->|失败·带原始报错回传| G
    E --> P{空结果且 confidence 低?}
    P -->|是，预算内| G
    P -->|否| A[答案摘要<br/>fast model / 本地模板]
    A --> OUT[PipelineResult<br/>答案 · SQL · 尝试轨迹 · token/成本]
    OUT --> LS[(学习库 JSONL)]
```

自我修复循环**硬上限 3 次**（研究共识：更多轮次导致过度修正），每次反馈携带
逐字错误文本与错误类别（`validation_error` / `execution_error` / `timeout` /
`empty_result`）。

## 快速开始

```bash
# 1. 安装（uv 或 pip）
uv sync                       # 或: pip install -e .

# 2. 配置后端（二选一，见 .env.example）
cp .env.example .env          # A: ANTHROPIC_API_KEY=sk-ant-...（默认）
                              # B: TEXT2SQL_PROVIDER=opencode + OPENCODE_API_KEY=...（免费档）

# 3. 生成确定性示例库（200 客户 / 150 商品 / 800 订单，seed=42 可复现）
uv run text2sql init-db

# 4. 提问
uv run text2sql ask "今年每个月的销售额是多少？"
uv run text2sql ask "Which products have never been bought by VIP customers?" --json
uv run text2sql ask "查询最贵的5件商品" --no-execute   # 仅生成+校验，不执行
```

### 双后端

| 后端 | 配置 | 说明 |
|---|---|---|
| `anthropic`（默认） | `ANTHROPIC_API_KEY` | 官方 SDK；结构化输出 + adaptive thinking + prompt caching |
| `opencode` | `TEXT2SQL_PROVIDER=opencode`<br>`OPENCODE_API_KEY` | OpenAI 兼容网关；免费档实测可用模型：`laguna-s-2.1-free`（生成+摘要）、`nemotron-3-ultra-free`（更强但时延方差大）；内置瞬时错误重试 |

两后端共享同一客户端接口，切换只改环境变量，流水线零改动。

### 输出示例

```text
答案: 共有 82 位 VIP 或 PLUS 客户。

SQL: SELECT COUNT(*) FROM customers WHERE segment IN ('vip', 'plus') LIMIT 200

耗时 6.3s · 尝试 1 次 · tokens 3841 · 成本 ≈ $0.0142
```

## 安全模型（三层只读防线）

| 层 | 机制 | 拦截 |
|---|---|---|
| 1 | SQLite URI `file:...?mode=ro` | 物理只读打开数据库文件 |
| 2 | sqlglot 静态校验 | 非 SELECT（INSERT/UPDATE/DELETE/DDL/PRAGMA…）、多语句、幻觉表名/列名一律拒绝；缺失时自动注入 `LIMIT` |
| 3 | `sqlite3` authorizer 白名单 | 运行期仅放行 SELECT/READ/FUNCTION，其余逐操作拒绝 |

另有行数上限（默认 200）与 progress-handler 超时（默认 30s）兜底。
标识符校验对齐 SQLite 语义：CTE/派生表输出列、GROUP BY 引用 SELECT 别名均合法，
不会误杀模型常写的有效 SQL。

## 项目结构

```
src/text2sql_agent/
  config.py      # .env 加载 + TEXT2SQL_* 环境变量覆盖 + AgentConfig
  schema.py      # PRAGMA 内省 → DatabaseCatalog → M-Schema 渲染（XiYan 风格）
  linking.py     # 词法 schema linking：表×3 列×2 注释×1 打分 + FK 一跳扩展
  retriever.py   # BM25 few-shot 检索（DAIL-SQL 式问题相似度）
  llm.py         # Anthropic SDK 封装：结构化输出/缓存/流式/用量台账
  generator.py   # SQL 生成 prompt（校准提示 C3 式）+ 四类修复反馈
  validator.py   # sqlglot 防火墙（见上）
  executor.py    # 只读沙箱执行器
  summarizer.py  # 结果→自然语言（空结果零调用本地模板）
  learnings.py   # 学习库：成功问答回流 few-shot 池（Dash 模式）
  pipeline.py    # 编排器：有界自修复状态机
  cli.py         # text2sql ask | init-db | eval
data/
  catalog.json   # 双语列注释（Evidence 注入）
  glossary.md    # 业务术语权威口径（VIP客户→segment='vip' 等）
  few_shot.jsonl # 10 条已验证双语种子示例
eval/
  questions.jsonl        # 40 题（zh/en 各 20，难度 simple×12/moderate×16/challenging×12）
  run_eval.py            # 多重集执行准确率评测器
scripts/
  make_sample_db.py      # 确定性样例库生成器
  build_eval_set.py      # 评测集作者工具（gold 当场验证）
tests/                   # 120 项测试（TDD 全程）
research/                # 五份前沿调研报告
docs/superpowers/plans/  # 实施计划书
```

## 评测

```bash
# gold 自检（不调 API，秒级）
uv run python -m eval.run_eval --dry-run

# 完整基线（真实 API，40 题 × ≤3 次尝试）
uv run text2sql eval --tag baseline --out eval/EVALUATION.md

# 免费档限速环境：题目间加间隔，429 自动等待分钟级退避
uv run text2sql eval --tag baseline --pace-s 10
```

协议采用**执行比对而非字符串比对**：浮点规范化（`1.0 == 1.00 == 1`）、多重集语义
（题目声明 `requires_order` 时才比对顺序）、gold 先行自检且 authoring bug 整体
fail-fast。报告含环境面板、总分面板、难度×语言交叉表与逐题失败剖析。

> 免费档注意：OpenCode Zen 免费池有**每日请求上限（约 200 次/日，滚动 24 小时窗口）**
> ——`FreeUsageLimitError` 即此配额耗尽，秒/分钟级退避无效（客户端已做 fail-fast，
> 直接提示等重置）。评测约消耗 90–120 次请求（40 题 × 生成+摘要+修复），一天内
> 完整跑两次基线就会触顶。临时性 503 / 每分钟限速另有分钟级退避（20s/45s）处理。
> 详见 [zen 文档](https://opencode.ai/docs/zen/)与
> [issue #33318](https://github.com/anomalyco/opencode/issues/33318)、
> [issue #16844](https://github.com/anomalyco/opencode/issues/16844)。

## 设计决策（详见 PLAN.md / research/）

- **手写工作流 > agent 框架**：流水线固定、步骤可枚举时，LangGraph/LlamaIndex 只增加抽象税；
  控制流全部在 `pipeline.py` 一个文件里可读可测。
- **confidence 为枚举非数值**：结构化输出不支持数值区间约束，`high/medium/low`
  同时驱动"空结果是否值得修复"策略。
- **空结果 ≠ 成功**：低置信度空结果触发修复轮（预算内），高置信度信任之——
  来自 BIRD 分析的错误信号研究。
- **学习闭环**：成功 question→SQL 对持久化后回流 BM25 语料，随使用越来越准。

## License

MIT
