# 调研报告 5/5：LLM 选型与生产实践（2026-08）

> 来源：并行调研 agent「LLM 选型」· 2026-08-26 · 注：agent 报告中的模型名以当时检索结果为准，最终选型以 claude-api 技能文档的现行模型表为准（opus-5 / sonnet-5 / haiku-4.5）

## 模型组合推荐（分环节）

| 环节 | 模型档位 | 理由 |
|---|---|---|
| intent 解析 / schema linking / 答案总结 | **haiku 档**（claude-haiku-4.5） | 分类+召回任务；schema linking 的 recall 比 precision 更影响下游准确率——便宜模型宽召回即可 |
| SQL 生成 + 自纠错（核心） | **sonnet 档为主**，疑难升级 opus 档 | 多轮基准上 extended thinking 使 Sonnet 59.6→74.5 EX、Opus 58.7→77.6，且消除全部 syntax/runtime 错误（只剩 wrong-result）；thinking 开销换正确率值得 |
| 答案总结 | **haiku 档** | 无需推理深度 |

成本杠杆：
- prompt caching（cache hit ≈ 输入价 10%）——system prompt + 全量 schema 部分必开
- 离线评测走 Batch API 半价
- SQL 模板语义缓存：问题 embedding 匹配参数化模板，命中即绕过 LLM（AWS 实测 token 省 90%，60% 命中率下总成本减半）——二期可选

## Prompt 设计要点

- **Schema 格式**：优先 M-Schema（【DB_ID】+ table 注释 + 列类型/PK 标记 + sample values + 【Foreign Keys】块），XiYan-SQL 实验证实优于纯 DDL——DDL 缺列语义难区分相似列；只注入 linking 后子集
- **Few-shot**：question embedding 检索 2–3 个最相似示例；分解式 ICL（DIN-SQL 风格）约 +10pp；附业务术语 glossary 对脏库收益大
- **CoT/thinking**：主生成开 adaptive thinking 显著提升正确率但加延迟——简单单表查询可关。System prompt 写明 dialect、只读约束、禁止编造列名

## 结构化输出方案

- 用官方 Structured Outputs：`output_config.format` 传 JSON Schema（constrained decoding 保证合法 JSON）
- 工具调用场景对 `run_sql` 设 `strict: true`
- Schema 建议：`{sql: str(required), confidence: number, assumptions: string[], tables_used: string[]}`
- 限制：不支持 min/max、字符串长度、递归 $ref；required 排 optional 前
- 兜底处理 `stop_reason=="refusal"` 和 max_tokens 截断；strip markdown fences
- confidence 仅作参考信号，以静态校验结果为准

## 生产实践清单

1. **幻觉防护**：执行前白名单校验输出的 table/column 是否存在于真实 catalog；喂精确 CREATE TABLE DDL 而非转述
2. **只读安全**：read-only 连接（SQLite `mode=ro` URI）+ statement timeout + 行数上限 + DML/DDL 关键词静态拦截
3. **自纠错循环**：规范化 DB error 作为对话上下文回传重试（远好于从头重来）；**硬上限 3 次——模型会 over-correct 把对的改错**；监控 attempts-per-success 而非只看准确率
4. **Token 控制**：prompt caching；模板语义缓存（二期）
5. **延迟优化**：流式输出；schema linking 先裁剪上下文（生成步骤常是瓶颈）；批量走 Batch API
6. **评估回归**：记录 `(question, prompt, sql, error, correction)` 日志作 eval set；改 prompt 前重放历史流量；Spider 85% 的系统在真实模糊场景可跌至 ~33%——务必自建含歧义问法的评测集

## 补充情报（第二份独立调研交叉验证）

- **主生成默认 sonnet 档**：Spider 类标准查询准确率 ~94% 接近旗舰，$3/$15（2026-08-31 前 intro $2/$10）；**难查询升级 opus 档**（BIRD zero-shot EX ~70% vs Sonnet ~65%）
- **难度路由**：用 Haiku 做预判——命中「多 join / 子查询 / 时间范围模糊」特征路由 Opus，否则 Sonnet；配合 adaptive thinking 与 effort 分级（简单 medium、复杂 xhigh）
- ⚠️ **assistant prefill 已在新模型上移除并返回 400**——不能用 prefill 引导 SQL 开头，改由 structured output 约束格式
- ⚠️ structured outputs 不支持数值范围约束 → **confidence 用 enum ["high","medium","low"] 而非 float**
- 首个请求有 schema 编译开销，同 schema 缓存 24h——固定复用一个 Pydantic 模型摊平
- prompt caching 细节：`cache_control={"type":"ephemeral"}` 读价 0.1×；Opus 5 最小可缓存前缀 512 tokens；**静默失效源**：system prompt 内 datetime.now()、未 sort 的 json.dumps、变动的 tools 列表；用 `response.usage.cache_read_input_tokens` 验证命中率
- 自纠错细节：DB 错误**原文完整**（含 hint）作为 is_error tool_result 回喂，不要摘要截断；**空结果集也视为失败信号**（多为 JOIN fan-out 或过严 WHERE）；重试上限 3 次
- 可选 Haiku 后验调用确认结果确实回答了用户问题

## 与 claude-api 技能对齐后的最终模型决策

- 默认主生成模型：`claude-opus-5`（技能默认值，准确率优先；$5/$25 per MTok）
- 配置可切换：`claude-sonnet-5`（$3/$15 intro 价，性价比档）、`claude-haiku-4.5`（轻任务）
- thinking：adaptive（`thinking: {type: "adaptive"}`）
- 高 max_tokens 场景用 streaming + `.get_final_message()`
