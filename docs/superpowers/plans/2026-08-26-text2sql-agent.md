# Text2SQL Agent 实施计划（Implementation Plan）

> **历史文档（内容已过时）**：本文件保留最初实施过程与未回填的 checkbox，仅供追溯，
> 其中“生产级”、依赖限制、后端与输出产物等描述不再代表当前规范。请以仓库根目录的
> [`README.zh-CN.md`](../../../README.zh-CN.md) 和 [`PLAN.md`](../../../PLAN.md) 为准。

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans (本会话内联执行) 或 superpowers:subagent-driven-development 逐任务实施。Steps 使用 checkbox (`- [ ]`) 跟踪。

**Goal:** 构建一个生产级 Python Text2SQL Agent：自然语言（中/英）→ 经校验的只读 SQL → 执行 → 自纠错 → 中文/英文自然语言答案，并附带双语评测集与评测脚本。

**Architecture:** 确定性 workflow（非自由 agent）：intent/linking → few-shot 检索 → Claude 结构化输出生成 SQL → sqlglot 静态校验 → SQLite 只读沙箱执行 → 有界自纠错循环（≤3 次尝试，错误原文回喂）→ 答案总结。全部编排为手写状态机，不引入任何 agent 框架。

**Tech Stack:** Python 3.12 · uv · anthropic (官方 SDK) · sqlglot · pydantic v2 · pytest · sqlite3 (stdlib)

**Spec:** 本计划依据 `research/01..05` 五份调研报告制定；选型裁决见 `research/04-agent-framework-choice.md`，LLM 决策见 `research/05-llm-selection-and-production.md`。

## Global Constraints

- Python ≥3.10（本机 3.12）；包管理一律 `uv`
- 运行时依赖**仅限**：`anthropic`、`sqlglot`、`pydantic`（禁止 langchain/langgraph/llama-index/dspy/smolagents/pydantic-ai/openai 兼容层）
- LLM 一律走官方 `anthropic` SDK；默认模型 `claude-opus-5`（可配置），轻量环节 `claude-haiku-4.5`；thinking 用 `thinking={"type":"adaptive"}`；高 max_tokens 必须流式 + `.get_final_message()`；凭据仅从 `ANTHROPIC_API_KEY` 环境变量读取，绝不硬编码
- ⚠️ assistant prefill 在新模型上已移除（返回 400）——不得使用
- 数据库访问**只读**：SQLite URI `mode=ro` + authorizer 白名单双保险；单测全部离线（mock LLM），真实 API 测试需 `TEXT2SQL_RUN_API_TESTS=1` 显式开启
- 自纠错硬上限：总尝试次数 ≤3（含首次）——研究结论 >3 会过度纠正
- 提交信息用 conventional commits（feat:/fix:/test:/docs:/chore:）
- 每个 Task 结束时全量测试必须绿

---

### Task 1: 项目脚手架与配置模块

**Files:**
- Create: `pyproject.toml`, `.gitignore`, `.env.example`, `src/text2sql_agent/__init__.py`, `src/text2sql_agent/config.py`
- Test: `tests/test_config.py`

**Interfaces:**
- Produces:
  - `AgentConfig(BaseModel)` 字段：`db_path: Path = Path("data/ecommerce.db")`、`catalog_path: Path = Path("data/catalog.json")`、`glossary_path: Path = Path("data/glossary.md")`、`few_shot_path: Path = Path("data/few_shot.jsonl")`、`learnings_path: Path = Path("data/learnings.jsonl")`、`main_model: str = "claude-opus-5"`、`fast_model: str = "claude-haiku-4.5"`、`max_gen_tokens: int = 16384`、`max_summary_tokens: int = 2048`、`max_total_attempts: int = 3`、`repair_on_empty_result: bool = True`、`query_timeout_s: float = 30.0`、`max_rows: int = 200`、`always_limit: bool = True`、`few_shot_k: int = 3`、`full_schema_column_budget: int = 50`、`enable_thinking: bool = True`
  - `AgentConfig.from_env(env: Mapping[str,str] | None = None) -> AgentConfig`：读 `ANTHROPIC_API_KEY`、`TEXT2SQL_MAIN_MODEL`、`TEXT2SQL_FAST_MODEL`、`TEXT2SQL_DB_PATH`、`TEXT2SQL_MAX_ATTEMPTS`（int，非法值忽略）、`TEXT2SQL_MAX_ROWS`
  - `load_dotenv(path: Path) -> None`：极简 .env 解析（KEY=VALUE、# 注释、空行跳过、`os.environ.setdefault` 不覆盖已有环境变量）
  - `has_api_key() -> bool`

- [ ] **Step 1**: `git init` + 写 `.gitignore`（`.venv/`、`__pycache__/`、`.env`、`*.pyc`、`.pytest_cache/`、`dist/`、`.claude/`）
- [ ] **Step 2**: `uv init --package` 风格手写 `pyproject.toml`：

