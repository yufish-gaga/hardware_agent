# RoboLog Sentinel：多厂商机器人硬件日志智能分析 Agent

> 面向大厂校招的个人项目方案。本文先完成需求拆解、架构设计与研发计划，不包含具体业务代码实现。

> **文档约定**：`PROJECT_PLAN.md` 是本项目唯一的技术方案事实源。后续任何架构、框架、组件、接口、Schema、部署方式、实现范围或里程碑变更，都必须同步修改本文并记录在“技术决策与变更记录”中。其他文档只用于展开操作步骤或保存测试报告，不得引入未在本文确认的新技术决策。

完整展示版的逐周执行细节可参考 [`DEVELOPMENT_TIMELINE.md`](./DEVELOPMENT_TIMELINE.md)，若与本文冲突，以本文为准。

## 1. 项目一句话介绍

RoboLog Sentinel 是一个面向机器人/智能硬件场景的多 Agent 日志分析平台：它能从不同硬件厂商的说明文档中自动学习日志格式，生成并验证版本化解析器；在海量日志到达后，实时完成归一化、异常检测、跨设备事件关联与冲突分析，并将带证据链的告警推送给上层 SaaS/App。

项目要解决的核心矛盾是：**设备种类和厂商持续变化，但云端日志处理链路不能随之频繁手工重写。**

## 2. 原始需求拆解

图片描述的是业务设想，不作为可直接执行的实现指令。可提炼为以下需求：

1. 机器人包含传感器、电机、摄像头等多种硬件，持续产生日志并不定时上云。
2. 不同厂商、型号、固件版本的日志格式和字段语义不同，且供应商可能发生替换。
3. Agent A 读取厂商说明文档，抽取格式与语义，生成日志处理“算子”，并注册到控制平台统一管理。
4. 日志到达时，在隔离环境中运行匹配的算子，输出标准化记录及候选异常事件。
5. Agent B 对候选事件进行解析、关联、冲突分析和研判，最终上报 SaaS 并推送到用户 App。

原始设想中尚未明确、但工程上必须补齐的内容：

- 多租户、设备身份、厂商/型号/固件版本与算子版本的精确匹配；
- 乱序、重复、迟到、断网补传、时间漂移和超大日志等边界情况；
- 生成代码的安全审查、沙箱隔离、测试、灰度、回滚与审计；
- 告警证据链、置信度、抑制/合并、人工反馈和可解释性；
- 吞吐、延迟、准确率、成本以及 Agent 自身效果的量化评测。

## 3. 校招项目定位

### 3.1 希望体现的能力

- **AI Agent 工程**：结构化输出、工具调用、状态机、人工审批、失败恢复、评测体系；
- **后端工程**：API 设计、数据建模、版本管理、异步任务、错误处理；
- **数据处理**：日志解析、幂等、简单时间窗口、回放和事件合并；
- **算法能力**：规则、基础统计异常检测和可解释的根因排序；
- **安全意识**：把厂商文档、设备日志和模型输出视为不可信输入；
- **工程质量**：单元测试、固定评测集、结构化日志、Docker Compose 和可复现 Demo。

### 3.2 范围控制

个人项目不追求复刻完整工业平台。校招实施版只支持 3 类模拟硬件和 2 家虚拟厂商：

- 电机：转速、电流、温度、堵转/过流；
- IMU：加速度、角速度、漂移/冲击；
- 摄像头：帧率、丢帧率、温度、链路状态。

校招实施版采用 Docker Compose 单机部署，面向 1 个演示租户、10～50 台模拟机器人、最多约 10 万条离线/回放日志。只生成声明式 ParserSpec，不生成任意 Python 代码，因此首版不需要实现生产级代码沙箱。

首版重点是完整实现“文档 → ParserSpec → 日志标准化 → 候选事件 → Agent B 研判 → 证据化告警 → 离线评测”闭环。高并发、高可用、严格多租户、复杂安全隔离和大规模存储只保留数据字段或接口扩展点，不作为验收条件。

### 3.3 两层目标边界

| 维度 | 校招实施版：需要真实完成 | 生产演进：只需会设计和面试说明 |
|---|---|---|
| 部署 | 单机 Docker Compose | Kubernetes、多副本、跨可用区、自动扩缩容 |
| 用户规模 | 单租户演示，预留 `tenant_id` | 强多租户隔离、配额、计费、RBAC |
| 设备规模 | 10～50 台模拟机器人 | 十万/百万设备连接和分区规划 |
| 日志规模 | 10～100 条/秒演示；10 万条回放集 | 数万/百万条每秒、冷热分层和容量规划 |
| 消息处理 | 进程内异步队列或数据库任务表 | Kafka 集群、分区、再均衡、Exactly-once 讨论 |
| 存储 | PostgreSQL JSONB + 本地文件 | ClickHouse 集群、MinIO/S3、生命周期管理 |
| 算子 | ParserSpec DSL 解释执行 | 任意代码算子、镜像签名、gVisor、供应链治理 |
| 发布 | 版本切换与手动回滚 | Shadow、Canary、自动熔断、多地域回滚 |
| 检测 | 规则 + EWMA/Robust Z-Score | Flink CEP、多模型服务、在线学习 |
| 可观测性 | 结构化日志和关键指标 | OTel Collector、Prometheus/Grafana、SLO/告警值班 |
| 前端 | Streamlit 或简单管理页面 | React 企业控制台、权限和复杂交互 |

生产演进内容会在本文中单独标记为“面试提升点”，不应伪装成已经实现的能力。面试表达应采用：“校招版实际完成 X；若规模增长到 Y，我会引入 Z，因为……”。

## 4. 核心设计原则

### 4.1 LLM 在控制面，确定性程序在数据面

大模型适合低频、高语义密度的任务，例如读文档、提出字段映射、生成解析器草案、解释复杂事件；不适合逐条处理高频日志。因此：

- **控制面**：Agent A/B、文档理解、算子生成、人工审批、策略配置、解释生成；
- **数据面**：采集、解析、校验、规则执行、统计检测、窗口聚合、关联计算和存储。

只有无法由规则可靠判断、且风险或价值足够高的候选事件才进入 LLM 研判。这样能同时控制 P95 延迟、Token 成本和结果波动。

### 4.2 先生成声明式规格，再有限生成代码

Agent A 不直接自由生成任意 Python 程序，而是优先产出受 JSON Schema 约束的 `ParserSpec`：

- 输入识别条件；
- 字段分隔/正则/JSONPath；
- 类型转换、单位换算、枚举映射；
- 必填字段与范围校验；
- 异常规则和测试样例。

平台用可信模板将 `ParserSpec` 编译为算子。只有声明式 DSL 无法表达时才生成受限 Python，并进入更严格的静态扫描、测试和沙箱流程。

### 4.3 每个结论必须可追溯

任何告警必须能回溯到：原始日志哈希、标准化记录、触发规则/模型、关联窗口、算子版本、提示词版本、模型版本和人工操作记录。

## 5. 总体架构

### 5.1 校招实施版架构（实际开发）

```mermaid
flowchart LR
    SIM[设备模拟器] --> API[FastAPI 接入]
    API --> Q[asyncio.Queue / PostgreSQL 任务表]
    Q --> W[Python Log Worker]
    W --> PS[ParserSpec 解释器]
    PS --> DET[规则 + 基础统计检测]
    DET --> COR[时间窗口关联]
    COR --> B[LangGraph Agent B]
    DOC[厂商文档] --> A[LangGraph Agent A]
    A --> PS
    W --> PG[(PostgreSQL JSONB)]
    B --> PG
    PG --> UI[Streamlit / 简单 Web UI]
```

所有组件可运行在一个应用仓库和一套 Compose 环境中。FastAPI、两个 LangGraph 工作流和 Worker 可以先作为同一 Python 项目的不同进程/入口，不提前拆成微服务。原始文档和日志样例保存在本地挂载目录，PostgreSQL 同时承担元数据、任务状态和演示规模日志存储。

### 5.2 生产演进参考架构（面试提升点，不要求实现）

```mermaid
flowchart LR
    subgraph Edge[设备与接入层]
      D1[电机/传感器/摄像头]
      GW[设备模拟器 / MQTT Gateway]
      D1 --> GW
    end

    subgraph DataPlane[实时数据面]
      MQ[(Kafka/Redpanda)]
      RT[Router<br/>租户、型号、固件路由]
      SB[Operator Runner<br/>隔离执行]
      DET[Detector<br/>规则+统计检测]
      COR[Correlator<br/>窗口+事件图]
      GW --> MQ --> RT --> SB --> DET --> COR
    end

    subgraph ControlPlane[Agent 控制面]
      DOC[(厂商文档/样例日志)]
      A[Agent A<br/>文档理解与算子生成]
      REG[(Operator Registry)]
      REVIEW[审批/灰度/回滚]
      B[Agent B<br/>候选事件研判]
      DOC --> A --> REVIEW --> REG
      REG --> RT
      COR --> B
    end

    subgraph Storage[存储与产品层]
      CH[(ClickHouse<br/>日志/事件)]
      PG[(PostgreSQL<br/>配置/版本/审计)]
      OBJ[(MinIO<br/>文档/原始日志/产物)]
      API[SaaS API]
      UI[Web 控制台 / App 通知]
      SB --> CH
      COR --> CH
      B --> API --> UI
      A --> PG
      A --> OBJ
    end
```

### 5.3 为什么不是“两个 Agent 直接串起来”

Agent 只负责编排和高价值判断，真正的数据处理拆成独立组件：

- Agent 失败或模型不可用时，已发布算子仍能继续处理日志；
- 算子可以单测、压测、灰度和回滚；
- 每个阶段都有稳定输入输出，便于定位误报来自解析、规则、关联还是 LLM；
- 后续可独立扩展计算节点，而不是扩展昂贵的模型调用。

## 6. Agent 设计

### 6.0 Agent 框架与运行边界

