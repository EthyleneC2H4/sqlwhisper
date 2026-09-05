# 调研 2/5：基准与评测方法

> 观察日期：2026-09-05。排行榜随时间和评测设置变化，本文件不保存“最新 SOTA”数字。

## 外部来源

- [Spider 1.0 官方站](https://yale-lily.github.io/spider) 说明其官方指标自 2020 年起使用
  test-suite accuracy。它适合跨域 SQL 的历史比较，但不能代表本项目的本地业务上下文。
- [Spider 2.0 官方站](https://spider2-sql.github.io/) 描述 632 个企业工作流问题、复杂长
  上下文和多种本地/云数据库；官方也提示数据和 leaderboard 会更新。这支持“不要把某次
  榜单快照写成稳定事实”的做法。
- [BIRD 官方站](https://bird-bench.github.io/) 描述大规模数据库内容、跨领域问题与执行
  效率评测；[BIRD 论文](https://arxiv.org/abs/2305.03111) 是数据规模和任务定义的原始来源。
- [BIRD-CRITIC](https://bird-critic.github.io/) 将现实 SQL 问题诊断与修复单独作为任务，
  提醒我们把 repair 行为与最终正确率分开记录。

## 本仓库可观察行为

本地有两个 SQLite 集合：默认电商和 Chinook。每套包含 20 个情景的中英配对，共 40 行。
运行前逐条执行 gold SQL；题目结构或 gold 有错时 fail fast，不发生模型调用。

预测使用模型原始 `raw_sql` 重新校验并执行，宿主在交互运行时追加的 `LIMIT` 不参与评分。
读取上限是 10,000 行，发生截断必定失败。行比较使用 multiset，保留重复行；只有题目标记
`requires_order` 时才比较顺序。Agent 还必须成功结束 `finish`，因此“最后 SQL 恰好正确但
运行失败”不算 EX。

每次评测创建唯一 run 目录。逐题结果立即追加和 flush；中断或额度耗尽保留已完成行、
metadata 与 comparison。逐条保留模型原始 SQL 与实际校验/执行 SQL；记录 EX、executable
rate、schema recall、repair、模型调用、工具调用、token、latency 与已知费用，并在 JSON
和 Markdown 中提供逐题跨模式对齐。

## 本仓库设计默认值

- 执行结果相等是主指标；SQL 字符串相似度不计分。
- 多模式比较必须共享 eval set、context、provider/model、summary 与值搜索条件。
- 评测禁用实时 memory；只有带哈希的显式完整 audit snapshot 可进入检索。
- 报告必须带 Git revision、模型、脱敏配置与输入 SHA-256。
- 仓库不凭离线测试或未运行命令宣称 live-model accuracy。

这些规则服务于小型受控实验，不声称替代 Spider/BIRD 的官方协议。