```toml
[project]
name = "text2sql-agent"
version = "0.1.0"
description = "Production-grade Text2SQL agent: NL -> validated read-only SQL -> self-correction -> natural-language answer"
requires-python = ">=3.10"
dependencies = ["anthropic>=0.40", "sqlglot>=25.0", "pydantic>=2.7"]

[project.scripts]
text2sql = "text2sql_agent.cli:main"

[dependency-groups]
dev = ["pytest>=8.0"]

[build-system]
requires = ["hatchling"]
build-backend = "hatchling.build"

[tool.hatch.build.targets.wheel]
packages = ["src/text2sql_agent"]

[tool.pytest.ini_options]
testpaths = ["tests"]
markers = ["api: tests that call the real Anthropic API (skipped unless TEXT2SQL_RUN_API_TESTS=1)"]
```

（版本下限在 `uv add` 后以实际解析结果修订）
- [ ] **Step 3**: `uv add anthropic sqlglot pydantic && uv add --group dev pytest`
- [ ] **Step 4**: 写失败测试 `tests/test_config.py`：

```python
from text2sql_agent.config import AgentConfig, load_dotenv

def test_defaults():
    cfg = AgentConfig()
    assert cfg.main_model == "claude-opus-5"
    assert cfg.fast_model == "claude-haiku-4.5"
    assert cfg.max_total_attempts == 3
    assert cfg.always_limit is True

def test_from_env_overrides():
    cfg = AgentConfig.from_env({"TEXT2SQL_MAIN_MODEL": "claude-sonnet-5",
                                "TEXT2SQL_MAX_ATTEMPTS": "2",
                                "TEXT2SQL_MAX_ROWS": "50"})
    assert cfg.main_model == "claude-sonnet-5"
    assert cfg.max_total_attempts == 2
    assert cfg.max_rows == 50

def test_from_env_ignores_garbage():
    cfg = AgentConfig.from_env({"TEXT2SQL_MAX_ATTEMPTS": "not-a-number"})
    assert cfg.max_total_attempts == 3

def test_load_dotenv_does_not_override_existing(tmp_path, monkeypatch):
    f = tmp_path / ".env"; f.write_text("FOO_TEST=from_file\n# comment\n\nBAR=x=y\n")
    monkeypatch.setenv("FOO_TEST", "already")
    load_dotenv(f)
    import os
    assert os.environ["FOO_TEST"] == "already"
```

- [ ] **Step 5**: 运行确认失败（ModuleNotFoundError）→ 实现 `config.py` → 测试通过
- [ ] **Step 6**: 写 `.env.example`（`ANTHROPIC_API_KEY=` 占位注释说明勿提交）并 Commit：`chore: scaffold project with config module`

---

### Task 2: 示例数据库生成器

**Files:**
- Create: `scripts/make_sample_db.py`, `data/catalog.json`, `data/glossary.md`
- Test: `tests/test_sample_db.py`

**Interfaces:**
- Produces: `build_db(out_path: Path, seed: int = 42) -> None`（幂等：先删后建）。库结构（26 列，触发全量 schema 注入路径）：

```sql
customers(customer_id PK, name, email UNIQUE, city, signup_date TEXT ISO日期, segment TEXT 'basic'|'plus'|'vip')
categories(category_id PK, name, description)
products(product_id PK, name, category_id FK->categories, price REAL, stock INT, created_at TEXT)
orders(order_id PK, customer_id FK->customers, order_date TEXT, status TEXT pending|shipped|delivered|cancelled, total_amount REAL)
order_items(order_item_id PK, order_id FK->orders, product_id FK->products, quantity INT, unit_price REAL)
```

数据量：customers≈200 / categories=8 / products≈150 / orders≈800 / order_items≈2400；`random.Random(seed)` 全程确定性；city/name 中英混合（北京、上海、Shenzhen…；品名如「无线鼠标 Wireless Mouse」）；order_date 均匀分布在 2024-01-01..2026-07-31；`orders.total_amount` 由 order_items 聚合 UPDATE 回填（cancelled 订单也保留原金额）；建索引 idx_orders_customer、idx_orders_date、idx_items_order、idx_items_product。

- `data/catalog.json`：手工中文列注释（validator/schema 共用的 sidecar，因 SQLite 无列注释）：

```json
{
  "tables": {
    "customers": {"comment": "客户表", "columns": {"segment": "客户等级: basic普通 plus高级 vip尊享", "signup_date": "注册日期"}},
    "orders": {"comment": "订单表", "columns": {"status": "订单状态: pending待发货 shipped已发货 delivered已送达 cancelled已取消", "total_amount": "订单总金额(元)"}}
  }
}
```

（未注释的表/列渲染时省略注释段）
- `data/glossary.md`：业务术语表（Evidence 注入用）：VIP客户→segment='vip'；已取消订单→status='cancelled'；客单价→AVG(total_amount)；热销→按销量 SUM(order_items.quantity) 排序；今年→strftime('%Y','now') 等。

- [ ] **Step 1**: 失败测试：