完整展示版确定使用 **LangGraph（Python）** 作为 Agent A/B 的编排框架，不再采用“先自研状态机、后迁移”的方案。

选择 LangGraph 的原因：

- Agent A/B 都是节点和条件分支明确的有状态工作流，不是多个角色自由聊天；
- 需要在 Schema 校验失败、测试失败时进入有限修复循环；
- 需要通过 `interrupt` 暂停，等待人工审批后从原状态恢复；
- 需要在模型/API 暂时失败时重试，并从节点边界恢复而不是重跑整条流程；
- 图状态和节点输出可单独检查、测试和审计，适合展示工程可信度。

配套实现固定为：

| 能力 | 实现 |
|---|---|
| 图编排 | `langgraph` 的 `StateGraph` |
| 状态模型 | Pydantic Model / TypedDict，边界输出必须通过 Pydantic 校验 |
| 持久化 | PostgreSQL Checkpointer；本地单元测试可使用内存 Checkpointer |
| 人工审批 | LangGraph `interrupt` + FastAPI 审批/恢复接口 |
| 重试 | 节点级 Retry Policy；业务校验失败走显式修复边，不与网络重试混用 |
| 模型接入 | 自定义 OpenAI-compatible Adapter，业务节点不直接依赖具体厂商 SDK |
| 工具调用 | 显式注册、最小权限；Agent 无生产发布密钥和任意 Shell 权限 |
| 可观测性 | OpenTelemetry 记录 Graph Run、节点、模型调用、Token、错误与耗时 |

Agent 控制面边界：

```text
FastAPI
  ├── 创建/查询 Graph Run
  ├── 提交人工审批结果
  └── 恢复被 interrupt 暂停的任务

LangGraph
  ├── Agent A Graph：文档 → 规格 → 校验/修复 → 测试 → 审批 → 发布请求
  └── Agent B Graph：证据包 → 研判 → 引用校验 → 策略 → 审核/通知请求

Python Log Worker（不使用 LangGraph）
  ├── 日志消费与路由
  ├── ParserSpec 执行
  ├── 规则/统计异常检测
  ├── 时间窗口与事件关联
  └── PostgreSQL JSONB 批量写入
```

校招版 Worker 从 `asyncio.Queue` 或 PostgreSQL 任务表取数；Kafka/Redpanda 和 ClickHouse 是规模增长后的替换方案。LangGraph 不进入逐条日志热路径。模型不可用时，已发布算子、规则检测、事件关联和降级告警仍应继续运行。

### 6.1 Agent A：文档理解与算子工厂

### 输入

- PDF、DOCX、Markdown/HTML 厂商说明文档；
- 厂商、硬件类型、型号、固件版本范围；
- 正常/异常样例日志与期望字段（若厂商提供）；
- 平台统一日志 Schema 和算子 SDK 规范。

### 工作流

1. **文档预处理**：解析文本、表格、代码块；OCR 作为扫描 PDF 的可选降级路径。
2. **不可信内容隔离**：把文档视为数据，过滤文档中的提示注入式指令，不允许其改变系统策略或直接调用工具。
3. **证据定位**：按章节/页码切分并索引，字段结论必须保留原文定位。
4. **Schema 抽取**：生成字段名、类型、单位、枚举、时间格式、错误码和适用固件范围。
5. **生成 `ParserSpec`**：输出严格结构化 DSL；校验失败时基于错误信息定向修复。
6. **生成算子规格**：ParserSpec 由平台白名单解释器执行，不生成任意 Python 代码。
7. **自动测试**：运行厂商样例、平台合成样例、边界值、脏数据和属性测试。
8. **安全检查**：Schema、操作符白名单、正则复杂度、输入/输出大小和执行超时校验。
9. **离线回放**：在同一固定数据集上运行新旧版本，比较解析率、字段差异和异常数量。
10. **人工审批**：展示字段映射、证据、代码差异、测试报告和风险项。
11. **注册发布**：生成不可变版本，支持激活、暂停、手动回滚和废弃。

### 输出

- `ParserSpec`、标准化 Schema 映射；
- 版本化 ParserSpec、内容哈希和兼容范围；
- 测试用例、覆盖率、回放报告和已知限制；
- 字段级证据引用与 Agent 执行审计记录。

### 状态机

```text
DRAFT -> GENERATED -> VALIDATING -> REVIEW_REQUIRED
      -> ACTIVE -> DEPRECATED
             \-> ROLLED_BACK
```

校招版使用人工激活和手动回滚；生产版可在 `REVIEW_REQUIRED` 与 `ACTIVE` 之间增加 Shadow/Canary。状态迁移必须由权限、质量门禁和审计事件驱动，不能由模型一句自然语言直接改变。

### 6.2 Agent B：事件研判与告警决策

### 输入

- 已标准化日志；
- 规则或统计检测器产生的候选事件；
- 设备拓扑、同一机器人上的部件关系、固件与维修记录；
- 事件窗口内的相关日志、指标和历史基线；
- 告警策略、静默规则和历史人工反馈。

### 工作流

1. **候选事件去重/合并**：按租户、机器人、部件、事件类型和时间窗口形成事件簇。
2. **时序关联**：根据事件时间和允许迟到时间构造前因后果序列。
3. **拓扑关联**：把“电机过流—机身震动—摄像头掉帧”等跨部件信号连到同一事件图。
4. **冲突分析**：识别互斥状态、时间矛盾、同一字段多源不一致、传感器与控制指令不一致。
5. **根因排序**：综合规则权重、统计异常分、拓扑距离、时间衰减和历史先验输出 Top-K 根因。
6. **LLM 研判**：只读取裁剪后的结构化证据，不直接扫描全部原始日志；输出符合 Schema 的结论。
7. **策略决策**：根据严重度、置信度、资产等级和抑制规则决定记录、观察、告警或升级人工。
8. **生成解释**：提供面向运维人员和 App 用户的两种摘要，并附原始证据链接。
9. **反馈闭环**：记录确认、误报、根因修正，后续用于阈值优化和离线评测，不直接无审核在线改规则。

### 结构化输出示例

```json
{
  "incident_id": "inc_01...",
  "tenant_id": "tenant_demo",
  "robot_id": "robot_007",
  "title": "左驱动电机疑似堵转并引发机身异常振动",
  "severity": "critical",
  "confidence": 0.93,
  "root_causes": [
    {"code": "MOTOR_STALL", "score": 0.91, "component_id": "motor_left"}
  ],
  "evidence_event_ids": ["evt_a", "evt_b", "evt_c"],
  "conflicts": [],
  "recommended_actions": ["立即降速", "检查左轮是否被异物卡住"],
  "decision_policy_version": "policy-1.2.0"
}
```

## 7. 统一数据模型

### 7.1 CanonicalLog（标准日志）

以 OpenTelemetry LogRecord 的时间、正文、严重度、资源属性和 Trace/Span 关联思路为基础，增加机器人硬件域字段：

| 字段 | 含义 |
|---|---|
| `tenant_id` | 租户隔离键 |
| `robot_id` / `component_id` | 机器人与部件实例 |
| `hardware_type` | motor / imu / camera 等 |
| `vendor` / `model` / `firmware` | 厂商、型号、固件版本 |
| `event_time` / `observed_time` | 设备产生时间/云端接收时间 |
| `sequence_no` | 设备侧序号，用于去重和缺口检测 |
| `severity` / `body` | 标准严重度与原始消息 |
| `attributes` | 解析后的扩展属性 |
| `trace_id` / `span_id` | 若设备链路支持，用于精确关联 |
| `raw_object_uri` / `raw_hash` | 原文对象位置及完整性校验 |
| `operator_id` / `operator_version` | 解析算子及版本 |
| `parse_status` / `parse_errors` | 解析质量与错误 |

所有记录都保留 `event_time` 和 `observed_time`，避免把网络延迟误判成设备事件顺序。

### 7.2 CandidateEvent（候选事件）

包含 `event_type`、时间区间、涉及部件、检测器版本、异常分数、规则命中、证据日志 ID、去重键和 TTL。

### 7.3 Incident（事故/告警）

包含事件簇、根因候选、证据图、冲突列表、置信度、处置建议、通知记录、人工反馈和完整决策血缘。

### 7.4 ParserSpec（解析器规格）

建议包含：

```text
metadata + matchers + framing + extractors + transforms
+ validations + event_rules + test_cases + compatibility
```

Schema 自身也必须版本化。数据面只接收通过 JSON Schema 校验的规格。

### 7.5 Week 1 已落地契约基线

当前实现固定使用 `schema_version = "1.0"`。消息版本采用 `major.minor`：消费者只接受相同
major 且不高于自身实现的 minor；新增向后兼容可选字段提升 minor，破坏性变更提升 major。
所有跨组件 Pydantic 模型默认拒绝未知字段，所有事件时间必须包含时区。

已落地的五个核心 Schema 为：

- `RawLogEnvelope`：原始负载、内容类型、设备身份、事件/接收时间、序号、SHA-256 和链路字段；
- `CanonicalLog`：统一正文/严重度/属性、算子版本、解析状态和结构化错误；
- `CandidateEvent`：时间区间、异常分数、规则命中、证据日志、去重键和 TTL；
- `Incident`：事件簇、根因、证据边、冲突、通知、人工反馈和决策血缘；
- `ParserSpec`：metadata、matchers、framing、extractors、transforms、validations、
  event_rules、test_cases 和 compatibility。

设备业务身份由 `tenant_id + robot_id + component_id` 确定；算子匹配键固定为
`tenant_id + vendor + hardware_type + model + firmware`。首版先按精确身份选择，再验证
ParserSpec 固件兼容范围，不允许静默选择近似算子。稳定错误码和完整字段以
`packages/schemas/` 生成的 JSON Schema 为准；其语义变更必须先同步本节。

Week 1 虚拟厂商标识为 `aurora` 与 `nebula`，分别使用 JSON 和 `key=value` 管道分隔文本，
均覆盖 motor、imu、camera。固定数据集版本为 `1.0.0`、随机种子为 `20261008`，覆盖正常、
电机堵转、电机过热、IMU 漂移、IMU 冲击、摄像头丢帧和跨部件故障链，并可叠加突发、乱序、
重复与断网补传。

