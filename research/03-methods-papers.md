# 调研报告 3/5：方法论文综述（2023–2026.08）

> 来源：并行调研 agent「方法论文」· 2026-08-26 · 聚焦 BIRD/Spider 上有 EX 证据、且**无需训练模型即可采纳**的方法

## 时代脉络

### 1. Prompt 工程时代（2023）
- **DIN-SQL**（NeurIPS 2023）：分解子任务（schema linking → 分类/分解 → 生成 → 自纠错）；Spider 85.3%。证明分解+自纠错胜过单体 prompt（+10%）
- **DAIL-SQL**（VLDB 2024，组件消融圣经）：最优配方 = **CREATE TABLE 语句表示 schema** + **question+skeleton 相似度选例** + 去掉跨域知识；86.6% Spider，仅 ~1.6K tokens/题
- **C3**：清晰布局 (+7%) + 相关表过滤 + **校准提示**（防 LEFT JOIN/IN/OR 偏好、别为排序加 COUNT(*)）；82.3% 零样本 @1K tokens

### 2. 多智能体/流水线（2024–2025）
- **MAC-SQL**（COLING 2025）：Selector + Decomposer + Refiner；BIRD dev 59.39%；**Refiner 确立了 execute→diagnose→fix 标准循环**
- **CHESS**（Cornell）：LSH+向量检索值/实体；schema 剪枝在 4337 列库上 +2% EX 且省 5× tokens；BIRD dev 68.31% 且 LLM 调用少 83%
- **MCS-SQL**：多 prompt → 多候选 → confidence 过滤 → **作为多选题让 LLM 选**（按置信度降序排列抗位置偏置）；63.4% BIRD。洞察：*学习型选择胜过裸投票*
- **E-SQL**：问题增强 + 候选谓词生成；**负面结果：对强模型做 schema 剪枝反而有害**——增强优于剪枝
- **RSL-SQL**：双向 schema linking + 二值列选择 + 多轮自纠错；BIRD dev 67.2%

### 3. 微调/开源模型（本项目不采用，但结论可借鉴）
- CodeS / SQLCoder / XiYan-SQL (75.63% test) / OmniSQL / STaR-SQL
- 一致教训：**只保留正确执行的轨迹**做训练数据才有效——这个 curation 思想可迁移到 few-shot 池建设

### 4. Schema linking 研究
- **M-Schema**（XiYan 团队）：半结构化层次表示（【DB_ID】/# Table/类型/PK 标记/FK 块/采样值）——**比 DDL 平均 +2%，最便宜的准确率提升**；直接抄 Python 实现
- Snowflake PVLDB 2025：高质量 SQL 需要 **100% table/column recall**；长上下文容忍噪音但成本高——检索仍是生产必需
- 反面共识：E-SQL/RSL-SQL——对强模型过度剪枝有害，偏好「高召回检索 + 轻量二值筛选」

### 5. Agentic 与测试时扩展（2024–2026）
- **执行反馈修复已成标配**：MAC-SQL Refiner → E-SQL 单轮修复 → ReFoRCE（schema 压缩+迭代自精化+多数票共识+列探索；Spider 2.0 榜首，~3.5 次 LLM 调用/题）
- **BIRD-CRITIC/SWE-SQL**：o3-mini 在真实 SQL 修 bug 任务 <39% ——修复远未解决，值得工程投入
- **CHASE-SQL**（ICLR 2025）：多样化候选生成 + 成对比较选择 agent；BIRD 73.0%
- **GradeSQL/Orchestrated TTS/JudgeSQL**：ORM 验证器 > 执行 BoN > 多数票；按执行结果去重后锦标赛选择。共识：**选择质量而非样本数量是瓶颈**
- RL 路线（SQL-R1、SERL-SQL 等）：需训练设施，超范围；但其推理行为（交错执行、难度自适应轮次预算）可用 prompt 模仿

### 6. 2025–2026 趋势
- 企业级现实检验：Spider 2.0 上 GPT-4o 仅 ~13%（Spider 1.0 上是 86.6！）——增益来自 agentic 循环与元数据检索，不是更大上下文
- 语义层增强：中介 agent 不见裸 schema，输出紧凑 Semantic Model Query 确定性编译——Spider2-snow 94.15%
- 长上下文 vs RAG 已收敛：**检索+剪枝为主（省钱聚焦），召回不确定时长上下文兜底**

## 无需训练的 Top 8 可落地技术（收益÷工程量排序）

1. **富 schema 序列化（M-Schema）**：类型/PK/FK/注释/采样值——数天工作量，全面 +2–5%
2. **执行反馈修复循环**：跑 SQL→回喂错误→有界修复迭代——对弱中模型最大单点增益，也是安全网
3. **多候选生成+智能选择**：N 个多样候选 → 按执行结果去重 → confidence 过滤选择题式或成对 LLM-judge 选择（MCS-SQL→CHASE-SQL 配方，judge 用 in-prompt 替代微调）——+5–10%
4. **列探查值接地**：采样真实 cell values、挖掘候选谓词（CHESS IR/E-SQL CPG/ReFoRCE 列探索）——修复 BIRD 最常见失败类（错误字面量/过滤器）
5. **双向召回+二值列选择**：embedding+关键词高召回 → prompt 式 yes/no 列筛选；>50 列才必要，小 schema 近零效果（勿对强模型过度剪枝）
6. **Skeleton 相似度 few-shot 检索**：DAIL-SQL 选例法；用自己验证过的历史 query/SQL 对做池（生产中自我改进）
7. **难题分解路由**：难度感知——简单直答，中等/困难分子问题或执行计划式推理——把测试时预算花在刀刃上
8. **校准提示+严格格式约束**：C3 抗偏置提示 + 锐利布局 + 受限输出格式（ReFoRCE 将稳定性大量归功于格式约束）

## 对本项目的直接启示

- MVP 必做：M-Schema 表示、执行反馈修复循环、校准提示+严格 JSON 输出
- 第二批：few-shot skeleton 检索（自建池）、值采样接地、难度路由
- 第三批（可选）：多候选+LLM 选择、学习存储
- 小样例库（<50 列）：跳过复杂 schema linking，直接全 schema 注入