```python
import sqlite3
from pathlib import Path
from scripts.make_sample_db import build_db

def test_build_deterministic_and_readonly_safe(tmp_path):
    p1, p2 = tmp_path/"a.db", tmp_path/"b.db"
    build_db(p1); build_db(p2)
    c1 = sqlite3.connect(p1).execute(
        "SELECT name,email FROM customers WHERE customer_id=1").fetchone()
    c2 = sqlite3.connect(p2).execute(
        "SELECT name,email FROM customers WHERE customer_id=1").fetchone()
    assert c1 == c2
    n = sqlite3.connect(p1).execute(
        "SELECT COUNT(*) FROM orders o JOIN order_items i ON i.order_id=o.order_id "
        "WHERE ABS(o.total_amount - (SELECT SUM(quantity*unit_price) FROM order_items "
        "WHERE order_id=o.order_id)) > 0.01").fetchone()[0]
    assert n == 0  # total_amount 与明细一致

def test_row_counts(tmp_path):
    p = tmp_path/"x.db"; build_db(p)
    con = sqlite3.connect(p)
    tables = {r[0] for r in con.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'")}
    assert {"customers","categories","products","orders","order_items"} <= tables
    assert con.execute("SELECT COUNT(*) FROM orders").fetchone()[0] >= 500
    # 外键完整性
    assert con.execute("PRAGMA foreign_key_check").fetchall() == []
```

（`scripts` 作为可导入包：放 `scripts/__init__.py`；或改用 `python -m scripts.make_sample_db`，测试里 `sys.path` 处理二选一，执行时定）
- [ ] **Step 2**: 红 → 实现 → 绿；`uv run python -m scripts.make_sample_db --out data/ecommerce.db` 生成正式库
- [ ] **Step 3**: 抽查 5 条手工 SQL 验证数据合理性（各表 COUNT、一个 join、一个聚合）
- [ ] **Step 4**: Commit：`feat: deterministic sample e-commerce database with catalog and glossary`

---

### Task 3: Schema 内省与 M-Schema 渲染

**Files:**
- Create: `src/text2sql_agent/schema.py`
- Test: `tests/test_schema.py`

**Interfaces:**
- Produces:

```python
@dataclass(frozen=True)
class ColumnInfo:  # name, data_type, nullable, default, pk, comment, samples: tuple[str, ...], distinct_count: int
@dataclass(frozen=True)
class TableInfo:   # name, comment, columns: tuple[ColumnInfo,...],
                   # fks: tuple[tuple[col, ref_table, ref_col], ...], row_count: int
@dataclass(frozen=True)
class DatabaseCatalog:
    db_path: Path; tables: dict[str, TableInfo]
    def column_whitelist(self) -> dict[str, set[str]]   # table_lower -> {col_lower}
    def table_names(self) -> set[str]

class SchemaIntrospector:
    def __init__(self, db_path: Path, catalog_path: Path | None = None): ...
    def introspect(self) -> DatabaseCatalog   # 只读连接；每列采样 ≤3 个 DISTINCT 值 + COUNT(DISTINCT)

def render_m_schema(catalog: DatabaseCatalog, tables: Iterable[str] | None = None) -> str
```

- 渲染格式（XiYan M-Schema 方言）：

```
【DB_ID】ecommerce
【Tables】
# customers (客户表)
[(customer_id) INTEGER 主键 客户ID 示例值: 1, 2, 3]
[(city) TEXT NOT NULL 所在城市 示例值: 北京, 上海, Shenzhen]
【Foreign keys】
orders.customer_id = customers.customer_id
```

规则：主键列标 `主键`；无注释列省略注释段；示例值最多 3 个；FK 段仅包含所选表相关边；`tables=None` 表示全部表。
- 内省实现要点：`sqlite_master` 过滤 `sqlite_%`；`PRAGMA table_info` / `PRAGMA foreign_key_list`；采样 SQL `SELECT DISTINCT "col" FROM "t" WHERE "col" IS NOT NULL LIMIT 4`（取前 3）；标识符一律带引号。

- [ ] **Step 1**: 失败测试（对 Task 2 生成的临时库断言）：customers 表存在且 6 列；`customer_id.pk is True`；FK 解析出 `orders.customer_id → customers.customer_id`；渲染文本包含 `【DB_ID】`、`主键`、`【Foreign keys】`、至少一个示例值；`tables={"customers"}` 时输出不含 `orders`；whitelist 键全小写。
- [ ] **Step 2**: 红 → 实现 → 绿。Commit：`feat: schema introspection with M-Schema rendering`

---

### Task 4: 词法 Schema Linker

**Files:**
- Create: `src/text2sql_agent/linking.py`
- Test: `tests/test_linking.py`

**Interfaces:**
- Consumes: `DatabaseCatalog`
- Produces:

