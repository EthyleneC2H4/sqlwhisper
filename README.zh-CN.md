<div align="center">

# 🗣️ sqlwhisper 💾

**把数据"低语"出来。**

SQLite Text-to-SQL 学习项目——自然语言进，经过校验的只读 SQL 与自然语言答案出。
手写工作流，零 agent 框架，完整控制流便于阅读和调试。

[English](./README.md) | 简体中文

![Python](https://img.shields.io/badge/python-3.10%2B-blue)
![Tests](https://img.shields.io/badge/tests-passing-brightgreen)
![License](https://img.shields.io/badge/license-MIT-green)
![Framework](https://img.shields.io/badge/agent%20framework-none-orange)
![Dialect](https://img.shields.io/badge/dialect-SQLite-lightgrey)

</div>

---

## 为什么是 sqlwhisper？

大多数 Text2SQL 演示止步于"LLM 写出了 SQL"。sqlwhisper 把这些 SQL 当作
**不可信输入**：每个标识符在执行前都要对照实时 schema 做白名单校验，
每条查询都跑在只读沙箱里，有界自纠错循环把真实报错回传给模型，
而不是祈祷它下一次写对。

本仓库主要用于学习和实验：流水线保持显式、容易追踪，同时保留在本地 SQLite
数据库上运行模型生成查询时所需的实用安全机制。

| | |
|---|---|
| 🧭 **确定性流水线** | 链接 → 检索 → 生成 → 校验 → 执行 → 摘要。控制流集中在一个可读文件里，不交 LangGraph/LlamaIndex 的抽象税。 |
| 🛡️ **幻觉防火墙** | sqlglot 静态校验：仅 SELECT、标识符白名单——按 SQLite 自身的作用域语义解析（CTE、派生表、UNION 分支、输出别名）。 |
| 🔒 **沙箱执行** | `mode=ro` URI 连接 + SQLite authorizer 回调 + 语句超时 + 自动 `LIMIT` 注入。 |
| 🔁 **有界自修复** | ≤3 次尝试；校验错误、执行错误、超时、空结果乃至不可用的 LLM 响应，全部以结构化修复提示回传。 |
| 📚 **实验性学习** | 成功的 question→SQL 对可作为启发式样本回流 BM25 检索；这不是模型训练，也不保证答案会变得更好。 |
| 🌐 **真双语** | 中/英提问皆可；CJK 词法链接 + 与提问语言匹配的回答。 |
| 🔌 **双后端** | Anthropic（默认）或任意 OpenAI 兼容网关（OpenCode Zen），同一个鸭子类型接口。 |

## 架构

```mermaid
flowchart LR
    Q[自然语言问题] --> L[词法 Schema Linking<br/>CJK 二元组]
    L --> S[M-Schema 渲染<br/>+ 业务术语表 Evidence]
    Q --> R[BM25 Few-shot 检索<br/>含学习库成功案例]
    S --> G[结构化输出生成<br/>SQL + confidence + assumptions]
    R --> G
    G --> V[sqlglot 静态校验<br/>仅 SELECT / 标识符白名单 / LIMIT]
    V -->|失败 · 原始报错回传| G
    V --> E[只读沙箱执行<br/>URI mode=ro + authorizer + 超时]
    E --> A[接地答案摘要]
```

## 快速开始

推荐从源码仓库使用 [`uv`](https://docs.astral.sh/uv/) 运行：

```bash
# 安装锁定的依赖
uv sync

# 生成演示电商数据库（确定性种子）
uv run sqlwhisper init-db

# 提问——中英文皆可
uv run sqlwhisper ask "VIP 客户一共有多少位？"
```

```text
答案：VIP 客户一共有 23 位。
SQL:   SELECT COUNT(*) FROM customers WHERE segment = 'vip' LIMIT 200
耗时 6.2s · 尝试 1 次 · tokens 1,240 · 成本 ≈ $0.0000
```

其他命令：

```bash
uv run sqlwhisper ask "Top 5 products by revenue" --json     # 机器可读输出
uv run sqlwhisper ask "..." --no-execute                     # 只生成并校验，不执行
uv run sqlwhisper eval --dry-run                             # gold 自检，零 API 调用
```

仓库内置的 catalog、glossary、few-shot 示例与评测集都描述 `init-db` 创建的演示电商 schema。`ask --db PATH` 只适合对兼容 schema 做调试覆盖；若要使用其他 schema，还需同步更新相关上下文文件。本学习项目不保证任意 SQLite 数据库可直接替换使用。

在 `.env` 中配置后端（见 [.env.example](.env.example)）：

```bash
# Anthropic（默认）
ANTHROPIC_API_KEY=sk-ant-...

# —— 或 —— OpenCode Zen 免费档（OpenAI 兼容）
TEXT2SQL_PROVIDER=opencode
OPENCODE_API_KEY=...
TEXT2SQL_MAIN_MODEL=laguna-s-2.1-free
TEXT2SQL_FAST_MODEL=laguna-s-2.1-free
```

## 一个问题的完整旅程

1. **Schema 链接** — CJK 二元组词法匹配挑出相关表；列数低于预算时注入全量 schema。
2. **上下文组装** — M-Schema 渲染 + 业务术语表（"VIP 客户 → `segment='vip'`"）+ BM25 top-k few-shot（语料库 ∪ 学习库）。
3. **结构化生成** — 单次调用，JSON-schema 约束输出 `{sql, confidence, assumptions[], tables_used[]}`；小模型的形状滑坡被诚实兜底（缺 confidence ⇒ `low`）。
4. **静态校验** — 解析（SQLite 方言）→ 恰一条语句 → 仅 SELECT → 按 SQLite 作用域语义做标识符白名单：CTE 输出（含别名引用）、派生表输出、复合 SELECT 分支、GROUP BY/HAVING/ORDER BY 别名引用全部理解；幻觉标识符连同精确原因被拒绝。
5. **沙箱执行** — 只读连接、authorizer 白名单、超时、行数上限；缺省时自动注入 `LIMIT 200`。
6. **有界自纠错** — 失败以结构化提示回传下一轮（`validation_error` / `execution_error` / `timeout` / `empty_result` / `response_error`），携带逐字错误文本；研究共识将预算封顶在 3 次。
7. **接地回答** — 摘要只允许引用结果集中出现的数字；润色调用失败时降级为确定性渲染，成功执行的结果永不丢失。
8. **实验性学习** — 开启时，成功对写入 `data/learnings.jsonl` 并在下次检索时复用。该启发式可能强化错误样本，需要可复现结果时应检查或关闭它。

## 配置参考

| 环境变量 | 默认值 | 用途 |
|---|---|---|
| `TEXT2SQL_PROVIDER` | `anthropic` | `anthropic` 或 `opencode` |
| `ANTHROPIC_API_KEY` | – | Anthropic 路径必需 |
| `OPENCODE_API_KEY` | – | provider = `opencode` 时必需 |
| `TEXT2SQL_OPENCODE_BASE_URL` | `https://opencode.ai/zen/v1` | OpenAI 兼容端点 |
| `TEXT2SQL_MAIN_MODEL` | `claude-opus-5` | SQL 生成模型 |
| `TEXT2SQL_FAST_MODEL` | `claude-haiku-4.5` | 答案润色模型 |
| `TEXT2SQL_MAX_ATTEMPTS` | `3` | 自纠错预算 |
| `TEXT2SQL_MAX_ROWS` | `200` | 单查询硬性行数上限 |
| `TEXT2SQL_QUERY_TIMEOUT_S` | `30` | 语句超时 |
| `TEXT2SQL_FEW_SHOT_K` | `3` | 每题检索示例数 |
| `TEXT2SQL_DB_PATH` | `data/ecommerce.db` | 目标数据库 |
| `TEXT2SQL_ENABLE_LEARNING` | `true` | 是否读写实验性学习库 |

## 安全模型

| 层 | 机制 |
|---|---|
| 生成契约 | system prompt 禁止变更语句；输出约束为单条 SELECT |
| 静态校验 | sqlglot：单语句、仅 SELECT、标识符白名单、禁 `INTO` |
| 执行监牢 | SQLite `mode=ro` URI + `set_authorizer` 白名单 + 超时 + 自动 LIMIT |

纵深防御：即使恶意语句侥幸通过校验，authorizer 也会在 C 层拒绝写入、ATTACH 和 PRAGMA。

## 评测

40 道题（中/英 × simple/moderate/challenging）跑在确定性的 seed-42 电商库上，
按**多重集执行准确率**打分——比对结果集而非字符串；数值规范化，NULL 与文本保持类型区分；
仅当题目要求顺序时才比对顺序；gold 先行自检，authoring bug 整体 fail-fast。
评测会关闭学习库，避免题目之间以及本地历史运行对结果造成污染。

```bash
uv run sqlwhisper eval --dry-run          # 仅 gold 自检，不调 API
uv run sqlwhisper eval --tag local-run    # 完整运行 → eval/EVALUATION.md
```

Markdown 报告和 `results.jsonl` 都是被忽略的本地生成物，不作为仓库维护的正式 baseline。
OpenCode 返回 `FreeUsageLimitError` 时，评测会立即以退出码 2 终止并保留已有输出。
试用有速率限制的后端时可通过 `--pace-s` 控制题目间隔。

## 项目结构

```text
src/text2sql_agent/
  pipeline.py        # 编排器：全部控制流
  linking.py         # CJK 词法 schema 链接
  retriever.py       # BM25 few-shot（含学习库）
  generator.py       # 结构化输出 prompt 与修复轮
  validator.py       # sqlglot 幻觉防火墙
  executor.py        # 只读沙箱执行
  summarizer.py      # 接地回答 + 本地兜底
  learnings.py       # 成败记录，回流检索
  llm.py             # Anthropic + OpenAI 兼容客户端、重试
  config.py          # pydantic 设置与 .env 加载
  cli.py             # ask / init-db / eval
eval/
  questions.jsonl    # 40 道双语题，机器验证过的 gold
  run_eval.py        # 多重集执行准确率评测器
scripts/
  build_eval_set.py  # 场景表 + gold 当场验证
research/            # 支撑设计取舍的五份调研报告
PLAN.md              # 架构决策、里程碑、已知取舍
tests/               # 离线回归测试套件
```

## 设计决策（速览）

- **手写工作流 > agent 框架** —— 步骤可枚举时，读得懂的状态机胜过调得动的图。
- **confidence 是枚举不是数值** —— 结构化输出无法约束数值区间，且枚举直接驱动空结果修复策略。
- **空结果 ≠ 成功** —— 低置信度空结果触发修复轮；高置信度信任之。
- 完整论证、调研引文与已接受的低危取舍清单见 [PLAN.md](PLAN.md) 与 [research/](research/)。

## License

[MIT](LICENSE)