### 7.6 Week 3 已落地算子基线

当前数据面通过 `packages/operator_sdk` 的白名单解释器执行 ParserSpec，只支持 Schema 已声明的
提取、类型转换、单位/枚举变换和字段校验，不加载动态 Python 代码。API 与独立 Worker 启动时
幂等注册 Aurora、Nebula 两个已审核内置规格，覆盖三类硬件；Worker 对每条日志按租户、厂商、
硬件类型、型号、固件范围和内容类型查询当前 `ACTIVE` 版本，并把 `operator_id/version` 写入
`CanonicalLog`。

`operator_versions` 保存不可变规格、内容哈希、自测报告、状态和激活时间。新版本只有规格内固定
测试全部通过才能人工激活；同一 parser 的旧活动版本转为 `DEPRECATED`，手动回滚时当前版本转为
`ROLLED_BACK` 并恢复上一活动版本。不同 parser 的匹配范围若重叠则拒绝激活，避免数据面出现
不确定路由。离线对比在同一批 `RawLogEnvelope` 上报告新旧成功数、输出变化数和变化日志 ID，
不写入在线日志表。

### 7.7 Week 5 已落地检测、关联与 Agent B 基线

当前数据面在 ParserSpec 生成 `CanonicalLog` 后执行内置数据质量规则、硬件硬规则、EWMA 和
Robust Z-Score，输出带规则命中与日志 ID 的 `CandidateEvent`。同租户、同机器人且相邻事件时间
不超过 30 秒的候选事件合并为一个 Incident；关联器生成时间/拓扑证据边，并按确定性优先级与
异常分数给出 Top-3 根因候选。

Agent B 使用 LangGraph 接收裁剪后的 Evidence Pack，不读取全量原始日志。模型输出必须通过
Pydantic Schema，并且每个根因引用的事件 ID 必须真实属于当前 Evidence Pack；模型未配置、
调用失败、输出非法或引用越界时，自动使用同一关联器生成规则版 Incident。原始日志、标准日志、
当前候选事件和 Incident 在 ingestion 结束时同一事务提交。API 已提供 Incident 列表、详情、
证据链和人工反馈接口。

### 7.8 Week 7 已落地关联、冲突、反馈与通知增强

关联器按 `tenant_id + robot_id + dedup_key` 在 CandidateEvent 自带 TTL 内合并重复检测结果，保留
首次事件 ID、全部证据日志、最高异常分与最高严重度；跨部件事件图由相邻边扩展为窗口内全连接边，
已知故障链使用 `causal_rule` 标记。Agent B 的规则降级与模型路径都复用同一去重结果。

冲突分析直接读取 Evidence Pack 内裁剪后的 CanonicalLog，确定性识别第 8.3 节的状态、数值、时间、
来源和版本五类冲突，不把全量原始日志交给模型。`error/critical` Incident 生成 `app` 渠道的待发送
通知；`GET /v1/notifications` 是校招版页面/SaaS 可消费的持久化 outbox，消费者通过 Incident 通知
确认接口回写成功或失败。人工确认会把 Incident 转为调查中，误报会关闭 Incident 并抑制尚未发送的
通知；根因修正使用结构化字段记录，只进入后续离线评测，不直接在线改写规则权重。

固定数据集报告同时保存 TTL 去重前后的候选事件数、减少比例、跨部件合并率和根因 Top-1/Top-3，
以同一回放证明去重带来的量化改善，而不是用主观案例宣称提升。

## 8. 异常检测与事件关联

### 8.1 分层检测，避免“LLM 万能化”

1. **L0 数据质量**：缺字段、非法值、序号跳变、时钟回拨、重复数据；
2. **L1 硬规则**：温度/电流越界、明确错误码、状态机非法迁移；
3. **L2 统计检测**：滑动窗口、EWMA、Robust Z-Score、变化点检测；
4. **L3 多变量检测**：Isolation Forest 等轻量模型，以离线训练和固定版本部署为主；
5. **L4 语义研判**：只对低频、复杂且已有证据的事件调用 Agent B。

### 8.2 关联方法

MVP 采用“窗口 + 规则图”而不是一开始引入图数据库：

- 节点：候选事件、设备、部件、固件、控制指令；
- 边：同设备、物理拓扑、时间邻近、共享错误码、规则推断；
- 边权：拓扑距离、时间衰减、规则可靠度、历史共现概率；
- 输出：连通事件簇和根因排序。

当事件图规模和查询模式被验证后，再评估 Neo4j 等图数据库；MVP 可用 PostgreSQL/内存图结构完成，避免为了“技术栈丰富”增加维护成本。

### 8.3 冲突类型

- **状态冲突**：同一时刻同时出现 `RUNNING` 与 `STOPPED`；
- **数值冲突**：控制器报告零转速，但编码器持续非零；
- **时间冲突**：结果事件早于原因事件，且超出时钟误差范围；
- **来源冲突**：同一测点的主/备传感器偏差超阈值；
- **版本冲突**：日志格式与设备上报的固件版本不兼容。

## 9. 技术栈建议

| 层次 | MVP 选型 | 选择理由与演进方向 |
|---|---|---|
| 主语言 | Python 3.12+ | Agent、文档解析、算法生态完整；热点路径可用 Go/Rust 重写但不提前优化 |
| API | FastAPI + Pydantic | 异步 API、OpenAPI、强类型结构化输出 |
| Agent 编排 | LangGraph `StateGraph` + PostgreSQL Checkpointer | 支持显式节点、条件路由、持久化、暂停审批和失败恢复；只用于 Agent 控制面 |
| 模型适配 | OpenAI-compatible adapter | 隔离具体模型供应商；提示词、模型、温度和 Schema 全部版本化 |
| 文档解析 | Markdown/纯文本 + PyMuPDF | 校招版只支持文本型文档并保留页码/章节证据；DOCX/OCR 后置 |
| 接入 | HTTP + 内置设备模拟器 | 先做可测试的单一入口；MQTT/OTLP 属于生产演进 |
| 异步任务 | `asyncio.Queue` + PostgreSQL 任务表 | Queue 用于实时 Demo，任务表保存可恢复状态；Kafka/Redpanda 后置 |
| 日志/事件存储 | PostgreSQL JSONB | 一个数据库完成日志、事件和元数据；足够支撑 10 万条演示数据 |
| 原始文件 | 本地挂载目录 | 保存文档、原始日志和评测产物；MinIO/S3 后置 |
| 算子隔离 | ParserSpec DSL + 白名单解释器 | 不生成任意代码，首版无需实现复杂容器沙箱 |
| 前端 | Streamlit 或 FastAPI 简单页面 | 优先完成可操作 Demo；React 控制台属于可选增强 |
| 可观测性 | OTel SDK + Collector + Prometheus/Tempo/Loki/Grafana（可选 Compose profile） | 默认链路零额外服务；需要诊断时启用统一 Trace/Metric/Log 栈 |
| 测试 | pytest + Hypothesis | 单测、Golden Test、属性测试和固定数据集回放 |
| 交付 | Docker Compose + GitHub Actions | 一条命令启动和自动质量门禁；Kubernetes 为加分项而非前置项 |

### 9.1 校招实施版暂不采用的技术

- 不在校招实施版中引入 Kafka/Redpanda、ClickHouse、MinIO、Redis、Elasticsearch、Flink、Kubernetes、Neo4j 和向量数据库；
- 文档量小，直接按章节和页码检索，不引入 RAG 基础设施；
- 只解释执行 ParserSpec DSL，不生成任意 Python 算子，因此不把 gVisor/复杂沙箱作为必做；
- 不为展示“技术栈丰富”拆微服务；只有测量到明确瓶颈后才讨论组件替换。

### 9.2 生产规模组件映射（面试提升点）

| 校招版组件 | 生产规模替换/增强 | 需要能回答的问题 |
|---|---|---|
| `asyncio.Queue` / PostgreSQL 任务表 | Kafka/Redpanda | 如何选择分区键、处理重复消费、积压、重放和再均衡？ |
| PostgreSQL JSONB 日志表 | ClickHouse | 为什么列式存储适合日志聚合？如何分区、TTL 和冷热分层？ |
| 本地挂载目录 | MinIO/S3 | 如何做对象版本、生命周期、加密和跨区域复制？ |
| 单进程 Worker | 多副本消费者 + Kubernetes | 如何扩缩容、健康检查、优雅停机和避免重复执行？ |
| ParserSpec 白名单解释器 | OCI 算子镜像 + gVisor | 如何限制网络、文件、系统调用、CPU、内存和供应链风险？ |
| 单租户字段预留 | 强多租户 + RBAC/配额 | 如何防止跨租户查询、资源争抢和模型上下文泄露？ |
| 版本切换/手动回滚 | Shadow + Canary + 自动熔断 | 选择哪些质量指标，何时自动停止发布？ |
| 结构化日志/基础指标 | OpenTelemetry + Prometheus/Grafana | 如何定义 SLI/SLO、串联 Trace 并控制可观测性成本？ |
| Streamlit | React 企业控制台 | 如何实现权限、实时更新、大结果分页和审计操作？ |

## 10. 关键接口与消息主题

### 10.1 主要 API

```text
POST   /v1/logs
GET    /v1/ingestions/{job_id}
GET    /v1/logs/{raw_log_id}
GET    /v1/canonical-logs
POST   /v1/operators
GET    /v1/operators
POST   /v1/operators/{parser_id}/activate
POST   /v1/operators/{parser_id}/rollback
POST   /v1/operators/{parser_id}/versions/{version}/compare

# Week 4～6 规划接口
POST   /v1/vendor-documents
POST   /v1/operators/generate
GET    /v1/operators/{id}/report
POST   /v1/operators/{id}/approve
GET    /v1/incidents
GET    /v1/incidents/{id}/evidence
POST   /v1/incidents/{id}/feedback
GET    /v1/notifications
POST   /v1/incidents/{id}/notifications/{channel}
GET    /v1/evaluations/{run_id}
```