```python
def tokenize(text: str) -> list[str]
    # 小写；ASCII 词元 [\w]+ + CJK 字符 bigram（无 jieba 依赖的中文召回方案）
def score_tables(question: str, catalog: DatabaseCatalog) -> dict[str, float]
    # 得分 = Σ 问题词元命中 (表名×3 + 列名×2 + 表注释×1 + 列注释×1)；子串命中记半分
class SchemaLinker:
    def __init__(self, full_budget: int = 50): ...
    def select_tables(self, question: str, catalog: DatabaseCatalog) -> set[str]
        # catalog 总列数 ≤ budget → 全部表
        # 否则：得分>0 的表 + 其一跳 FK 邻居闭包；空集兜底全表
```

- [ ] **Step 1**: 失败测试：`tokenize("查询北京的VIP客户")` 含 `北京` 的 bigram 且含 `vip`；英文问题 "top 5 products by sales" 对 products/orders 得分高于 categories；小库（26 列 < 50）直接返回全部表；构造 60+ 列假 catalog 验证裁剪路径与 FK 邻居闭包。
- [ ] **Step 2**: 红 → 实现 → 绿。Commit：`feat: lexical schema linking with CJK bigrams`

---

### Task 5: Few-shot 检索器（BM25）

**Files:**
- Create: `src/text2sql_agent/retriever.py`, `data/few_shot.jsonl`（≥8 条种子示例，覆盖 join/聚合/时间窗/top-N/取消单等模式，question 为中文为主附 1–2 条英文，SQL 对准 ecommerce 库）
- Test: `tests/test_retriever.py`

**Interfaces:**
- Produces:

```python
@dataclass(frozen=True)
class Example: question: str; sql: str; source: str = "seed"   # seed|learned
class BM25Index:
    def __init__(self, k1: float = 1.5, b: float = 0.75): ...
    def add(self, doc_tokens: list[str]) -> int          # 返回 doc_id
    def search(self, query_tokens: list[str], k: int) -> list[tuple[int, float]]
class FewShotRetriever:
    def __init__(self, paths: Sequence[Path]): ...        # 合并多个 jsonl（seed + learnings）
    def retrieve(self, question: str, k: int = 3) -> list[Example]  # 归一化后完全相同的问题跳过
```

jsonl 行格式：`{"question": "...", "sql": "...", "source": "seed"}`。
- [ ] **Step 1**: 失败测试：BM25 手算一个 2-doc 语料的相关性排序正确；retrieve 对「去年每个月的销售额」类问题把时间窗示例排进前 3；重复问题去重；文件不存在时抛 `FileNotFoundError`。
- [ ] **Step 2**: 红 → 实现 → 编写 `data/few_shot.jsonl` 种子（每条 SQL 必须先在 ecommerce.db 上人工跑通再入库）→ 绿。Commit：`feat: BM25 few-shot retriever with bilingual seed pool`

---

### Task 6: Anthropic LLM 客户端封装

**Files:**
- Create: `src/text2sql_agent/llm.py`
- Test: `tests/test_llm.py`（全 mock；另加 `@pytest.mark.api` 真实冒烟一条）

**Interfaces:**
- Produces:

```python
class LLMError(Exception); class LLMRefusalError(LLMError); class LLMTruncatedError(LLMError); class LLMBadJSONError(LLMError)

@dataclass
class UsageLedger:   # input_tokens/output_tokens/cache_read/cache_creation/calls 累加器
    def add_message(self, message) -> None       # 从 response.usage 提取
    def cost_usd(self) -> float                  # 按 PRICE_TABLE 单价估算
PRICE_TABLE: dict[str, tuple[float, float]]      # model -> (in $/MTok, out $/MTok)：opus-5 (5,25) sonnet-5 (3,15) haiku-4.5 (1,5)

class ClaudeClient:
    def __init__(self, api_key: str | None = None)  # None→SDK 默认读 env；测试注入 FakeAnthropic
    usage: UsageLedger
    def generate_json(self, *, model: str, system: str, messages: list[dict],
                      json_schema: dict, max_tokens: int, thinking: bool = True,
                      cache_system: bool = True) -> dict
        # output_config.format=json_schema 结构化输出；system 以 cache_control ephemeral 块传入
        # thinking=True → thinking={"type":"adaptive"}；长输出走 messages.stream + get_final_message()
        # stop_reason=="refusal"→LLMRefusalError；=="max_tokens"→LLMTruncatedError
        # 文本容错 strip ```json fences 后 json.loads，失败→LLMBadJSONError
    def generate_text(self, *, model: str, system: str, messages: list[dict],
                      max_tokens: int, thinking: bool = False) -> str
