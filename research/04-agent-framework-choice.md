# 调研 4/5：编排方式与可比实验

> 观察日期：2026-09-05。早期报告把框架选择写成“手写循环胜出”的绝对结论；当前实现
> 已修正为三种可运行模式，由同一评测协议比较。

## 外部来源

[LangGraph 官方概览](https://docs.langchain.com/oss/python/langgraph/overview) 将 LangGraph
定义为面向长时、stateful agent 的低层 orchestration framework/runtime，核心能力包括
durable execution、human-in-the-loop 与 memory。官方同时说明可以不依赖 LangChain 使用。

[LangGraph Graph API](https://docs.langchain.com/oss/python/langgraph/graph-api) 把工作流表达为
State、Nodes 和 Edges，并以 `StateGraph` 作为主要 graph class。这些能力说明 LangGraph
可以表达本项目循环，但不能证明它在准确率、时延或可维护性上必然优于或劣于手写循环。

## 本仓库可观察行为

| 模式 | 控制结构 | 共享部分 |
|---|---|---|
| `workflow` | 固定 Python 阶段和最多 3 次生成/修复 | context、SQL validation/execution、result、summary |
| `agent` | 原生 tool-call `while` 循环 | 六个工具、prompt、dispatch、8/12/3/120 预算 |
| `langgraph` | `StateGraph` 的 decision/tools 节点与条件边 | 与 `agent` 相同的 decision 和 dispatch 函数 |

LangGraph 通过 `uv sync --extra langgraph` 可选安装，基础运行不导入它。当前图没有持久
checkpoint；它的作用是提供编排对照，而不是启用 LangGraph 的全部产品能力。

`agent` 和 `langgraph` 都依赖 provider/model 的原生工具调用。模型没有该能力、未返回工具、
返回畸形参数、重复调用或用尽预算时，运行记录明确 stop reason。系统不会把普通文本当作
数据库答案。

## 本仓库设计默认值

默认模式仍是 `workflow`，原因是行为固定、基础依赖更少，适合作为对照。`agent` 用来观察
模型自主 schema/value 探索；`langgraph` 用来隔离框架编排本身。选择结论必须来自
`docs/experiments.md` 的同模型、同题集、同上下文 comparison 工件。框架文档或社区用量
不能替代本地实验。