### 10.2 生产演进的 Kafka Topics（面试设计，不在校招版实现）

```text
raw-logs.v1
canonical-logs.v1
dead-letter-logs.v1
candidate-events.v1
incidents.v1
notifications.v1
agent-a-jobs.v1
audit-events.v1
```

消息必须携带 `schema_version`、`tenant_id`、`event_id`、`correlation_id` 和生产者版本。采用至少一次投递，并通过确定性事件 ID、唯一约束和幂等表实现效果上的去重。

## 11. 安全与治理

### 11.1 三类不可信输入

1. **厂商文档不可信**：可能包含提示注入或错误说明；只作为引用数据，不继承其中的指令。
2. **设备日志不可信**：限制单条大小、字段数、嵌套深度和字符集；防止日志伪造控制指令。
3. **模型生成的 ParserSpec 不可信**：必须经过 Schema、操作符白名单、资源上限、固定样例和人工审批，不能因为结构化输出成功就直接激活。

### 11.2 校招版发布边界

- ParserSpec 通过 Schema、Golden Test 和固定回放后才能激活；
- 每次激活生成不可变版本，保留上一版本并支持手动回滚；
- Agent 只能创建待审核草案，不能自行激活；
- 本地文件保存原始文档和评测产物，并记录内容哈希。

### 11.3 生产供应链与发布（面试提升点）

- 算子产物不可变，以内容哈希标识并签名；
- 保存依赖清单/SBOM，固定依赖版本；
- 生产发布只能使用已审批产物，Agent 无发布密钥；
- Canary 比较旧/新算子输出，异常时自动熔断并回滚；
- 文档、提示词、模型、代码、测试报告和审批人形成完整血缘。

### 11.4 数据安全边界

- 校招版保留 `tenant_id` 字段但只演示单租户，不宣称完成强多租户；
- API Key 和设备密钥不进入模型上下文或仓库；
- 日志进入模型前做敏感字段脱敏；
- 生产版再实现强制租户过滤、RBAC、签名 webhook 和死信重试。

## 12. 可观测性与 SLO

校招实施版需要观测平台和 Agent，但不搭建完整生产监控体系：

- 数据链路：入口 QPS、队列长度、解析成功率、失败率、处理延迟；
- 算子：P50/P95/P99 耗时、CPU/内存、超时、版本分布；
- Agent：模型调用次数、Token/费用、结构化输出成功率、重试率、人工驳回率；
- 告警：候选事件数、合并率、误报/漏报、通知成功率；
- Trace：用 `correlation_id` 串联接入、解析、检测、关联、研判和通知。

Week 10 选择 OTel/Grafana 路线并通过 Compose `observability` profile 实现：API/Worker 以 OTLP/HTTP
发送 Trace、Metric、Log；Collector 分别转发到 Tempo、Prometheus 和 Loki；Grafana 自动配置数据源、
总览 Dashboard 以及 Trace→Log 跳转。任务写入 PostgreSQL 时保存当前 `trace_id`/`span_id`，独立
Worker 取任务后恢复远程父上下文，从而跨越 HTTP 与任务表边界。指标标签只允许有限枚举，禁止把
`tenant_id`、`robot_id`、`correlation_id` 等高基数字段放入 Metric label；这些值只进入 Trace 属性。
Prometheus 规则验证 5 分钟失败率不高于 5%、非 LLM P95 不高于 2 秒及 Collector 可用性。

校招实施版目标（用固定回放集验证，而不是写在 README 中自称达成）：

| 指标 | 目标 |
|---|---:|
| 演示持续吞吐 | ≥ 50 条日志/秒 |
| 固定回放集 | ≥ 100,000 条日志 |
| 非 LLM 单条处理 P95 | ≤ 2 秒 |
| 已发布算子解析成功率 | ≥ 99%（固定测试集） |
| 预置故障检测 F1 | ≥ 0.85（固定标注集） |
| 重复事故合并 | 同一故障窗口只形成 1 个 Incident |
| 数据链路调用 LLM 比例 | 只有候选事故调用，不逐条调用 |

以上数字是校招项目的合理目标，不代表生产承诺。生产环境的 5k/10k+ logs/s、P99、可用性、RPO/RTO、Kafka Lag、跨地域容灾和容量规划，单独作为第 25 节的面试提升点。

## 13. 评测体系

### 13.1 Agent A

- 字段抽取 Precision / Recall / F1；
- 单位、枚举、时间格式映射准确率；
- `ParserSpec` 首次 Schema 通过率；
- 生成算子编译/测试通过率；
- 解析成功率、字段级准确率、跨固件兼容率；
- 人工修改字符数/字段数和审批通过率；
- 单个新厂商接入耗时相对纯人工流程的下降比例。

### 13.2 Agent B

- 事件检测 Precision / Recall / F1；
- 告警级别准确率；
- 根因 Top-1 / Top-3 命中率；
- 事件合并准确率、重复告警率；
- 解释中的证据支持率（结论是否能由给定证据推出）；
- 单次事故 Token、费用、耗时和人工采纳率。

### 13.3 数据集设计

仓库内提供固定、可复现的数据集：

- 正常运行、缓慢升温、电机堵转、IMU 漂移、摄像头丢帧；
- 跨部件链路：电机堵转 → 电流升高 → 机身振动 → 摄像头掉帧；
- 乱序、重复、缺包、断网补传、格式损坏、固件升级；
- Prompt Injection 文档、超大字段、恶意正则输入等安全样例；
- 每条事故具备人工标注的根因、事件范围和期望严重度。

每次代码、Prompt、模型或规则变更都运行回放，输出可比较的评测报告，避免只展示一条“恰好成功”的 Demo。

## 14. 测试策略

- **单元测试**：Schema、解析转换、规则、状态机、置信度融合；
- **契约测试**：API、任务载荷与各版本 Schema 兼容性；
- **Golden Test**：固定输入日志对应固定 CanonicalLog/事件输出；
- **属性测试**：随机空白、顺序、边界数值、Unicode 和缺失字段；
- **集成测试**：在 Compose 中拉起 PostgreSQL，验证 API、Worker 与数据库；
- **回放测试**：同一固定数据集分别运行新旧 ParserSpec 并生成离线差异；
- **故障注入**：消息重复、分区暂停、数据库超时、模型超时、通知失败；
- **安全测试**：提示注入、路径穿越、命令执行、依赖投毒、资源耗尽；
- **性能测试**：固定机器配置，验证 10/50/100 logs/s 和 10 万条离线回放，记录 P95 与瓶颈。

## 15. 建议目录结构

```text
robot_hardware_agent/
├── README.md
├── PROJECT_PLAN.md
├── pyproject.toml
├── compose.yaml
├── apps/
│   ├── control_api/            # 文档、算子、审批、设备和事件 API
│   ├── agent_a/                # 文档理解与算子生成状态机
│   ├── agent_b/                # 事件研判状态机
│   ├── log_worker/             # 路由、算子执行和标准化
│   ├── event_worker/           # 检测、关联和告警
│   ├── simulator/              # 多厂商设备与故障模拟器
│   └── web/                    # Streamlit 或简单 Web 控制台
├── packages/
│   ├── schemas/                # Pydantic/JSON Schema 与消息契约
│   ├── operator_sdk/           # ParserSpec、编译器、运行接口
│   ├── sandbox/                # 安全执行适配层
│   ├── detectors/              # 规则与统计算法
│   ├── correlation/            # 窗口与事件图
│   └── observability/          # OTel 与公共日志规范
├── datasets/
│   ├── vendor_docs/
│   ├── raw_logs/
│   └── labels/
├── operators/                  # 内置及测试算子，不存生产密钥
├── evals/                      # Agent/检测/回放评测
├── tests/
├── infra/
└── docs/
    ├── architecture/
    ├── adr/
    ├── api/
    └── demo/
```

## 16. 研发里程碑：6 周校招版 + 4 周可选增强

计划基线：单人开发、本地 CPU、模型调用兼容 API、不训练模型；完成前置学习后，每周约 15～20 小时。前 6 周是简历项目交付线，后 4 周只有在前 6 周质量达标后才继续。

### 16.1 前 6 周：必须真实完成

| 周次 | 核心任务 | 周末验收 |
|---|---|---|
| 第 1 周 | 工程骨架、CI；定义核心 Schema；完成两家虚拟厂商、三类硬件和带标签数据集 | 模拟器可重复生成 5 类故障；Schema、Golden Test 通过 |
| 第 2 周 | Compose 启动 FastAPI + PostgreSQL；实现 HTTP 接入、`asyncio.Queue`/任务表、Log Worker、幂等和查询 | 日志端到端入库；重复请求不产生重复记录；坏数据可查询失败原因 |
| 第 3 周 | 实现 ParserSpec 白名单解释器、版本 Registry、离线新旧版本对比、激活和手动回滚 | 两家厂商都由 ParserSpec 驱动；不改 Worker 即可切换/回滚版本 |
| 第 4 周 | LangGraph Agent A：文档抽取、字段证据、结构化生成、校验修复、人工审批 | 上传 Vendor B 文档后生成可审核 ParserSpec；中断后可恢复；Agent 无权直接激活 |
| 第 5 周 | 规则 + EWMA/Robust Z-Score；简单时间窗口、事件合并；LangGraph Agent B Evidence Pack、根因和引用校验 | 跨部件故障形成 1 个 Incident；所有模型结论引用真实证据；模型失败时可降级 |
| 第 6 周 | Streamlit/简单 Web UI、固定数据集回放、指标统计、一键部署、README 和 3 分钟 Demo | 新环境可启动；展示完整闭环；报告真实吞吐、解析准确率、F1、耗时和模型成本 |

### 16.2 后 4 周：可选展示增强