```

- [ ] **Step 1**: **强制前置**——Read claude-api 技能 `{lang}/python/` 文档核对以下绑定的精确签名后再写代码：结构化输出参数名（`output_config.format` vs 别名）、`messages.stream(...)` 上下文管理器、`usage.cache_read_input_tokens` 字段名、typed exceptions。技能文档与训练记忆冲突时以文档为准。
- [ ] **Step 2**: 失败测试：注入 `FakeAnthropic`（返回预置 Message 形状对象）断言：请求 kwargs 含 adaptive thinking 与 json schema；usage 正确累加（含 cache_read）；refusal/max_tokens 映射到专用异常；带 fence 的文本能解析；cost 计算数值正确。
- [ ] **Step 3**: 红 → 实现 → 绿。Commit：`feat: anthropic client wrapper with structured output, caching and usage ledger`
- [ ] **Step 4**（可选门控）: `TEXT2SQL_RUN_API_TESTS=1 uv run pytest -m api` 真实调用一次 haiku 验证链路。

---

### Task 7: SQL Generator（结构化输出）

**Files:**
- Create: `src/text2sql_agent/generator.py`
- Test: `tests/test_generator.py`

**Interfaces:**
- Consumes: `ClaudeClient.generate_json`, `render_m_schema` 输出, `Example`
- Produces:

```python
@dataclass(frozen=True)
class GeneratedSQL: sql: str; confidence: str; assumptions: tuple[str, ...]; tables_used: tuple[str, ...]

GEN_JSON_SCHEMA = {  # structured outputs 无数值范围约束 → confidence 用 enum
  {"type":"object","additionalProperties":false,
   "required":["sql","confidence","assumptions","tables_used"],
   "properties":{"sql":{"type":"string"},
                 "confidence":{"type":"string","enum":["high","medium","low"]},
                 "assumptions":{"type":"array","items":{"type":"string"}},
                 "tables_used":{"type":"array","items":{"type":"string"}}}}}

class SQLGenerator:
    def __init__(self, client: ClaudeClient, config: AgentConfig): ...
    def generate(self, *, question: str, schema_text: str, examples: list[Example],
                 glossary: str, language_hint: str) -> GeneratedSQL
    def generate_repair(self, *, question: str, schema_text: str, examples: list[Example],
                        glossary: str, previous_sql: str, error_category: str,
                        error_detail: str, history: list[dict]) -> GeneratedSQL
```

System prompt 要素（英文书写、明确 SQLite dialect）：
1. 角色：expert Text2SQL engine；只输出单个 SELECT（CTE 允许）；禁止 DML/DDL/PRAGMA/多语句
2. 只允许使用所提供 M-Schema 中出现的表/列，禁止编造标识符
3. 校准提示（C3）：能用 INNER JOIN 就不用 LEFT JOIN；避免无谓 IN/OR 偏好；不要为排序添加多余的 COUNT(*)；仅在用户要求 Top-N/限量时写 LIMIT
4. Evidence/glossary 是业务术语权威映射（VIP客户→segment='vip' 等）
5. 修复轮要求：分析上次失败原因（错误信息原文给出），输出修正版；空结果提示重审 WHERE 过严或 JOIN 关系错位

messages 结构：首轮 `[user: 【Schema】…【Few-shot Examples】…【Evidence】…【Question】…]`；修复轮 append `assistant(sql JSON)` + `user(【上次生成的 SQL】【校验/执行结果 类别+原文】【要求】)`。

- [ ] **Step 1**: 失败测试（FakeClient 记录 kwargs 返回固定 JSON）：prompt 含 schema_text/question/few-shot SQL/glossary；修复轮 messages 长度 = 首 len+2 且末条 user 含错误原文；返回值字段完整映射 GeneratedSQL；confidence 非 enum 值由 pydantic 校验拒绝。
- [ ] **Step 2**: 红 → 实现 → 绿。Commit：`feat: SQL generator with calibrated prompts and repair turns`

---

### Task 8: SQL Validator（sqlglot 静态防线）

**Files:**
- Create: `src/text2sql_agent/validator.py`
- Test: `tests/test_validator.py`（本模块是安全核心，测试最厚）

**Interfaces:**
- Consumes: `DatabaseCatalog.column_whitelist()`
- Produces:

```python
class ValidationError(Exception):
    def __init__(self, message: str, category: str = "validation_error")  # syntax|forbidden|unknown_identifier|multi_statement

@dataclass(frozen=True)
class ParsedSQL: sql: str; tables: frozenset[str]; columns: frozenset[str]; has_aggregation: bool; limit_applied: bool

def validate_sql(sql: str, catalog: DatabaseCatalog, *, always_limit: bool = True,
                 max_rows: int = 200) -> ParsedSQL
