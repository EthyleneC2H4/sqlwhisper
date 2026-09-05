# 调研 3/5：可迁移的 Text-to-SQL 方法

> 观察日期：2026-09-05。下述论文数字是作者在其数据与设置中的历史报告，不是本仓库
> 复现实验，也不能直接相加或外推到 Chinook。

## 外部来源

[CHESS 论文](https://arxiv.org/abs/2405.16755) 和
[官方代码](https://github.com/ShayanTalaei/CHESS) 把系统拆成信息检索、schema selection、
候选生成与 unit testing。论文报告 schema selector 在其超大 schema 设置中约提升 2%
accuracy、减少约 5 倍 token；高计算预算设置报告 BIRD test 71.10%，并声称比当时领先的
专有方法少约 83% LLM calls。这些是 CHESS 的实验结果，不是通用常数。

[XiYan-SQL 预印本](https://arxiv.org/abs/2411.08599) 提出多生成器、refiner 与 selector，
并引入半结构化 schema 表示 M-Schema。其报告的 benchmark 数字属于 2024/2025 版本和该
论文设置；当前项目不实现 ensemble，也不引用这些数字作为自身准确率。

[Alibaba XiYan-SQL 官方仓库](https://github.com/alibaba/XiYan-SQL) 是当前项目入口；
[M-Schema 官方仓库](https://github.com/XGenerationLab/M-Schema) 提供多种关系数据库的
schema 构建代码，并展示 database/table/column/PK/FK/value 的半结构化表示。

## 本仓库可观察行为

- ContextService 从实时 SQLite metadata 开始，加入可选列说明、业务 glossary、few-shot
  和审核 memory；它不会把 sidecar 当指令执行。
- 不超过 50 列时使用全 schema；更宽 schema 使用词法 top 3 表为种子，并补连接种子表的
  最短 FK 路径；最终 schema 文本受 12,000 字符预算约束。
- Agent 可按需调用 `search_values` 验证过滤值；`--no-values` 提供直接消融。
- `workflow` 最多 3 次 SQL 尝试；工具模式则由 8/12/3/120 的统一总预算限制探索与修复。
- 静态校验和只读执行反馈都可进入修复轨迹；成功执行本身不使 runtime memory 获得批准。

## 本仓库设计默认值

项目采纳的是 CHESS/XiYan 中容易隔离验证的原则：分层上下文、受限 schema、值接地、执行
反馈和有界修复。M-Schema 风格用于可读 schema 序列化，但实现是本仓库针对 SQLite 的
本地版本，不声称复现 XiYan 完整方法。

多候选 ensemble、训练 selector、向量索引和多 Agent 团队暂不纳入。是否加入应以本地
逐题实验工件为依据，而不是引用外部 benchmark 的增益。