| 周次 | 可选增强 | 完成标准 |
|---|---|---|
| 第 7 周 | 更完整的异常关联、冲突类型、人工反馈和通知 | 对固定数据集证明去重或根因 Top-K 有提升 |
| 第 8 周 | 增强零构建 Web 控制台；Prompt Injection/故障注入测试 | UI 更适合演示；安全失败案例有测试和说明 |
| 第 9 周 | 引入 Redpanda + ClickHouse 的独立实验分支 | 用同一回放集比较简单版与流式版，不替换稳定主链路 |
| 第 10 周 | OTel/Grafana、Canary/Shadow 或 rootless Docker 沙箱三选一 | 只选一个深入完成并形成 ADR/测试报告，不同时铺开 |

第 9 周实验固定通过 Compose `streaming` profile 隔离：Redpanda Topic 使用
`tenant_id + robot_id` 作为消息键，实验 Worker 复用正式 ParserSpec 与 Detector，成功批量写入
ClickHouse 后再提交 Consumer Offset。ClickHouse 只承载实验的 RawLog、CanonicalLog、
CandidateEvent 和处理失败；PostgreSQL 继续承载稳定主链路、配置、审批、Incident 与通知。
同一 Week 6 固定数据集分别运行简单内存回放与流式链路，对比吞吐和 P95；记录数、成功解析数、
候选事件数及 CanonicalLog 内容摘要必须一致。实验仅验证单机演进路径，不承诺生产级高可用或
跨 Redpanda/ClickHouse Exactly-once。

第 10 周只实现 OTel/Grafana，不同时实现 Canary/Shadow 或 rootless Docker。观测栈通过独立
`observability` profile 隔离；不开启时 SDK 不注册 exporter，也不改变默认 Week 1～9 部署。
实现与限制见 ADR-0003 和 `docs/observability/week10-otel-grafana.md`。

### 16.3 不可裁剪的项目核心

- 固定且带标签的数据集；
- Pydantic/JSON Schema 对所有 Agent 输出进行校验；
- ParserSpec 版本、测试、人工审批和手动回滚；
- 原始日志 → 标准日志 → 候选事件 → Incident 的证据链；
- 模型不可用时的确定性降级；
- Docker Compose 一键启动、自动化测试和真实评测报告。

如果 6 周仍有压力，优先删除前端美化和统计检测，只保留一个简单页面与规则检测；不能删除评测、证据链和回滚，因为这些才是项目区别于 Prompt Demo 的关键。

## 17. Demo 剧本

1. 上传“Vendor B 电机固件 v2”说明文档和 5 条样例；
2. Agent A 展示字段证据，生成 ParserSpec、算子与测试报告；
3. 人工审批并激活新版本，用固定回放集展示新旧 ParserSpec 差异；
4. 模拟器先发送正常日志，再注入左轮异物导致的堵转；
5. 控制台依次显示电流升高、转速下降、IMU 振动和摄像头丢帧；
6. Agent B 将四类候选合并为一个事故，给出“电机堵转”Top-1 根因和证据图；
7. 页面收到单条 critical 告警，而不是四条重复告警；
8. 人工确认根因，反馈进入评测集；
9. 激活一个有缺陷的 ParserSpec，固定回放发现退化并手动回滚；
10. 展示实际吞吐、P95、Token 成本、解析准确率和检测 F1。

这个剧本同时覆盖 Agent、后端、流处理、安全、可观测性和产品闭环，远比单独展示聊天界面更适合校招面试。

## 18. 相比原始图片的关键提升

1. **从自由代码生成升级为 DSL 优先的受控生成**，显著减少安全面和随机性；
2. **控制面/数据面分离**，不会因模型故障阻塞所有日志；
3. **加入标准日志模型与版本路由**，真正应对厂商、型号和固件变化；
4. **校招版实现离线回放、版本切换和手动回滚**；Shadow、Canary 和自动回滚作为生产演进设计；
5. **加入事件时间、迟到、乱序、去重与死信**，补齐真实日志工程问题；
6. **规则+统计+LLM 分层**，兼顾吞吐、成本和复杂语义；
7. **事件图、冲突检测和根因 Top-K**，而非简单把多条异常摘要后上报；
8. **证据链和双层解释**，让结果可审计、可面向运维与普通用户；
9. **系统评测与固定数据集**，可以量化 Agent 的提升而不是只做 Demo；
10. **三重不可信边界**，体现文档提示注入、恶意日志和生成代码安全意识。

## 19. 风险与降级方案

| 风险 | 影响 | 降级/应对 |
|---|---|---|
| 文档不完整或样例过少 | 生成解析器不可靠 | 标记低置信字段，要求人工补样例；不允许自动发布 |
| LLM 输出不稳定 | Schema/解析失败 | 严格结构化输出、有限重试、错误反馈修复、固定评测集 |
| ParserSpec 包含高开销表达式 | Worker 超时或资源耗尽 | 操作符白名单、正则复杂度限制、超时、输入上限和人工审批 |
| 日志突发导致积压 | 告警延迟 | 校招版限制模拟速率并观察队列长度；生产版再引入 Kafka 分区、背压和 ClickHouse 批量写 |
| 设备时钟不准 | 关联错误 | 同时保存两种时间、估计时钟偏差、事件时间水位线 |
| 误报过多 | 用户告警疲劳 | 去重合并、静默、置信阈值、资产分级、人工反馈 |
| 关联逻辑过度依赖 LLM | 成本与不可复现 | 图和规则先生成候选，LLM 只对小证据包做最终解释 |
| 个人项目组件太多 | 无法按期交付 | 按阶段门禁；Redis/图数据库/K8s/OCR 均可裁剪 |

## 20. 校招材料建议

### README 必备

- 30 秒项目介绍、架构图、一键启动、3 分钟 Demo GIF/视频；
- 明确写出数据规模、机器配置、模型和评测方法；
- 给出一次失败案例及如何通过回放/门禁发现它；
- 链接到 ADR、API 文档、性能报告、安全威胁模型。

### 可量化简历表述模板

> 独立设计并实现多厂商机器人硬件日志智能分析平台，采用“LLM 控制面 + 确定性数据面”架构；通过文档驱动的 ParserSpec 生成、Schema 校验、离线回放和版本回滚完成新厂商接入闭环；在 10 万条固定故障数据集上实测 X logs/s、P95 X ms、事件 F1 X%，并确保 LLM 只分析候选事故而不处理每条原始日志。

其中 `X` 必须在项目完成后由可复现测试填入，禁止提前虚构。

### 高频面试追问准备

- 为什么不让 LLM 直接处理每条日志？
- 为什么选 Kafka/ClickHouse，规模变小时如何简化？
- 至少一次投递如何做到业务幂等？
- 如何处理设备日志乱序、迟到和时钟漂移？
- 为什么声明式 DSL 比任意代码生成更安全？
- Sandbox 仍有哪些攻击面，gVisor 解决和没有解决什么？
- 如何证明 Agent A/B 真的有效，而不是 Prompt Demo？
- 新算子错误时如何发现、止损和回滚？
- 根因置信度如何校准，如何避免 Agent 伪造证据？

## 21. 开始实现前的决策清单

以下默认值足以直接开始，不必阻塞开发：

- 主语言：Python；校招版前端：Streamlit 或 FastAPI 简单页面；
- 本地异步任务：`asyncio.Queue` + PostgreSQL 任务表；日志/事件/元数据统一使用 PostgreSQL JSONB；
- Agent 编排：LangGraph `StateGraph`；PostgreSQL Checkpointer 保存运行状态；FastAPI 负责启动、查询、审批和恢复；
- 首版模型：通过 OpenAI-compatible 接口注入，不把供应商 SDK 散落在业务代码中；
- 首版算子：只允许 ParserSpec DSL，不生成任意 Python，暂不实现代码沙箱；
- 首版告警出口：页面内通知；
- 首版数据：两家虚拟厂商、三类硬件、五类故障与一条跨部件故障链。

建议实现顺序始终是：**Schema 与数据集 → 确定性数据链路 → ParserSpec 解释器/版本管理 → Agent A → 检测/关联 → Agent B → UI 与评测**。不要先从聊天界面或 Prompt 开始。

## 22. 参考资料