```

规则族（顺序执行）：
1. `sqlglot.parse(sql, read="sqlite")` 恰好 1 个表达式，否则 multi_statement
2. 根节点必须是 `exp.Select`；显式拒绝 `Insert/Update/Delete/Create/Drop/Alter/Attach/Detach/Pragma/Command(anon)/Into` → forbidden
3. AST walk 收集 `exp.Table` 名 → 必须存在于 catalog（大小写不敏感），否则 unknown_identifier（幻觉防护核心）
4. 每个 `exp.Column`：qualified 则校验其表内存在该列；裸列名必须在所选表的并集内出现，否则 unknown_identifier
5. `always_limit` 且无 `exp.Limit` → AST 注入 `LIMIT max_rows`（limit_applied=True）
6. 返回规范化 `parsed.sql`（`expression.sql(dialect="sqlite")`）

- [ ] **Step 1**: 失败测试矩阵（每行一个 case）：合法 join 通过；`DROP TABLE x` / `INSERT …` / `UPDATE …` / `PRAGMA` / `ATTACH` 拒绝；`SELECT a; SELECT b` 多语句拒绝；幻觉表 `SELECT * FROM users`（库中只有 customers）拒绝；幻觉列拒绝；缺 LIMIT 自动补 200；已有 LIMIT 不覆盖；CTE 合法通过；大小写混写 `FROM CUSTOMERS` 通过且归一到白名单。
- [ ] **Step 2**: 红 → 实现 → 绿。Commit：`feat: sqlglot validator with identifier whitelist and limit enforcement`

---

### Task 9: 只读执行器

**Files:**
- Create: `src/text2sql_agent/executor.py`
- Test: `tests/test_executor.py`

**Interfaces:**
- Produces:

```python
@dataclass(frozen=True)
class ExecResult: columns: list[str]; rows: list[tuple]; truncated: bool
                 elapsed_ms: int; row_count: int; empty: bool
class ExecutionFailure(Exception):
    def __init__(self, message: str, category: str = "execution_error")  # execution_error|timeout

class ReadOnlyExecutor:
    def __init__(self, db_path: Path, max_rows: int = 200, timeout_s: float = 30.0): ...
    def execute(self, sql: str) -> ExecResult   # 失败抛 ExecutionFailure(message=sqlite 错误原文)
```

防御纵深三件套：
1. 连接串 `file:{path}?mode=ro`（URI=True）——文件系统级只读
2. `conn.set_authorizer(auth)`：仅放行 `SQLITE_SELECT / SQLITE_READ / SQLITE_FUNCTION / SQLITE_RECURSIVE`，其余一律 `SQLITE_DENY`（即使 validator 被绕过也无法写）
3. `conn.set_progress_handler(deadline_check, 10_000)` 超时中断 → ExecutionFailure(category="timeout")

取数 `fetchmany(max_rows+1)`，第 N+1 行存在则截断并标 truncated。
- [ ] **Step 1**: 失败测试：正常 SELECT 返回行列与耗时；INSERT 尝试被拒（authorizer 层报错，消息含 "denied"/"readonly" 二者其一）；超过 max_rows 截断标志正确；空结果 empty=True；超时路径用 progress handler 直接 raise 的 fake 场景验证分类。
- [ ] **Step 2**: 红 → 实现 → 绿。Commit：`feat: read-only executor with authorizer, row cap and timeout`

---

### Task 10: 答案总结器

**Files:**
- Create: `src/text2sql_agent/summarizer.py`
- Test: `tests/test_summarizer.py`

**Interfaces:**
- Consumes: `ClaudeClient.generate_text`, `ExecResult`
- Produces:

```python
def detect_language(text: str) -> str   # CJK 字符占比 ≥0.3 → "zh" else "en"
class AnswerSummarizer:
    def __init__(self, client: ClaudeClient, config: AgentConfig): ...
    def summarize(self, *, question: str, exec_result: ExecResult, sql: str) -> str
        # exec_result.empty → 本地模板直接返回（零成本确定性）："查询成功执行，但没有匹配的行。…"（按语言）
        # 否则 fast_model + thinking=False + generate_text；表格展示截断前 20 行
        # 规则：只能引用结果中的数字；truncated 时必须声明"结果已截断至 N 行"；语言跟随问题语言
```

- [ ] **Step 1**: 失败测试：empty 结果不发 LLM 调用（FakeClient.calls==0）且文案随语言切换；正常路径 prompt 含问题、SQL、≤20 行表格、truncated 警示；detect_language 边界（纯英文/纯中文/混合比例）。
- [ ] **Step 2**: 红 → 实现 → 绿。Commit：`feat: answer summarizer with local empty-result template`

---

### Task 11: Learning Store

**Files:**
- Create: `src/text2sql_agent/learnings.py`
- Test: `tests/test_learnings.py`

**Interfaces:**
- Consumes: `retriever.Example`
- Produces:

```python
class LearningStore:
    def __init__(self, path: Path): ...           # 父目录自动创建；损坏行跳过不抛
    def record_success(self, question: str, sql: str) -> None
    def record_failure(self, question: str, sql: str | None, error_category: str) -> None
    def success_examples(self, limit: int = 500) -> list[Example]   # 最近优先，供 retriever 合并
```

记录格式：`{"ts": time.time(), "question":…, "sql":…, "ok": bool, "error_category":…}`（Dash 模式轻量版：成功沉淀进 few-shot 池形成自改进闭环）。
- [ ] **Step 1**: 失败测试：record 后文件追加一行合法 JSON；success_examples 只回 ok=true；坏行容忍；limit 生效。
- [ ] **Step 2**: 红 → 实现 → 绿。Commit：`feat: learning store persisting successes for self-improving retrieval`

---

### Task 12: Pipeline 编排器（自纠错循环）

**Files:**
- Create: `src/text2sql_agent/pipeline.py`
- Test: `tests/test_pipeline.py`（FakeClient 脚本化序列驱动状态机）

**Interfaces:**
- Consumes: 上述全部组件
- Produces:

```python
@dataclass
class AttemptRecord: index: int; sql: str | None; outcome: str
                     # generated|validated|executed|validation_failed|execution_failed|repaired_empty
                     detail: str = ""
