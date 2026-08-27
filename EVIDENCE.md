# 验收证据

> 范围：本地、确定性、合成制造业数据的 LangGraph 作品集原型。本文不把通过的离线测试表述为真实用户效果、生产可靠性或多进程性能数据。

## 可复现命令

```powershell
python -m pip install -e ".[test]"
python -m compileall -q src
node --check src\firefly_langgraph\web\app.js
python -m pytest -q
python -m uvicorn firefly_langgraph.api:create_app --factory --port 8001
```

浏览器工作台位于 `http://127.0.0.1:8001/`；API 合同位于 `/docs`。测试不会调用 Live 模型、外部工单系统或真实用户数据。

## 固定十项场景

| # | 场景与应有结果 | 代码 / 回归证据 |
| --- | --- | --- |
| 1 | Alpha 观察员处理本 workspace 告警直接完成，不申请审批、不写工单。 | `test_readonly_graph.py::test_readonly_alarm_completes_without_approval_or_mutation` |
| 2 | 设备与 SOP specialist 都执行；结果由 reducer 汇合。 | `test_readonly_graph.py::test_parallel_specialists_are_reduced_into_one_recommendation`、`test_specialist_subgraphs_expose_only_their_bounded_read_contract` |
| 3 | Alpha 运维员高等级告警先停在 `interrupt()`；写入前工单数为 0。 | `test_human_review.py::test_work_order_path_interrupts_before_any_write` |
| 4 | approve 只创建一张工单；重复 resume 返回同一工单。 | `test_human_review.py::test_approve_creates_one_work_order_and_duplicate_resume_reuses_it`、`test_api.py::test_pending_review_requires_csrf_and_duplicate_api_resume_returns_same_order` |
| 5 | reject 直接结束，零工单副作用。 | `test_human_review.py::test_reject_has_zero_work_order_side_effects` |
| 6 | edit 以人工修改后的标题和说明创建工单。 | `test_human_review.py::test_edit_writes_the_human_modified_work_order`、`test_api.py::test_edit_resume_and_cross_workspace_alarm_are_fail_closed` |
| 7 | 等待审批时关闭并重建服务，同一 thread 仍可恢复且只写一次。 | `test_human_review.py::test_pending_review_survives_restart_and_resumes_once`、`test_api.py::test_pending_api_resume_and_csrf_token_survive_app_restart` |
| 8 | 同一 actor 重复 resume 不产生重复副作用。 | `test_human_review.py::test_approve_creates_one_work_order_and_duplicate_resume_reuses_it` |
| 9 | 不同 thread 的 checkpoint 隔离；越权与不存在使用同一拒绝语义。 | `test_readonly_graph.py::test_thread_checkpoints_are_isolated_and_survive_service_restart`、`test_checkpoint_read_hides_thread_existence_and_foreign_workspace_state` |
| 10 | 跨 workspace 告警 fail-closed，父图不持有外部告警，也不启动 specialist。 | `test_readonly_graph.py::test_cross_workspace_alarm_fails_closed_before_specialists`、`test_api.py::test_edit_resume_and_cross_workspace_alarm_are_fail_closed` |

## API 与界面补充证据

| 边界 | 证据 |
| --- | --- |
| 四个公开接口与 allowlist DTO/history | `test_api.py::test_run_state_and_history_are_actor_scoped_and_allowlisted` |
| CSRF 保护 | `test_api.py::test_pending_review_requires_csrf_and_duplicate_api_resume_returns_same_order` |
| 未知身份、非法 edit 被拒绝 | `test_api.py::test_unknown_actor_and_invalid_edit_are_rejected` |
| 本地工作台和静态资产可访问；前端采用 `textContent` | `test_api.py::test_local_workbench_and_static_assets_are_served` |
| 当前服务内 SQLite 并发访问被串行化 | `test_readonly_graph.py::test_service_serializes_concurrent_sqlite_access` |

## 已执行的本地证据

| 检查 | 结果 |
| --- | --- |
| Python 3.10 实际解析 `api.py` | 官方 `python:3.10-slim` 只读容器通过 |
| 第三批 clean editable install | `pip install -e ".[test]"`、`httpx2` TestClient import、`pip check` 与 **18 passed** 通过 |
| 当前源码完整离线回归（含工作台回归） | 正常 Windows 临时目录 **19 passed in 4.60s** |
| 最终 clean editable install（含工作台回归） | 新虚拟环境 `pip install -e ".[test]"`、`pip check` 与 **19 passed in 3.66s** 通过 |
| 语法 | `python -m compileall -q src` 与 `node --check .../app.js` 通过 |
| 浏览器闭环 | Alpha 运维员：创建 → `awaiting_review` → approve → `wo-1` → allowlisted history；控制台 error 为 0 |

## 公开与安全检查清单

- [x] 无 `.env`、真实 Key、真实用户或真实告警数据。
- [x] SQLite 演示状态受 `.gitignore` 保护。
- [x] 公共 DTO/history 不输出 actor、workspace、幂等键、内部 checkpoint、Prompt 或工具原文。
- [x] 工作台内 CSRF token 仅留在当前页面内存，不写浏览器存储。
- [x] `X-User-Id` 明确标为合成身份，不作为 OIDC/SSO 宣称。
- [ ] 当前仓库仍未形成提交或 clean checkout；这需要学生单独授权后再执行。
- [ ] 未推送远程，未运行 GitHub Actions；远程发布不构成本地作品集验收门。

## 不能从这些证据推出什么

- 不能推出真实设备、真实用户、真实企业 SOP 或客户落地效果。
- 不能推出生产认证、真实 OIDC、跨进程并发、数据库迁移、监控告警或线上 SLO。
- 不能推出 LangGraph 比手写循环更快或在所有任务中更好。
- 不能推出 child specialist 具有长期记忆、自由委派或写入权限；它们被刻意限制为只读子图。
