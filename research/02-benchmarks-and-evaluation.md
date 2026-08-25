# 调研报告 2/5：基准与评测方法（2026-08）

> 来源：并行调研 agent「基准评测」· 2026-08-26

## 主流基准现状

### Spider 1.0 — 已饱和
- 10,181 问题 / 5,693 SQL / 200 库 / 138 领域；指标 EM、component matching、EX（2020 后官方为 test-suite EX）
- SOTA ~91.2 EX，接近人类上限 (~92%)；专用微调模型 XiYanSQL-32B 89.2、Arctic-R1-7B 88.8
- **结论：只可作 floor check，无区分度**。缺陷：单轮 SELECT-only、小而干净的 schema、标注噪音（FLEX 论文发现部分库 49% 条目有问题）

### Spider 2.0 — 企业级重置（ICLR 2025 Oral）
- 632 真实企业工作流；库平均 **812 列**；BigQuery/Snowflake/SQLite/DuckDB/Postgres/ClickHouse
- 发布时最佳 agent 仅 21.3%；2026 年中 Spider2-snow 已到 96.7（但有特殊设置争议）、lite 最高 76.23

### BIRD — 真实数据标准（NeurIPS 2023）
- 37 个大型真实库（百万行级）+ external knowledge 提示
- 指标 **EX + VES**（效率分，2024-08 起 R-VES）；人类 92.96%，SOTA 81.95 —— 仍差 11 点
- 官方评测脚本用 `set(pred_rows) == set(gold_rows)`——忽略重复行；行序严格性有争议（issue #159），提供 soft-F1 beta
- **BIRD-Critic**（NeurIPS 2025）：SQL 调试基准，o3-mini 仅 38.87%——自纠错能力的专门测试

### 其他
- WikiSQL：过时无区分度；KaggleDBQA：加 DB 文档零样本提升 >13.2%（**文档注入的价值证据**）
- Dr.Spider：17 种扰动鲁棒性测试；ARCHER：双语推理型基准，GPT-4+DIN-SQL 仅 6.73%
- ScienceBenchmark：Spider 上 82% 的系统在真实科学库上只有 25–60%

## 评测方法学要点

1. **EM vs EX**：字符串精确匹配在多正确答案场景产生假阴性 → 执行比对为主流；但朴素 EX 有坑（set() 忽略重复、行序问题）
2. **测试时算力预算**：BIRD 按 self-consistency 候选数分赛道（Few 1–7 / Many 8–32 / Scale >32）——公平比较需控制预算
3. **防作弊**：BIRD 测试集私有、代码提交复跑验证 badge

## 自建小型评测集（30–80 题）实操指南（以 BIRD Mini-Dev 为模板）

1. **按执行结果集打分，绝不按 SQL 字符串相似度**；预计算并存储 gold 输出
2. **多重集（multiset）语义比较**行集（比 BIRD 的 set() 更严谨）+ float 规范化（~10 位有效数字）；仅当问题明确要求排序时才强制行序
3. **超时**（30s）计为失败；另跟踪 valid-SQL/executable rate、语法错误率、延迟中位数
4. **分层报告**：simple/moderate/challenging 或按 join 深度/聚合类型——总分掩盖失败模式；每题可含 external knowledge 字段
5. **防污染**：改写知名基准条目、留 held-out 子集、固定模型版本；随机性 agent ≥3 次报均值±波动
6. 可直接复用 BIRD Mini-Dev 的 500 道 SQLite 题（v2 含 CRUD/JSON）；模糊案例可用 LLM-judge 但须先与人工标注对齐校验

## 对本项目的直接启示

- 评测集：自建中英双语 30–50 题 + 执行准确率脚本，比较语义 = multiset + float 规范化
- 指标面板：EX（主）、executable rate、平均重试次数、延迟、token 成本——一次跑齐
- 分层维度：单表/join/聚合/嵌套/排序限制 × 中文/英文 × 有无 few-shot
- BIRD Mini-Dev 可作为可选的第三方对照集（500 SQLite 题与本技术栈完全兼容）
