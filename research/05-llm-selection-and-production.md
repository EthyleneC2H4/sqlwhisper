# 调研 5/5：模型接口、费用与运行边界

> 观察日期：2026-09-05。模型可用性、功能和价格会变化；本文件不维护供应商排行榜或
> “当前最佳模型”判断。

## 外部接口事实

- [Anthropic tool use 文档](https://platform.claude.com/docs/en/agents-and-tools/tool-use/overview)
  描述客户端工具定义、`tool_use` block 与对应 `tool_result` 消息。
- [OpenAI function calling 文档](https://developers.openai.com/api/docs/guides/function-calling)
  描述 JSON Schema function tools、tool call ID 与工具结果回放。

具体模型是否在某个 provider/endpoint 支持工具调用，应查该 endpoint 当前文档并以一次小型
运行验证。本仓库的 provider client 支持工具协议，不等于任意配置的模型都支持。

## 本仓库可观察行为

`workflow` 使用结构化 JSON SQL 生成；`agent` 与 `langgraph` 调用统一的
`generate_tools(...)` 接口。适配器规范化 tool ID、name、arguments 与可回放 assistant
message，同时保留 provider 所需的 opaque replay 内容。公开 trace 不暴露隐藏 reasoning。

工具请求受 Agent 总截止时间约束，SDK 自动重试不会突破该边界。无工具响应、拒绝、截断、
畸形参数和 provider error 都成为显式失败/stop reason。默认总预算是 8 次模型决策、12 次
工具调用、3 次 SQL 提交和 120 秒。

回答默认由本地确定性 summarizer 渲染，不产生额外模型调用。`--summary llm` 才使用 fast
model 做结果约束的润色；失败时返回本地答案。这个开关应在对比实验中固定。

Usage ledger 记录 provider 返回的调用与 token。代码中的价格表只为明确列出的模型生成本地
估算；任一使用模型价格未知时，累计 cost 保持 `null`/`unknown`。这比把未知 endpoint 或
促销价格写成 0 更诚实，且 `.env.example` 不声称任何模型“实测免费可用”。

## 本仓库设计默认值

`.env.example` 中的模型名是程序配置默认值，不是实时采购建议。实验必须在 metadata 中保存
实际 provider 和模型名，并保持不变。模型选择至少需要验证：

1. workflow 所需的结构化 JSON 能力，或 Agent 所需的原生工具调用能力；
2. 中英文问题上的稳定输出；
3. 在 8/12/3/120 预算内的完成率、token 和时延；
4. 价格来源已知时的成本，未知时保留空值。

仓库不基于离线 fake-provider 测试推断 live-model accuracy，也不把外部 benchmark 数字改写成
本项目结果。