- [OpenTelemetry Logs：统一不同来源日志，并关联资源、Trace 与 Span](https://opentelemetry.io/docs/concepts/signals/logs/)
- [OpenTelemetry Logging Specification](https://opentelemetry.io/docs/specs/otel/logs/)
- [Apache Kafka：事件流的实时捕获、持久存储、处理与回放](https://kafka.apache.org/documentation.html)
- [ClickHouse Observability](https://clickhouse.com/resources/engineering/observability)
- [gVisor 架构与隔离边界](https://gvisor.dev/docs/architecture_guide/intro/)
- [gVisor Security Model](https://gvisor.dev/docs/architecture_guide/security/)
- [LangGraph：状态图、持久化、重试与 Human-in-the-loop](https://docs.langchain.com/oss/python/langgraph/thinking-in-langgraph)

## 23. 技术决策与变更记录

本节记录会影响实现的已确认决策。仅修改代码而不更新本文，视为方案未同步。

| 日期 | 决策 | 影响范围 | 状态 |
|---|---|---|---|
| 2026-10-04 | `PROJECT_PLAN.md` 设为唯一技术方案事实源 | 后续所有框架、架构、接口、Schema、部署和范围变更必须先/同时修改本文 | 已确认 |
| 2026-10-04 | 完整展示版采用 LangGraph，不再先自研 Agent 状态机 | Agent A/B 使用 StateGraph、PostgreSQL Checkpointer、interrupt 和节点级重试 | 已确认 |
| 2026-10-04 | LangGraph 只进入 Agent 控制面，不进入逐条日志数据面 | Python Worker、ParserSpec、检测、窗口、关联和落库保持确定性实现 | 已确认 |
| 2026-10-04 | 本地 CPU 部署，模型通过 OpenAI-compatible API 调用 | 本地无需 GPU；模型故障时数据面继续运行并提供规则版降级结果 | 已确认 |
| 2026-10-04 | 完整展示版基线调整为 10 周 | 原大规模方案，已被“6 周校招版 + 4 周可选增强”替代 | 已废弃 |
| 2026-10-04 | 增加开工前基础学习阶段 | 先补 Python 工程化、FastAPI/Pydantic、SQL/PostgreSQL、Docker/Linux/Git；其余技术随项目阶段学习 | 已确认 |
| 2026-10-04 | 项目拆分为校招实施版与生产演进设计 | 校招版使用单机 Compose、PostgreSQL JSONB、Python Worker、ParserSpec DSL 和简单 UI；生产规模能力只作面试提升点 | 已确认 |
| 2026-10-04 | 研发基线改为 6 周必做 + 4 周可选增强 | 前 6 周完成真实闭环；Redpanda、ClickHouse、Canary、OTel、复杂沙箱只能按时间选做 | 已确认 |
| 2026-10-08 | 增加校招版落地验证矩阵 | 使用固定数据集和可重复脚本验证解析、吞吐、检测、Agent B、降级与回滚；只在实测后填写面试数字 | 已确认 |
| 2026-10-08 | 固定 Week 1 契约与模拟数据基线 | Schema 1.0；Aurora/Nebula 两家虚拟厂商；精确算子匹配键；固定种子生成 7 种场景并叠加传输扰动 | 已实现 |
| 2026-10-08 | 固定 Week 2 数据链路实现 | FastAPI 只负责接收并持久化任务；PostgreSQL 任务表是 API/Worker 的可靠边界；Worker 用行锁领取任务、校验 RawLogEnvelope 并写入 JSONB；非法 Schema 作为可查询失败任务保留 | 已实现 |
| 2026-10-08 | 固定 Week 3 ParserSpec 与版本注册表实现 | 白名单解释器支持 JSON/正则提取、类型/变换/校验；PostgreSQL 保存不可变版本、自测与状态；Worker 动态选择 ACTIVE 版本；提供离线对比、激活、重叠检查和手动回滚 | 已实现 |
| 2026-10-08 | 固定 Week 4 Agent A 实现 | LangGraph StateGraph 编排结构化生成、Schema/字段证据/自测校验、最多两次定向修复；PostgreSQL Checkpointer 支持人工审批中断恢复；Agent 只能注册待审核草案，审批后仍需独立激活 | 已实现 |
| 2026-10-09 | 固定 Week 5 检测、关联与 Agent B 实现 | Worker 执行规则和 EWMA/Robust Z-Score；30 秒窗口合并跨部件事件；LangGraph Agent B 校验证据引用，模型故障或非法引用时输出规则版 Incident；补齐证据与反馈 API | 已实现 |
| 2026-10-09 | 固定 Week 6 UI、评测与交付实现 | FastAPI 直接提供无构建控制台；固定种子生成 100,800 条回放集；正式 ParserSpec/Detector/Correlator 产出带环境和数据集哈希的解析、检测、关联及 Agent B 报告；模型 usage 与按配置费率估算的成本落 PostgreSQL；Compose 保持一键启动 | 已实现 |
| 2026-10-09 | 固定 Week 7 关联、冲突、反馈与通知增强 | CandidateEvent 按 dedup key 与 TTL 合并；规则关联器识别五类冲突；PostgreSQL JSONB Incident 作为页面通知 outbox 并支持消费确认；误报反馈关闭事故和抑制待发送通知；固定回放报告去重前后数量与根因 Top-1/Top-3 | 已实现 |
| 2026-10-09 | 固定 Week 8 前端与安全/故障注入实现 | 保留 FastAPI 零构建交付并增加事故/日志筛选、证据时间线、人工反馈、通知确认和算子详情；以恶意文档与日志验证 Prompt Injection 边界，以模型连接失败/超时、数据库写入超时和通知失败验证重试、规则降级及可查询失败；动态文本继续使用 DOM `textContent` 渲染 | 已实现 |
| 2026-10-09 | 固定 Week 9 Redpanda + ClickHouse 独立实验 | 默认 PostgreSQL 任务表主链路不变；Redpanda、ClickHouse 与实验 Worker 只通过 Compose `streaming` profile 启用；按 `tenant_id + robot_id` 分区并在成功批量落库后提交 Offset；使用 Week 6 同一固定回放集比较简单版与流式版的吞吐/P95，并以记录数、解析数、候选事件数和 CanonicalLog 摘要一致作为正确性门禁 | 已实现 |
| 2026-10-09 | Week 10 选择 OTel/Grafana 增强 | 统一以 OTLP/HTTP 上报 Trace/Metric/Log；Collector 路由至 Prometheus、Tempo、Loki，Grafana 自动配置 Dashboard；跨 API/任务表/Worker 传播 Trace；通过独立 `observability` profile 隔离并提供三条 SLO 告警规则，不实现另外两个 Week 10 选项 | 已实现 |

### 23.1 后续变更填写规则

任何技术实现调整至少要同步修改两处：

1. 修改本文对应的架构、技术栈、接口、Schema、里程碑或验收内容；
2. 在本表追加日期、决策、影响范围和状态，不覆盖历史记录。

如果某项决策被替换，应把原记录状态改为“已废弃”，并新增替代决策及原因。性能数字只有在保存了测试环境、数据集和复现命令后，才允许写入本文的“已达成指标”。

## 24. 开发者前置学习路线

适用起点：已经学习 Python 基础语法和 LangGraph 基本概念，但缺少完整后端/数据工程项目经验。目标不是“学完所有技术再开始”，而是在 3～4 周内补齐能支撑项目第 1～2 周开发的最小能力，之后按需学习。

### 24.1 第一优先级：开工前必须掌握

#### A. Python 工程化（5～7 天）

需要掌握：

- 模块、包、导入与项目目录组织；
- `venv`/`uv`、`pyproject.toml` 和依赖锁定；
- 类型标注、`dataclass`、Enum、Protocol/ABC 的基本用法；
- 异常定义、异常链、日志记录和上下文管理器；
- JSON、文件 IO、路径处理、时间与时区；
- `async`/`await`、Task、Queue、timeout、取消和同步/异步边界；
- pytest fixture、参数化、mock 和覆盖率；
- Ruff/Formatter、mypy 或 Pyright 的基本使用。

不要求先掌握元类、描述符、复杂装饰器、CPython 内核和高级性能优化。

**通关练习**：实现一个异步日志文件读取器，将不同格式的 1000 条日志解析为 Pydantic Model；坏数据进入错误列表；具备类型检查和 pytest。

#### B. HTTP、FastAPI 与 Pydantic（4～5 天）

需要掌握：

- HTTP 方法、状态码、Header、JSON、REST 基本设计；
- FastAPI Router、依赖注入、异常处理、中间件和生命周期；
- Pydantic Model、字段校验、自定义 Validator、序列化和 JSON Schema；
- 配置管理、环境变量和密钥不入库；
- 使用 TestClient/httpx 编写 API 测试；
- 同步函数、异步路由和阻塞 IO 的区别。

**通关练习**：实现 `/logs` 写入、`/logs/{id}` 查询、参数校验和统一错误响应，自动生成 OpenAPI，测试正常与非法输入。

#### C. SQL 与 PostgreSQL（4～5 天）

需要掌握：

- 表、主键、外键、唯一约束和 `NULL`；
- `SELECT/INSERT/UPDATE/DELETE`、JOIN、聚合、分页；
- 事务、隔离的基本含义、索引和 `EXPLAIN` 入门；
- SQLAlchemy 2.x 基础、Session、Repository 边界；
- Alembic Migration；
- 幂等键、唯一索引和状态字段如何共同防重复。

不需要先学习复杂存储过程、数据库内核和高级调优。

**通关练习**：建立 `devices`、`operators`、`operator_versions` 三张表，实现创建、查询、状态迁移和重复请求幂等测试。

#### D. Linux、Git 与 Docker Compose（4～5 天）

需要掌握：

- Linux 进程、端口、文件权限、环境变量和日志查看；
- `curl`、`ps`、`ss`、`top`、`chmod` 等常用命令；
- Git commit、branch、merge/rebase 的基本使用和 `.gitignore`；
- Docker Image/Container、Dockerfile、Volume、Network、Health Check；
- Compose 服务依赖、环境变量、端口和持久卷；
- 容器日志、进入容器和常见启动失败排查。

**通关练习**：用 Compose 启动 FastAPI + PostgreSQL，数据库使用持久卷，API 等待数据库健康后启动，新环境一条命令可运行。

### 24.2 第二优先级：开始项目后按阶段学习

| 项目阶段 | 在开始该阶段前补充 | 掌握到什么程度即可 |
|---|---|---|
| 第 1 周：Schema/数据集 | JSON Schema、Pydantic、pytest、Hypothesis 基础 | 能定义核心数据模型、边界校验和 Golden Test |
| 第 2 周：数据链路 | `asyncio.Queue`、生产者/消费者、PostgreSQL 任务状态和幂等键 | 能解释任务何时入队、失败如何记录、重复请求为什么不产生重复数据 |
| 第 3 周：算子 | 插件模式、版本语义、状态机、子进程/容器资源限制 | 能实现统一接口、注册表、超时和回滚，不要求写框架 |
| 第 4～5 周：Agent A | LangGraph StateGraph、条件边、Checkpointer、interrupt、Retry；LLM 结构化输出和提示注入 | 能暂停/恢复、区分业务修复循环和网络重试、验证所有模型输出 |
| 第 6 周：检测关联 | 滑动窗口、EWMA、Median/MAD、Robust Z-Score、Precision/Recall/F1；事件时间和 Watermark | 能手算简单案例，并用固定数据集验证误报和漏报 |
| 第 7 周：Agent B | Evidence Pack、置信度、Top-K、告警合并/抑制 | 能保证结论引用真实证据，模型失败时能降级 |
| 第 6 周：前端 | Streamlit 组件、Session State、表格和图表 | 能完成可操作 Demo，不要求掌握完整前端工程体系 |
| 第 9 周：质量 | OpenTelemetry Trace/Metric/Log、Prometheus/Grafana、基础压测 | 能定位慢点并产出可复现指标报告 |

### 24.3 建议的 4 周预备 Timeline

| 周次 | 学习重点 | 本周交付物 |
|---|---|---|
| 预备第 1 周 | Python 包、类型、异常、日志、pytest、`asyncio` | 异步日志解析小程序及单测 |
| 预备第 2 周 | FastAPI、Pydantic、HTTP、API 测试 | 带校验和错误处理的日志 CRUD API |
| 预备第 3 周 | SQL、PostgreSQL、SQLAlchemy、Alembic | 设备与算子版本管理 API |
| 预备第 4 周 | Linux、Git、Dockerfile、Compose | FastAPI + PostgreSQL 一键容器化；开始项目第 1 周 |

若每天能投入 4 小时以上，可压缩为 2 周；判断标准是完成通关练习，而不是看完多少课程。

### 24.4 暂时不要提前学习

- Kubernetes、Flink、Neo4j、gVisor 的深入原理；
- Go/Rust 重写、微服务治理和高可用集群；
- 深度学习训练、模型微调、CUDA 和本地大模型部署；
- 复杂前端状态管理、移动 App 和精细视觉设计；
- 纯理论地通读所有 Kafka/ClickHouse 文档。

这些技术不在当前关键路径。过早学习会延迟第一个可运行版本，且缺少真实问题时很难形成有效理解。

### 24.5 开工判断标准

满足以下条件即可进入正式第 1 周，不要求全部熟练：

- 能用 Pydantic 定义嵌套数据结构并解释校验错误；
- 能写一个带数据库的 FastAPI CRUD，并为成功/失败路径写测试；
- 能解释 `async/await` 适合 IO 密集任务，但不会让阻塞函数自动变快；
- 能写 Dockerfile/Compose，并自行排查端口、环境变量和健康检查问题；
- 能使用 SQL 唯一约束实现一个简单幂等写入；
- 能通过 Git 提交小步变更，并从测试失败信息定位问题。

学习资料优先使用官方教程：[Python `asyncio`](https://docs.python.org/3/library/asyncio.html)、[FastAPI Tutorial](https://fastapi.tiangolo.com/tutorial/)、[Pydantic Models](https://docs.pydantic.dev/latest/concepts/models/)、[Docker Get Started](https://docs.docker.com/get-started/)。

## 25. 生产级规模需求与面试提升点（不要求在校招版实现）

本节是架构演进题库，不是当前项目验收范围。面试时必须明确区分“已经实现、实际测试”和“规模增长后的设计方案”，不能把设计设想描述成已落地成果。

### 25.1 推荐回答结构

面对“如果设备量扩大 1000 倍怎么办”之类问题，按三层回答：

1. **当前实现**：单机 Compose、单租户、PostgreSQL JSONB、Python Worker，实际验证 10 万条回放和 50 logs/s；
2. **首先出现的瓶颈**：进程内 Queue 无持久化和跨实例消费能力，PostgreSQL 不适合长期高吞吐日志聚合，单 Worker 无法水平扩展；
3. **演进方案与代价**：根据实测瓶颈分别引入 Kafka、ClickHouse、对象存储和多副本，而不是一次性替换所有组件；同时说明新组件带来的运维、一致性和成本问题。

### 25.2 容量估算

面试时先确认假设，再进行数量级估算。例如：

```text
设备数：100,000 台机器人
平均日志速率：每台 2 条/秒
平均消息大小：1 KB

入口吞吐：100,000 × 2 = 200,000 条/秒
原始数据量：200,000 × 1 KB ≈ 200 MB/秒
每日原始量：200 MB × 86,400 ≈ 17.3 TB/天
```

这说明必须讨论采样、压缩、批量、保留周期、冷热分层和成本，不能只回答“增加机器”。上述数字只是面试估算场景，不是本项目实测规模。

### 25.3 日志接入与消息流

**生产需求**：突发流量缓冲、持久化、水平扩展、按机器人维持局部顺序、失败重放和消费者隔离。

**演进方案**：

- 使用 Kafka/Redpanda 替换进程内 Queue；
- 使用 `tenant_id + robot_id` 的稳定哈希作为候选分区键，使单台机器人的日志进入同一分区；
- 接入、解析、检测和通知使用独立 Topic/Consumer Group；
- 采用至少一次投递，通过确定性 `event_id`、唯一约束和幂等状态实现业务去重；
- 监控入口速率、消费速率、Lag、失败率和最老消息年龄；
- 无法处理的消息进入带错误上下文的 DLQ，并支持按版本回放。

**面试追问**：

- 为什么不承诺 Exactly-once？
- 分区数如何估算，扩分区为什么会影响同一 Key 的顺序？
- 消费者 Rebalance 时如何避免长时间暂停？
- 下游数据库变慢时如何背压、降级和保护系统？

### 25.4 计算与状态管理

**生产需求**：窗口聚合、乱序/迟到、状态恢复、热点机器人和多副本处理。

**演进方案**：

- 按事件时间处理，明确 Watermark 和允许迟到窗口；
- 短窗口状态放流处理引擎或 Redis，最终事件状态持久化；
- 对热点机器人进行二级 Key 或专用分区，但权衡跨分区聚合成本；
- 当 Python Worker 无法满足吞吐时，先批处理与 Profiling，再评估 Flink/Go/Rust；
- Checkpoint 与消息 Offset 协同，恢复后仍由幂等写避免重复结果。

**面试追问**：事件时间和处理时间有什么区别？迟到 10 分钟的日志是否重新打开已关闭 Incident？

### 25.5 存储与数据生命周期

**生产需求**：高吞吐追加写、按时间/设备聚合查询、低成本长期保存和合规删除。

**演进方案**：

- PostgreSQL 继续保存设备、算子、审批、策略等事务元数据；
- ClickHouse 保存可查询的标准日志与事件，按时间和租户设计分区/排序键；
- MinIO/S3 保存原始日志、厂商文档和评测产物；
- 热数据、温数据、冷数据设置不同保留周期和压缩策略；
- 删除租户数据时同时覆盖数据库、对象存储、缓存、索引和备份策略；
- 大查询强制时间范围、分页、并发和资源配额，避免一个租户拖垮集群。

**面试追问**：为什么不把全部数据放 Elasticsearch？ClickHouse 的排序键和 PostgreSQL 索引解决的问题有什么不同？

### 25.6 多租户与安全

**生产需求**：租户隔离、权限、密钥、安全审计和资源配额。

**演进方案**：

- 所有资源以 `tenant_id` 为第一访问边界，Repository 层强制租户条件；
- API Gateway 完成认证、限流和请求大小限制；
- RBAC 区分开发者、审核者、运维和只读角色；
- 设备凭据、云 API Key 使用密钥系统，不进入日志和 LLM 上下文；
- 模型调用前脱敏，模型响应按 Schema 校验并做证据引用检查；
- 审计文档上传、算子审批、发布、回滚、事故修改和数据导出。

**面试追问**：仅在数据库表中增加 `tenant_id` 为什么不等于完成了多租户隔离？

### 25.7 生成算子与沙箱

校招版只解释执行 ParserSpec DSL，不生成任意代码。若生产需求确实需要自定义代码：

- 代码生成后先进行 AST、依赖和敏感 API 检查；
- 构建固定基础镜像，生成 SBOM 并对产物签名；
- 使用非 root、只读文件系统、临时目录、禁网和最小 Linux Capability；
- 限制 CPU、内存、PID、输出大小和执行时间；
- 使用 gVisor/微虚拟机加强隔离，不把普通 Docker 容器描述成绝对安全边界；
- 新版本只允许 Shadow/Canary，失败时停止流量并回滚。

**面试追问**：为什么优先设计 DSL 而不是直接生成 Python？沙箱能减少哪些风险，又不能解决哪些风险？

### 25.8 Agent 可靠性与成本

**生产需求**：模型限流、超时、结构化输出失败、供应商故障、成本失控和不可解释结论。

**演进方案**：

- 模型只分析文档或低频 CandidateEvent，不进入逐条日志路径；
- 每次调用设置 timeout、有限重试、并发上限和 Token 上限；
- Prompt、模型、参数、Schema 和评测结果全部版本化；
- Agent B 只能引用 Evidence Pack 中真实存在的 ID；
- 低置信度进入人工审核，模型不可用时输出规则版降级结果；
- 按租户记录调用量、费用、缓存命中和人工采纳率；
- 使用固定数据集做回归，模型升级不能只凭主观体验发布。

**面试追问**：为什么 RAG 或更大的模型不能自动解决幻觉？如何证明 Agent 相比规则真的带来收益？

### 25.9 高可用、发布与容灾

**生产需求**：单点故障、无损发布、数据恢复和跨地域灾难。

**演进方案**：

- API 与无状态 Worker 多副本部署，状态写入外部系统；
- readiness/liveness、优雅停机、PodDisruptionBudget 和反亲和；
- 数据库主从/托管高可用，消息和对象存储设置副本；
- 算子使用 Shadow → Canary → Active，质量门禁失败自动停止；
- 定义 RPO/RTO，而不是笼统地说“有备份”；
- 定期做恢复演练，确认备份真实可用。

**面试追问**：如果模型供应商故障 2 小时，数据是否丢失、告警如何降级、恢复后是否补算？

### 25.10 可观测性与 SLO

生产环境至少要定义：

- 接入成功率、端到端告警延迟、解析成功率和重复告警率；
- Kafka Lag/最老消息年龄、Worker 错误、数据库写入延迟；
- Agent 结构化输出成功率、Token/费用、证据支持率和人工驳回率；
- 以 `correlation_id` 串联原始日志、标准日志、候选事件、Incident 和通知；
- 为 SLO 设置错误预算，区分页面展示指标和真正触发值班的告警。

**面试追问**：为什么平均延迟不能代替 P95/P99？系统内部 Trace 如何与机器人本身的日志关联？

### 25.11 生产演进优先顺序

如果校招版真的获得真实用户，应按测量结果演进：

1. 先补监控、备份、限流和数据正确性；
2. Queue 出现积压/丢任务风险时引入 Kafka；
3. PostgreSQL 日志表写入或分析查询成为瓶颈时引入 ClickHouse；
4. 文件规模、共享访问和可靠性不足时引入对象存储；
5. Worker 吞吐不足时先批量化/Profiling，再决定扩副本或换语言；
6. 确实允许第三方代码时才建设强沙箱；
7. 只有单机资源和故障域成为问题时才迁移 Kubernetes/高可用集群。

这种“由瓶颈驱动的演进”比在校招项目中提前堆满中间件更可信，也更容易在面试中解释技术取舍。

## 26. 校招版落地验证方案

结论：当前校招实施版可以在普通 CPU 开发机上完成端到端验证。验证目标不是证明系统能够承载生产规模，而是证明核心设计闭环成立、结果可复现、关键取舍有数据支持。

### 26.1 验证环境基线

报告必须记录实际环境，建议基线为：

```text
CPU：4～8 核
内存：16 GB
GPU：无
部署：Docker Compose
应用：FastAPI + Python Worker + LangGraph + PostgreSQL + Streamlit
模型：OpenAI-compatible 云端 API
数据：2 个虚拟厂商 × 3 类硬件 × 5 类故障
```

机器配置不同不影响项目成立，但所有性能数字必须同时附带 CPU、内存、操作系统、Python 版本、数据量和模型名称。

### 26.2 最小验证数据集

准备两类数据：

1. **字段级解析集**：每个厂商/硬件格式至少 100 条人工确认日志，覆盖正常、缺字段、非法值、单位变化和未知错误码；
2. **事故级回放集**：至少 30 个完整事故窗口，覆盖电机堵转、过热、IMU 漂移、冲击、摄像头丢帧和跨部件故障链，同时包含不少于 30 个正常窗口作为负样本。

完整回放集可以通过模拟器扩充到 10 万条日志，但标签必须由确定性场景配置生成，不能让 LLM 自己生成标签再评价自己。

数据集固定随机种子并保存版本号、生成配置和标签文件。训练/调阈值数据与最终测试数据分开，避免在测试集上反复调规则后宣称泛化效果。

### 26.3 核心验证矩阵

| 编号 | 要证明的问题 | 实验方法 | 校招版通过标准 | 输出证据 |
|---|---|---|---|---|
| V1 | ParserSpec 能否正确处理不同厂商格式 | 在字段级测试集上运行两个版本的 ParserSpec | 已审核算子解析成功率 ≥ 99%；关键字段准确率 ≥ 99% | `parser_eval.json`、失败样例列表 |
| V2 | Agent A 是否减少新格式接入工作 | 对 6 份厂商/硬件文档生成 ParserSpec，记录首次结果和人工修订 | 最终 6/6 通过 Schema 与 Golden Test；记录首次通过率、耗时和人工修改字段数，不预设夸张目标 | `agent_a_eval.json`、字段证据和修改 Diff |
| V3 | 单机链路是否稳定可用 | 以 10/50/100 logs/s 各运行 10 分钟，并回放 10 万条日志 | 50 logs/s 下无不可解释丢失；非 LLM 路径 P95 ≤ 2 秒；所有失败进入可查询错误状态 | `pipeline_benchmark.json`、环境信息、队列曲线 |
| V4 | 规则/统计检测是否有效 | 在独立事故测试集上计算事件级 Precision、Recall、F1 | F1 ≥ 0.85；同时展示混淆矩阵和至少一个误报/漏报案例 | `detector_eval.json`、混淆矩阵 |
| V5 | 事件关联能否减少重复告警 | 对跨部件故障分别统计候选事件数和最终 Incident 数 | 每个预置跨部件故障窗口合并为 1 个 Incident；正常窗口不被错误合并 | `correlation_eval.json`、事件时间线 |
| V6 | Agent B 的结论是否可约束 | 对至少 30 个事故 Evidence Pack 运行 Agent B | Schema 最终通过率 100%；引用 ID 有效率 100%；记录根因 Top-1/Top-3，不在测试前写死目标 | `agent_b_eval.json`、错误案例 |
| V7 | 模型故障时系统是否还能工作 | 模拟模型超时、限流和非法 JSON | 日志继续入库；规则版 Incident 仍产生；Agent 任务标记可重试且不伪造成功 | 故障注入日志和状态截图 |
| V8 | 错误 ParserSpec 是否能止损 | 激活一个字段映射错误的测试版本，运行固定回放并切回旧版本 | 回放报告明确显示退化；手动回滚后相同数据恢复到旧版输出 | 新旧 Diff、回滚审计记录 |

这里的通过标准是项目验收线，不是生产 SLA。若实际数据低于目标，应保留结果并解释瓶颈和改进过程，不得删除失败样例或只选择成功运行。

### 26.4 指标定义

为避免面试时数字含义模糊，固定以下口径：

- **解析成功率**：成功生成合法 CanonicalLog 的记录数 / 输入记录数；
- **关键字段准确率**：关键字段值完全正确的字段数 / 关键字段总数；
- **端到端延迟**：日志进入 API 到 CanonicalLog/错误状态写入 PostgreSQL 的时间；
- **事件级 Precision**：正确事故数 / 系统产生的事故总数；
- **事件级 Recall**：正确识别的标注事故数 / 标注事故总数；
- **证据引用有效率**：Agent B 输出中真实存在且属于当前 Evidence Pack 的引用数 / 总引用数；
- **重复事故数**：同一标注故障窗口最终生成的 Incident 数，目标为 1；
- **不可解释丢失**：输入已被 API 接收，但数据库既无成功记录、也无失败记录、任务状态或重试记录。

### 26.5 评测执行方式

所有评测使用命令或脚本一键运行，避免靠页面手点得到不可复现结果：

```text
make eval-parser
make eval-agent-a
make benchmark-pipeline
make eval-detector
make eval-agent-b
make test-failover
make eval-all
```

命令名称是目标接口，实际实现可以使用 Python CLI。每次运行生成带时间、Git Commit、数据集版本、配置、模型和机器信息的 JSON/Markdown 报告。README 只引用报告结果，不手工维护另一套数字。

### 26.6 面试可展示的最小证据包

项目完成后准备以下材料即可证明方案可行：

1. 3 分钟端到端 Demo 视频；
2. 一张校招实施版架构图；
3. `eval-summary.md` 汇总表；
4. ParserSpec 新旧版本 Diff 和一次真实回滚记录；
5. 检测混淆矩阵与一个误报/漏报复盘；
6. Agent B 的正确案例和失败案例各一个；
7. 模型断开后规则链路继续工作的截图或测试日志；
8. 一条命令启动和一条命令运行全部评测。

这些材料比“接入了很多中间件”更能证明工程能力。

### 26.7 面试数据表述模板

只有实际运行后才把 `X` 替换为数字：

> 我实现的是单机校招验证版，不宣称生产规模。在 X 核 CPU、X GB 内存环境中，对 10 万条固定日志完成回放，稳定处理 X logs/s，非 LLM 链路 P95 为 X ms；两家虚拟厂商的已审核 ParserSpec 解析成功率为 X%，预置故障集事件 F1 为 X。Agent B 只接收候选事故证据包，证据引用有效率为 X%；模型不可用时日志入库与规则告警仍能继续。

随后再补充生产演进：

> 当前瓶颈会先出现在进程内队列和 PostgreSQL 日志分析。如果进入真实大规模场景，我会根据 Lag、写入延迟和查询成本，依次评估 Kafka、ClickHouse 和多副本 Worker，而不是在校招版本中提前堆叠这些组件。

### 26.8 不应使用的表述

- “支持百万设备”——没有真实连接、容量计算和压测；
- “生产级高可用”——单机 Compose 不具备高可用；
- “零丢失”——只能说固定测试中无不可解释丢失；
- “准确率 99%”——必须说明数据集、样本数、字段或事件口径；
- “Agent 自动生成并安全执行任意代码”——校招版只解释 ParserSpec DSL；
- “模型解决了根因分析”——应同时展示规则基线、Agent 增益和失败案例。

## 2026-10-12：Python + RAG 渐进重构实施

本轮已完成源码层的异步诊断、原子日志事务、知识审核与索引、设备过滤、引用校验、策略评分、反馈案例、控制台展示、部署与评测入口。保留 Python 与现有规则/统计检测，未新增队列系统、自动设备执行或并发扩容。

确定性窗口关联暂时保留在日志事务中以保持原语义，慢模型与检索移到独立诊断进程；具体调整见 ADR 0004。固定 100,800 条日志的四组质量结果与修改前相同。

验收仍有外部条件：真实 PostgreSQL/vector、真实 Embedding 与模型消融、跨进程恢复/数据库备份演练、公平 HTTP/PostgreSQL 端到端容量报告。当前未部署或迁移旧数据，RAG 默认关闭，不能把源码完成标为全部计划验收完成。

详细执行状态见 `docs/plans/python-rag-refactor-checklist.md`，原始对照见 `evals/reports/python-rag-20261012/comparison.json`。

## 原暂缓功能继续实施

用户确认推进 Agent A 大文档、PDF/OCR、检索增强、队列扩展。实现了有界文档检索及审批血缘、PDF 页码与文件 hash、中文 BM25 + RRF、可选单副本 BGE reranker/HNSW、RabbitMQ + Celery 派发与 PostgreSQL 幂等消费。未新增 Redis 或自动设备执行，未按未经测量的吞吐结论提高并发。

完整范围和验收状态见 `docs/plans/python-rag-extensions-checklist.md`；部署、回退和验证见 `docs/demo/python-rag-extensions.md`。真实 broker/HNSW 与增强模型质量仍需对应运行环境实测。
