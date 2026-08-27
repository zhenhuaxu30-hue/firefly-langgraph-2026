# 架构与边界

## 要解决的问题

收到设备高温告警后，系统需要同时得到设备状态和适用 SOP，再生成处置建议。若要创建正式工单，必须暂停等待人工决定；进程重启后必须能用同一个 `thread_id` 恢复；重复恢复绝不能重复写入。

```mermaid
flowchart LR
    UI[本地中文工作台] --> API[FastAPI · 4 个显式接口]
    API --> ID[合成身份映射\n服务端推导 workspace]
    API --> SVC[FireflyLangGraphService\n同进程 RLock]
    SVC --> G[父 StateGraph + SqliteSaver]
    G --> EQ[equipment_specialist\n只读设备]
    G --> SOP[sop_specialist\n只读 SOP]
    EQ --> R[reducer 汇合]
    SOP --> R
    R --> HITL[interrupt()\n人工审批]
    HITL --> WO[审批后唯一写节点\nSQLite ON CONFLICT]
    G --> DTO[状态 / 历史 allowlist DTO]
    DTO --> UI
```

## 父图

```mermaid
flowchart TD
    S([START]) --> C[load_context]
    C --> A[load_alarm]
    A -->|当前 workspace 内| D[dispatch_specialists]
    A -->|不存在 / 跨 workspace| F[finalize]
    D --> E[equipment_specialist]
    D --> P[sop_specialist]
    E --> Y[synthesize]
    P --> Y
    Y --> R[policy_route]
    R -->|只读或无需审批| F
    R -->|operator + high| H[human_review · interrupt]
    H -->|reject| F
    H -->|approve / edit| W[write_work_order]
    W --> F
    F --> Z([END])
```

`specialist_results` 和 `transitions` 使用 reducer 累加：并行分支的结果不会由最后返回的分支覆盖。两个 specialist 都是 bounded child graph：不能写工单，不能继续委派，不共享长期记忆。

## 暂停、恢复与写入顺序

```text
POST /v1/runs
  └─ 服务端创建 run-<uuid>，父图用同一 thread_id checkpoint
  └─ 高等级 operator 流程停在 interrupt()，公开 DTO 返回待审草稿与 CSRF token

POST /v1/runs/{thread_id}/resume
  └─ 同一 actor + 同一 thread_id + 正确 CSRF token
  └─ Command(resume={approve | reject | edit})
  └─ reject → finalize（零工单）
  └─ approve/edit → write_work_order → finalize
```

`interrupt()` 之前没有非幂等工单写入。`write_work_order` 位于审批之后，使用
`sha256(thread_id + action)` 作为唯一键，SQLite `ON CONFLICT DO NOTHING` 保证重复
resume 返回同一工单，而不是再次插入。

## 数据与权限边界

| 边界 | 做法 | 不做什么 |
| --- | --- | --- |
| 身份与 workspace | `X-User-Id` 映射为服务端 `Actor`，查询层按 workspace 过滤 | 不接受客户端 workspace；不把演示 header 当 OIDC |
| 线程读取 | checkpoint 必须同时匹配创建 actor 与 workspace | 不区分“线程不存在”和“无权”，避免存在性侧信道 |
| 公开输出 | 状态、节点、specialist 摘要、建议、待审草稿、状态转换均逐字段 allowlist | 不导出 actor、workspace、幂等键、checkpoint、Prompt 或工具原文 |
| 审批请求 | CSRF token 持久化在独立表，工作台只在页面内存持有 | 不放到 graph state/history；不写浏览器存储 |
| 并发 | `RLock` 串行化当前服务实例的三条 SQLite 连接 | 不声称多进程、分布式锁或生产吞吐能力 |

## 与流萤手写循环的对照

流萤主项目刻意保留手写、有界 ReAct 循环：它的核心价值是 RAG、Provider 适配、角色策略、工具约束、终态 Trace、成本遥测和后台任务。它的 Trace 是审计记录，不是中途 checkpoint；进程崩溃后不从图中间恢复。

本项目刻意缩小领域，只证明 LangGraph 值得出现的触发条件：`Send` 并行、状态 reducer、`interrupt()`、同一 `thread_id` 恢复及幂等副作用。它不替代流萤的企业知识库或部署工程。

## 当前限制

- 数据、身份和告警均为本地合成样本。
- 没有 Live provider、自由 LLM supervisor、OIDC/SSO、真实工单系统或外部写入。
- `SqliteSaver` 适合本地演示；多进程服务应重新设计数据库连接、锁、迁移与恢复策略。
- history 是用于解释的 allowlist 状态转换，不是完整可回放的内部 trace。
