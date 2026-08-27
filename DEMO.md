# 演示脚本

这份脚本按“问题 → 图的运行 → 人工边界 → 证据 → 取舍”讲解。数据、身份和工单均为本地合成样本；不要把演示描述为真实生产系统。

## 启动

```powershell
python -m pip install -e ".[test]"
python -m pytest -q
python -m uvicorn firefly_langgraph.api:create_app --factory --port 8001
```

打开 `http://127.0.0.1:8001/`。如果端口被占用，先停止旧的本地预览进程，再启动一个新的预览；不要把演示数据库提交进 Git。

## 讲解顺序

### 1. 先说明为什么有第二个 Agent

说法：

> 流萤的手写有界循环适合线性工具任务；这里的告警处置同时需要设备分析和 SOP 检索，并且正式工单要等待人工、重启后能恢复。所以我没有重写流萤，而是做了一个领域收敛的 LangGraph 对照项目。

指向页面顶部的工作流：`load_context → load_alarm → dispatch_specialists → synthesize → policy_route → human_review → write_work_order → finalize`。

### 2. 创建 Alpha 运维员的高等级告警

1. 身份选择 **Alpha 运维员 · 需要审批**。
2. 选择 `ALM-ALPHA-001 · 主轴轴承高温 · 96.4°C`。
3. 点击“运行告警处置图”。

应看到：

- 设备 specialist 和 SOP specialist 两张摘要卡；
- 合成建议和 SOP 引用；
- 状态为 `awaiting_review`；
- 历史停在 `policy_route · awaiting_review`；
- 人工审批卡出现，而没有任何工单 ID。

说法：

> `Send` 并行派发两个只读 specialist，reducer 汇合结构化结果。高等级 operator 不会直接写工单，父图在 `interrupt()` 暂停。暂停之前没有非幂等写入。

### 3. 审批并观察唯一写入

1. 在人工审批卡点击“批准并创建工单”。
2. 查看完成卡、工作流历史和工单 ID。

应看到：

- `human_review · approved`；
- `write_work_order · completed`；
- `finalize · completed`；
- 一个 `wo-…` 工单 ID。

说法：

> 恢复必须带同一个 `thread_id` 和 CSRF token。写节点只在审批后运行，并用 `sha256(thread_id + action)` 加 SQLite 唯一约束去重；重复 resume 返回同一张工单。

### 4. 点出安全与恢复证据

打开 [EVIDENCE.md](EVIDENCE.md)，展示以下固定验证而不是口头承诺：

- reject 为零副作用；edit 会写入人工修改的草稿；
- 服务重启后可恢复待审 thread；
- 不同 thread 和 workspace 隔离；越权与不存在统一错误；
- 历史与状态 DTO 不含 workspace、actor、幂等键、checkpoint、Prompt 或工具原文。

### 5. 以取舍收尾

> 我不说 LangGraph 在所有场景都更好。流萤的线性、有界循环更低开销、对 RAG 与工具策略更直接；这套图在并行、暂停恢复、状态检查和幂等副作用上更清晰。两个项目一起展示的是架构判断，而不是只会接一个框架。

## 可选分支

- **只读闭环**：切换到 Alpha 观察员并运行同一 Alpha 告警。应直接 `completed`，不出现审批卡或工单。
- **拒绝**：重新以 Alpha 运维员创建运行，点击“拒绝”。应显示“零工单副作用”。
- **编辑**：重新创建运行，点击“编辑后创建”，修改标题和说明后再次点击“提交编辑并创建”。完成卡应显示修改后的标题。
- **隔离**：切换到 Beta 观察员后，页面要求重新创建运行；选择 Beta 告警可完成只读闭环。若强制选择 Alpha 告警，服务端会统一返回 fail-closed 的 404，不泄露其是否存在或属于其他 workspace。

## 演示失败时的边界

- `401 身份无效`：仅使用页面中提供的三个合成身份，不要伪造 workspace。
- `403 CSRF 校验失败`：不要手改 resume 请求；页面会持有当前待审 run 的临时 token。
- `404 告警不存在或无权访问`：这是刻意的 fail-closed 行为，既可能是不存在，也可能是跨 workspace。
- 演示产生的 `.sqlite` 文件是本地临时状态，应由 `.gitignore` 忽略；不要提交或推送。