@dataclass
class PipelineResult:
    status: str                       # success|failed
    question: str; answer: str; sql: str | None
    columns: list[str]; rows: list[tuple]; truncated: bool
    attempts: list[AttemptRecord]; total_attempts: int
    elapsed_s: float; assumptions: list[str]; confidence: str | None
    usage_snapshot: dict              # tokens + cost_usd

class Text2SQLPipeline:
    def __init__(self, config: AgentConfig, client: ClaudeClient | None = None,
                 introspector=None, linker=None, retriever=None, generator=None,
                 validator=None, executor=None, summarizer=None, learnings=None): ...
                  # 全组件可注入（测试缝）; 默认 from-config 组装; introspect 结果缓存
    def run(self, question: str) -> PipelineResult
```

循环语义（确定性状态机，无 LLM 参与控制流）：
1. 组装上下文：link → render → retrieve(k=config.few_shot_k, 含 learned) 
2. 第 i 次 attempt（i < max_total_attempts）：generate(i==0) 或 generate_repair(i>0) → validate → execute
3. 成功判定：执行成功 且 (非空 或 confidence=="high" 或 已到最后一次尝试 或 policy 关闭)
4. 空结果且 policy 开且 confidence!="high" 且还有余量 → repair turn（error_category="empty_result"）
5. validation_failed / execution_failed / timeout → repair turn（错误原文进 feedback）
6. 成功 → `learnings.record_success` → summarize → PipelineResult(success)
7. 配额耗尽仍败 → `learnings.record_failure` → 本地模板失败说明（列出各次尝试类别）→ PipelineResult(failed)

- [ ] **Step 1**: 失败测试（脚本化 FakeClient：第一次返回坏表名 SQL，第二次返回好 SQL）：total_attempts==2；attempts 记录 validation_failed→success；第二次 prompt 含第一次的错误详情；成功后 learnings 文件出现 ok=true 行；usage_snapshot 汇总两次调用。
  再加三个场景：一次通过（attempts==1，answer 来自 summarizer）；连续 3 次全失败 → failed 且 record_failure；空结果 + confidence=high → 直接 success 不修复。
- [ ] **Step 2**: 红 → 实现 → 全套绿。Commit：`feat: pipeline orchestrator with bounded self-correction loop`

---

### Task 13: CLI

**Files:**
- Create: `src/text2sql_agent/cli.py`
- Test: `tests/test_cli.py`（mock pipeline；子进程冒烟留给收尾任务）

**Interfaces:**

```
text2sql ask "今年每月的销售额是多少？" [--db PATH] [--json] [--no-execute]
text2sql init-db [--force]
text2sql eval [--eval-set PATH] [--out PATH] [--tag TAG] [--limit N]
```

- ask：打印答案块 + 使用 SQL + 耗时 + token/成本估算；`--json` 序列化 PipelineResult 全字段；`--no-execute` 仅生成并校验 SQL 不执行（调试用）
- init-db：调 `scripts.make_sample_db.build_db`，已存在需 `--force`
- eval：委托 `eval.run_eval.main(argv)`；exit code：ask 失败问题 → 1
- [ ] **Step 1**: 失败测试（argparse handler 直调 + capsys）：ask 正常路径输出含答案与 SQL；--json 可被 json.loads 且 status 字段存在；pipeline 抛异常 → stderr 提示 + exit 1；init-db 无 --force 遇已存在文件退出码非 0。
- [ ] **Step 2**: 红 → 实现 → 绿。Commit：`feat: CLI with ask/init-db/eval commands`

---

### Task 14: 双语评测集构建

**Files:**
- Create: `eval/questions.jsonl`（40 题）、`data/glossary.md` 增补
- Test: `tests/test_eval_set.py`

**条目 schema：**
```json
{"id":"zh-mod-03","lang":"zh","difficulty":"moderate",
 "features":["join","aggregate"],"requires_order":false,
 "question":"每位客户的累计消费金额是多少？按金额降序排列。",
 "gold_sql":"SELECT c.name, ROUND(SUM(o.total_amount),2) AS total FROM customers c JOIN orders o ON o.customer_id=c.customer_id GROUP BY c.customer_id ORDER BY total DESC"}
