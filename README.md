# 流萤 LangGraph

流萤 LangGraph 是流萤 Agent 的独立对照项目。它用一个合成制造业告警处置工作流，集中展示**并行编排、暂停审批与跨重启恢复**三类能力，并说明何时值得从有界线性循环升级到图运行时。

项目可完全离线运行，不需要模型 API Key；测试与演示均使用固定的合成制造数据。

## 从这里开始

1. [架构与边界](ARCHITECTURE.md)：图、状态、持久化与安全边界。
2. [演示脚本](DEMO.md)：按一次完整闭环讲清它解决什么问题。
3. [验收证据](EVIDENCE.md)：十个固定场景与测试的逐项对应。

## 选择 LangGraph 的理由

流萤 Agent 保留手写、有界的线性 ReAct 循环，以直接展示模型调用、工具契约、RAG、权限与审批边界。这里的告警处置需要并行 specialist、稳定 `thread_id`、暂停后恢复和明确状态机，因此采用裸 `StateGraph`；两个项目以不同编排方式形成对照。

| 问题 | 流萤 Agent：手写循环更合适 | 流萤 LangGraph：图编排更合适 |
| --- | --- | --- |
| 主任务形态 | 单进程、有界工具轮次的线性 Agent 回合 | 设备分析与 SOP 检索并行，随后有条件暂停/恢复 |
| 状态 | 短期会话 + 终态脱敏 Trace | `SqliteSaver` 按稳定 `thread_id` 保存父图 checkpoint |
| 人工审批 | 自定义策略与 CSRF API；模型不能批准 | `interrupt()` 暂停，`Command(resume=...)` 用同一 thread 恢复 |
| 适用取舍 | 少一层框架，循环、工具、权限边界更容易逐层讲解 | 显式节点、并行 fan-out、历史和恢复的语义更清晰 |
| 职责边界 | 负责 RAG、Provider、异步任务与企业工具链 | 负责并行编排、HITL 暂停恢复与 checkpoint 语义 |

选择原则：**线性、有界任务优先保留简单循环；出现并行、恢复、HITL 状态机时，再引入图运行时。**

## 核心能力

- `StateGraph` 的显式节点、条件边与终态；
- `Send` 将设备和 SOP 两个 bounded、只读 child `StateGraph` 并行派发；
- reducer 汇合并行结果，避免最后一个结果覆盖前一个；
- `SqliteSaver` 与稳定 `thread_id` 保存父图 checkpoint；child graph 显式关闭 checkpoint；
- 服务端推导 workspace，并在仓库查询层过滤 workspace；跨 workspace 告警 fail-closed；
- checkpoint 读取绑定创建它的 actor；不存在与越权使用同一错误，避免线程存在性侧信道。

当前实现分三批推进：

```text
load_context → load_alarm → dispatch_specialists
             → equipment_specialist child graph + sop_specialist child graph
             → synthesize → policy_route
             → human_review (interrupt)
             → write_work_order → finalize
```

工作流包含本地合成数据上的工单副作用闭环：operator 的高等级告警会先停在
`interrupt()`；`approve | reject | edit` 使用同一 `thread_id` 恢复。唯一写节点位于
审批之后，使用 `sha256(thread_id + action)` 和 SQLite `ON CONFLICT` 去重。

图外提供最小 FastAPI 表面：服务端生成不可预测的 `thread_id`；`X-User-Id`
映射固定的合成身份；待审批状态会签发持久 CSRF token，`resume` 必须通过
`X-CSRF-Token` 回传。公开 DTO 只 allowlist 状态、摘要、审批草稿和节点/状态转换，绝不
直接返回 checkpoint、actor/workspace、幂等键、Prompt 或工具原文。服务壳以进程内 `RLock`
串行化同一 SQLite 实例的请求；多进程数据库协调作为独立部署能力记录在架构文档中。

完整的组件图和状态边界见 [ARCHITECTURE.md](ARCHITECTURE.md)。

## 本地运行

```powershell
python -m pip install -e ".[test]"
python -m pytest -q
python -m uvicorn firefly_langgraph.api:create_app --factory --port 8001
```

启动后访问 `http://127.0.0.1:8001/` 可使用本地中文工作台；`/docs` 保留为 API
合同页。工作台只使用下方四个接口，`X-User-Id` 仍是合成演示身份。待审批的 CSRF
token 仅保存在当前页面内存，不写入浏览器存储。

演示时按 [DEMO.md](DEMO.md) 依次展示“创建 → 并行汇合 → 审批暂停 → 单次写入 → 脱敏历史”。

## HTTP 接口（合成离线演示）

所有接口都要求 `X-User-Id`。服务端从此演示身份推导 workspace，不接受客户端 workspace。

| 接口 | 用途 | 安全边界 |
| --- | --- | --- |
| `POST /v1/runs` | 以 `{"alarm_id":"..."}` 新建运行 | 服务端生成 thread；跨 workspace 统一 404 |
| `GET /v1/runs/{thread_id}` | 查看脱敏状态、specialist 摘要与待审批信息 | actor 绑定；越权与不存在均为 404 |
| `POST /v1/runs/{thread_id}/resume` | `approve / reject / edit` 恢复 | 必须同一 actor、同一 thread 和 `X-CSRF-Token` |
| `GET /v1/runs/{thread_id}/history` | 查看 allowlisted 节点与状态转换 | 不返回 Prompt、Key、checkpoint 或工具原文 |

## 验收证据与运行范围

当前离线回归共 **19 项**；十项核心场景、关联测试和复现命令见 [EVIDENCE.md](EVIDENCE.md)。

- 父图 checkpoint 是本地 `SqliteSaver`；child specialist 显式 `checkpointer=False`，不保留长期记忆、不可继续委派、不可写。
- `X-User-Id` 映射合成身份；运行过程不读取真实用户数据、密钥或外部模型。
- `RLock` 串行化同一进程中的 SQLite 连接；当前复现范围为本地单进程服务。
- 公共 DTO 和 history 使用字段允许清单，checkpoint 原文不进入 API 响应。
