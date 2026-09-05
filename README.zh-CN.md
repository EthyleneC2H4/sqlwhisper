<div align="center">

# 🗣️ sqlwhisper 💾

**SQLite Text-to-SQL 学习实验室。**

自然语言输入；经过校验的只读 SQL、可检查的执行轨迹与基于结果的回答输出。

[English](./README.md) | 简体中文

![Python](https://img.shields.io/badge/python-3.10%2B-blue)
![License](https://img.shields.io/badge/license-MIT-green)
![Dialect](https://img.shields.io/badge/dialect-SQLite-lightgrey)

</div>

sqlwhisper 让三种模式共用同一套上下文与 SQL 安全服务：

| 模式 | 行为 | 安装 |
|---|---|---|
| `workflow` | 固定的链接 → 生成 → 校验 → 执行 → 修复流程；默认模式。 | `uv sync` |
| `agent` | 模型原生工具调用驱动的有界循环，共六个数据库工具。 | `uv sync` |
| `langgraph` | 用 LangGraph `StateGraph` 编排同一组决策与工具步骤。 | `uv sync --extra langgraph` |

本项目用于本地可控学习实验，支持 SQLite、Anthropic 与 OpenAI 兼容的
OpenCode 端点。仓库不发布未经明确 API 运行得到的在线模型准确率基线。

## 从源码仓库运行

支持的使用方式是源码 checkout。Python wheel 只包含包代码，不包含 `data/`、
`eval/` 或仓库脚本。

```bash
git clone https://github.com/EthyleneC2H4/sqlwhisper.git
cd sqlwhisper
uv sync
cp .env.example .env
# 在 .env 中填入所选 provider 的 API key。

uv run sqlwhisper init-db
uv run sqlwhisper ask "VIP 客户一共有多少位？"
```

已有 `.env` 会继续生效：CLI 会加载它，但不会覆盖进程中已经存在的环境变量。
默认电商配置指向 `data/ecommerce.db`、`data/catalog.json`、
`data/glossary.md`、`data/few_shot.jsonl` 与 `data/learnings.jsonl`。

比较模式时应显式指定：

```bash
uv run sqlwhisper ask "销售额最高的 5 个商品" --mode workflow
uv run sqlwhisper ask "销售额最高的 5 个商品" --mode agent --trace trace.json

uv sync --extra langgraph
uv run --extra langgraph sqlwhisper ask "销售额最高的 5 个商品" \
  --mode langgraph --trace trace.json
```

`agent` 与 `langgraph` 要求所选 provider 和模型支持原生工具调用。如果模型不支持，
sqlwhisper 会明确失败，不会静默改用文本生成模拟工具循环。

## 上下文清单与 Chinook

上下文清单把知识绑定到一个数据库：

```json
{
  "database_id": "chinook",
  "db_path": "chinook.db",
  "catalog_path": "catalog.json",
  "glossary_path": "glossary.md",
  "few_shot_path": "few_shot.jsonl",
  "learnings_path": "learnings.jsonl"
}
```

清单内路径相对清单所在目录解析。`database_id` 与 `db_path` 必填；catalog、
glossary、few-shot 与 learnings sidecar 可以缺省。manifest、catalog、glossary 和
few-shot 文件各限 1 MiB；memory 限 8 MiB 与 10,000 条非空审计记录；Agent 读取还共用
当前运行的剩余截止时间。电商演示使用上面的配置默认值；Chinook 提供现成清单
`data/chinook/context.json`。

仓库已经包含固定版本的 Chinook SQL fixture。可以离线生成数据库并使用完整上下文：

```bash
uv run python scripts/setup_chinook.py
uv run sqlwhisper ask "哪位艺术家的专辑最多？" \
  --context data/chinook/context.json --mode workflow
```

生成脚本会校验压缩文件与解压 SQL 的 SHA-256，在临时 SQLite 文件中建库，运行完整性与
外键检查，再原子写入 `data/chinook/chinook.db`。目标已存在时必须显式传 `--force`。

`--db PATH` 只是调试覆盖，不能与 `--context` 同时使用；裸的非演示数据库不会继承
电商 sidecar。

## Agent 工具、预算与输出

工具模式提供 `list_tables`、`get_schema`、`search_context`、`search_values`、
`submit_sql`、`finish`。宿主程序校验结构化参数、拒绝连续重复调用、按实时 schema
校验标识符，并通过与 `workflow` 相同的只读 SQLite 服务执行。

Agent 默认总预算为 8 次模型决策、12 次工具调用、3 次 SQL 提交与 120 秒（含重试）。
Schema 上下文上限为 12,000 字符。总列数不超过 50 时包含全部表；更宽 schema 以词法
得分最高的 3 张表为起点，再补齐连接这些种子表的最短路径。未完成时，结果会记录触发
终止的预算或原因。

常用控制项：

```bash
uv run sqlwhisper ask "..." --no-values
uv run sqlwhisper ask "..." --no-execute --trace trace.json
uv run sqlwhisper ask "..." --json
uv run sqlwhisper ask "..." --summary llm
```

`--no-values` 会在 Agent 模式移除 `search_values`。`--no-execute` 也会移除值检索；
`submit_sql` 只校验不执行，`finish` 只返回已校验 SQL，不对数据库内容作事实陈述。
`--trace` 写出公开的模型/工具事件、耗时、结果、所选表与来源、用量；不包含隐藏推理或
provider 私有推理内容。

默认回答是确定性的本地结果渲染。`--summary llm` 可追加基于实际结果行的模型润色；
润色失败时仍保留本地回答。Token 取自 provider 用量。只有本地价格表已知的模型才估算
费用；未知模型显示 `未知`/`null`，不会猜价。

## 经审核的记忆

成功运行产生的记录先以 `unverified` 追加保存。人工批准前不会进入检索；批准记录还必须
匹配当前 `database_id` 与实时 schema fingerprint。批准操作是 append-only 审核事件，
并绑定原记录内容摘要；编辑已批准内容会使批准失效。缺少必要作用域或审核数据的旧记录
继续视为未验证。

```bash
uv run sqlwhisper memory list --context data/chinook/context.json
uv run sqlwhisper memory approve RECORD_ID --context data/chinook/context.json
uv run sqlwhisper memory reject RECORD_ID --context data/chinook/context.json
```

审核命令不需要 API key。批准时会根据当前 schema 重新校验 SQL。评测禁用实时学习文件；
只有显式的不可变 `--memory-snapshot FILE` 才能向评测提供已审核记忆。有效快照应完整复制
JSONL 审计流，包括审核事件。

## 评测

默认电商集和 Chinook 集都包含 40 条中英配对问题。API 调用前先自检全部 gold SQL。
预测从模型原始 `raw_sql` 重新计分，不使用运行时追加的 `LIMIT`；评测行数上限为 10,000，
任何截断结果都不能通过。结果按多重集比较，只有题目明确要求时才比较顺序。Agent 模式
还必须成功调用 `finish`；失败运行的最后一条 SQL 即使碰巧正确，也不能获得 EX 分数。

```bash
uv run sqlwhisper eval --dry-run
uv run --extra langgraph sqlwhisper eval \
  --context data/chinook/context.json \
  --eval-set eval/chinook_questions.jsonl \
  --modes workflow agent langgraph \
  --summary local \
  --tag chinook-all-modes
```

每次在线评测创建独立的 `eval/runs/<run-id>/`。`results.jsonl` 每题追加并立即刷新；
`metadata.json` 保存输入哈希、脱敏配置、模型、进度和中断状态；`comparison.json` 保存
每种模式的指标，以及逐题状态、schema recall、修复数、模型调用数和工具调用数。逐条工件
同时保存模型 `raw_sql` 与实际通过校验并执行的 SQL。完整运行还生成包含逐模式和逐题
对比表的 `report.md`。键盘中断或额度耗尽时，增量结果与中断 metadata/comparison 仍会保留。
`--out PATH` 是兼容副本，只在完整运行后发布。

指标包括执行准确率（EX）、可执行率、schema recall、修复率、模型/工具调用数、token、时延，以及
价格已知时的费用。三个可控实验的命令见 [`docs/experiments.md`](docs/experiments.md)。

## 安全与目录

生成 SQL 始终按不可信输入处理：`sqlglot` 限制为一条只读查询并校验标识符；SQLite
以 `mode=ro` 打开，启用 authorizer、超时和行数上限。三种模式都保留这些保护。

```text
src/text2sql_agent/  workflow、agent、工具、上下文、校验和 provider
data/                电商上下文与固定版本的 Chinook fixture/context
eval/                双语评测集与可复现评测器
scripts/             确定性数据库生成脚本
research/            有日期的外部调研与本地设计解释
docs/experiments.md  可控实验命令
PLAN.md              当前范围、架构与决策
tests/               离线回归测试
```

评测还会将种子示例冻结为运行目录中的 `few_shot.jsonl`，排除所选完整测试集包含的
场景及其翻译；`--limit` 不会缩小场景排除范围。metadata 的 `few_shot_filter` 记录排除
数量和场景 ID。这样消除了电商旧示例中的两类场景重合，原题目与正常 `ask` 使用的
示例仍然保留。自定义数据集也应统一标注 `scenario_id`。

## 离线验证

```bash
uv run --extra langgraph pytest -q -m "not api"
uv run sqlwhisper eval --dry-run
uv run sqlwhisper eval --dry-run \
  --context data/chinook/context.json --eval-set eval/chinook_questions.jsonl
```

先按上文命令生成 Chinook。测试使用脚本化模型与临时 SQLite 数据库，无需 API key；
安装 LangGraph 扩展后，等价性测试会运行真实的图编排。真实模型评测需另行显式运行。

## 许可证

[MIT](LICENSE)
