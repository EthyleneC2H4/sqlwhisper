# 调研报告 4/5：Agent 编排框架对比（2026-08）

> 来源：并行调研 agent「框架对比」· 2026-08-26

## 裁决：手写循环胜出

**anthropic SDK messages API + 自研状态机**（显式 stage 枚举 + `while` 检查 `stop_reason == "tool_use"` 的工具循环）。

理由：
1. 本项目本质是**确定性 workflow**（intent→linking→生成→校验→沙箱→自纠错→总结全是固定阶段，自纠错是有界循环），非开放式 agent——Anthropic《Building Effective Agents》划定此类场景直接 API 组合即可，graph 框架留给动态分支/长时恢复
2. 三项硬需求（从零开始、最小依赖、完全可控）与 LangGraph 的 StateGraph DSL、checkpointer 后端、LangSmith 观测栈正面冲突
3. LangGraph 官方 RFC #6617 承认 `create_react_agent` 在生产中需用户自补 retry、loop detection、validation——核心可靠性代码反正要手写，不如全程手写，省掉整层抽象税
4. 先例充分：text2sql-framework（PyPI）原生 loop 直接跑 raw Anthropic SDK 明确 no LangChain；CallSphere 教程有完整手写循环骨架（tool_use 循环 + `is_error: True` 自纠错 + 只读拦截）；Anthropic 官方 cookbook 有 Text-to-SQL 指南背书

## 对比表

| 方案 | 结论 | 核心理由 |
|---|---|---|
| 手写循环 | ✅ 推荐 | 固定管线+有界循环零抽象税；调试=读自己的代码 |
| LangGraph | ❌ | 能力过剩：checkpointer/HITL/动态分支全用不上 |
| Pydantic AI | 备选 | 唯一合格替补，但仍多一层 API 抽象 |
| LlamaIndex | ❌ | RAG 连接器见长，编排层是配角 |
| DSPy | ❌ | prompt 编译范式，管调优不管运行时编排 |
| smolagents | ❌ | CodeAgent 让模型执行 Python，DB 只读场景权限风险高 |

LangGraph 成熟度补充：2025-10 发布 1.0 stable（现 1.2 line），月下载 ~9000 万，Uber/LinkedIn/Klarna/JPMorgan 生产采用——问题不是"不稳定"而是**匹配度**：官方自认中等复杂 workflow 需资深开发 2–4 周上手；调试依赖付费 LangSmith；社区实测去掉中间层后有人提速 40%。

## 推荐依赖清单

```
anthropic    # Messages API + tool use
sqlglot      # SQL 解析/静态校验/dialect 处理（比 sqlparse 严格）
sqlite3      # stdlib；只读沙箱：connect("file:x.db?mode=ro", uri=True)
pydantic     # 可选：LLM JSON 输出 schema 校验
pytest       # dev-only
```

不装：langgraph、langchain、llama-index、dspy、smolagents、pydantic-ai。