```

**覆盖矩阵（40 = zh×20 + en×20，en 为平行场景同 gold）：**
- simple ×12：点查计数、等值过滤、LIKE 模糊、BETWEEN 价格区间、DISTINCT、ORDER+LIMIT、IN 列表、NULL 判断
- moderate ×16：两表/三表 JOIN、GROUP BY+HAVING、LEFT JOIN+IS NULL（未下单客户）、scalar 子查询、IN 子查询、CASE WHEN 分桶、时间窗（某年/某月 strftime）、计算列（单价×数量）
- challenging ×12：NOT EXISTS 反连接、窗口函数 top-N per group（每类目销量第一的商品）、比率/占比、多级嵌套、环比逻辑（strftime 月份分组对比）、歧义术语题（依赖 glossary：「VIP客户的复购率」「热销榜」）

**生成规程（防 gold 出错的验证回路）：**
1. 按矩阵逐条撰写 → 每条 gold_sql 当场在 data/ecommerce.db 上跑通且行数 ≥0 记录预期特征
2. 歧义术语题必须在 glossary.md 中有对应映射（评测 Evidence 注入是否生效的关键样本）
3. `test_eval_set.py` 固化校验：40 条、id 唯一、zh/en 各 20、difficulty 分布符合矩阵、features 并集 ⊇ 规定集合、gold_sql 全部能被 validator 通过且在真库上可执行

- [ ] **Step 1**: 写 `test_eval_set.py` 失败 → 逐条构建 questions.jsonl → 绿
- [ ] **Step 2**: Commit：`test: bilingual 40-question eval set with verified gold SQL`

---

### Task 15: 评测运行器与基线报告

**Files:**
- Create: `eval/run_eval.py`, `eval/EVALUATION.md`（生成物）
- Test: `tests/test_eval_compare.py`

**Interfaces:**
- Produces:

```python
def canonical_cell(v) -> str      # float→round(.,10) 十进制规范化；str strip；None→"NULL"
def rows_equal(pred_rows, gold_rows, *, requires_order: bool) -> bool
     # requires_order=False → Counter(multiset) 相等；True → 规范化列表相等
class EvalReport:  # 逐题记录 id/status(exact_pass|wrong_result|execution_failed|validation_failed)
     metrics: EX 总体/按 difficulty/按 lang、executable_rate、avg_attempts、
              attempts_per_success、p50/p95 latency、tokens、cost_usd
def main(argv=None) -> int   # --dry-run 只做 gold 自检不调 API；--out 写 EVALUATION.md
```

- 评测协议（依据 research/02）：执行比对而非字符串比对；多重集语义；float 规范化；gold_sql 先自检（gold 自身报错 → 标注 AUTHORING BUG 并整体 fail-fast）；每次运行固定模型版本记录入报告；随机性来源如实标注
- EVALUATION.md 结构：环境（模型/日期/配置）→ 总分面板 → 按难度×语言交叉表 → 失败案例剖析（每条：问题/生成 SQL/gold/错误类别/修复轨迹）→ 结论与改进项
- [ ] **Step 1**: 失败测试：canonical_cell(1.0)==canonical_cell(1.00)；multiset 顺序无关相等、有序模式不等即 false；reporter 对 fake 逐题结果产出正确 EX 百分比与交叉表。
- [ ] **Step 2**: 红 → 实现 → 绿 → `--dry-run` 全绿（40 gold 全部自检通过）
- [ ] **Step 3**: **基线跑分**：`uv run text2sql eval --out eval/EVALUATION.md`（真实 API，约 40×N 次调用，成本预估先打印确认额度合理）
- [ ] **Step 4**: 分析失败案例 → 若属 prompt 缺陷做最小修正 → 重跑对照 → Commit：`feat: eval runner with multiset execution accuracy and baseline report`

---

### Task 16: README 与端到端收尾

**Files:**
- Create: `README.md`
- Modify: 按需修补

- [ ] **Step 1**: 全量 `uv run pytest -v` 绿（含 offline 全套）；`uv run text2sql ask "..."` 三连演示（简单聚合 / 多表 join / 修复路径复现）粘贴进 README
- [ ] **Step 2**: README：架构图（mermaid）+ 快速开始（uv sync / .env / init-db / ask / eval）+ 设计决策摘要链接 research/ + 安全模型（三层只读防线）+ 评测结果摘要
- [ ] **Step 3**: verification-before-completion 技能过一遍：声明与证据一一对应
- [ ] **Step 4**: 最终 commit + `PLAN.md` 状态更新为已完成里程碑

## Self-Review 结论

- 覆盖检查：调研五大域的可采纳技术 → M-Schema(T3)、linking(T4)、few-shot(T5/T11)、结构化输出(T6/T7)、校准提示(T7)、静态校验(T8)、只读执行(T9)、自纠错(T12)、学习存储(T11)、双语评测(T14/T15) —— 全部落任务 ✓
- 类型一致性：`DatabaseCatalog` 被 T3/T4/T8 消费签名一致；`GeneratedSQL`→T7 定义 T12 消费；`ExecResult`→T9 定义 T10/T12 消费；`Example`→T5 定义 T11/T12 消费 ✓
- 占位符扫描：T14 采用「完整覆盖矩阵 + 逐条验证回路 + 固化测试」规格化生成（gold 必须对真实库验证，计划期盲写反而引入伪精确），其余任务无 TBD/TODO ✓
