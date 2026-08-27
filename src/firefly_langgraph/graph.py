"""第一批父图：可持久的只读并行告警分析。

图只承载确定性编排；specialist 是受限读取函数，不是自由决策的 LLM
supervisor。所有 state 都是 JSON 友好的字典或标量，便于 SqliteSaver 持久化。
"""

from __future__ import annotations

import operator
import sqlite3
import threading
from pathlib import Path
from typing import Annotated, Any, Literal, TypedDict

from langgraph.checkpoint.sqlite import SqliteSaver
from langgraph.graph import END, START, StateGraph
from langgraph.types import Command, Send, interrupt

from .repository import (
    CrossWorkspaceAlarmDenied,
    SqliteCsrfTokenStore,
    SqliteWorkOrderStore,
    SyntheticEnterpriseRepository,
)


class WorkflowState(TypedDict, total=False):
    """父图唯一的共享状态；并发列表必须使用 reducer。"""

    actor_id: str
    actor_role: str
    workspace_id: str
    thread_id: str
    alarm_id: str
    alarm: dict[str, Any]
    specialist_results: Annotated[list[dict[str, Any]], operator.add]
    transitions: Annotated[list[dict[str, str]], operator.add]
    recommendation: dict[str, Any]
    review_request: dict[str, Any]
    review_decision: str
    work_order_draft: dict[str, Any]
    work_order: dict[str, Any]
    status: str
    error_code: str
    current_node: str
    history: Annotated[list[str], operator.add]


class ThreadConflict(ValueError):
    """同一个 thread_id 被不同 actor 或告警复用时拒绝，防止状态混线。"""


class ThreadAccessDenied(ValueError):
    """线程不存在或当前 actor 无权访问；信息保持一致以避免存在性侧信道。"""


class EquipmentSpecialistState(TypedDict):
    """设备子图的最小输入/输出契约；没有父图的完整状态或写端口。"""

    workspace_id: str
    alarm: dict[str, Any]
    specialist_results: list[dict[str, Any]]
    history: list[str]


class SopSpecialistState(TypedDict):
    """SOP 子图的最小输入/输出契约；没有父图的完整状态或写端口。"""

    workspace_id: str
    alarm: dict[str, Any]
    specialist_results: list[dict[str, Any]]
    history: list[str]


class SpecialistOutput(TypedDict):
    """子图唯一允许回写父图的结构化结果。"""

    specialist_results: list[dict[str, Any]]
    history: list[str]


def _build_equipment_specialist_graph(repository: SyntheticEnterpriseRepository):
    """受限设备子图：仅读取设备状态，不持久化、不委派、不可写。"""

    def analyze_equipment(state: EquipmentSpecialistState) -> dict[str, Any]:
        alarm = state["alarm"]
        equipment = repository.equipment(state["workspace_id"], alarm["equipment_id"])
        return {
            "specialist_results": [
                {
                    "specialist": "equipment_specialist",
                    "equipment_id": alarm["equipment_id"],
                    "equipment_status": equipment["status"] if equipment else "unknown",
                    "finding": f"{alarm['severity']} 温度告警：{alarm['temperature_c']}°C",
                }
            ],
            "history": ["equipment_specialist"],
        }

    builder = StateGraph(EquipmentSpecialistState, output_schema=SpecialistOutput)
    builder.add_node("analyze_equipment", analyze_equipment)
    builder.add_edge(START, "analyze_equipment")
    builder.add_edge("analyze_equipment", END)
    return builder.compile(checkpointer=False)


def _build_sop_specialist_graph(repository: SyntheticEnterpriseRepository):
    """受限 SOP 子图：仅检索当前 workspace 的 SOP，不持久化、不委派、不可写。"""

    def retrieve_sops(state: SopSpecialistState) -> dict[str, Any]:
        sops = repository.search_sops(state["workspace_id"], state["alarm"]["message"])
        return {
            "specialist_results": [
                {
                    "specialist": "sop_specialist",
                    "citations": [sop["sop_id"] for sop in sops],
                    "guidance": [sop["guidance"] for sop in sops],
                }
            ],
            "history": ["sop_specialist"],
        }

    builder = StateGraph(SopSpecialistState, output_schema=SpecialistOutput)
    builder.add_node("retrieve_sops", retrieve_sops)
    builder.add_edge(START, "retrieve_sops")
    builder.add_edge("retrieve_sops", END)
    return builder.compile(checkpointer=False)


def _build_graph(
    repository: SyntheticEnterpriseRepository,
    checkpointer: SqliteSaver,
    work_orders: SqliteWorkOrderStore,
):
    def transition(node: str, status: str) -> dict[str, list[dict[str, str]]]:
        return {"transitions": [{"node": node, "status": status}]}

    def load_context(state: WorkflowState) -> dict[str, Any]:
        actor = repository.actor(state["actor_id"])
        return {
            "actor_role": actor.role,
            "workspace_id": actor.workspace_id,
            "status": "running",
            "current_node": "load_context",
            "history": ["load_context"],
            **transition("load_context", "running"),
        }

    def load_alarm(state: WorkflowState) -> dict[str, Any]:
        try:
            alarm = repository.alarm_for_workspace(
                state["workspace_id"], state["alarm_id"]
            )
        except CrossWorkspaceAlarmDenied:
            return {
                "status": "denied",
                "error_code": "CROSS_WORKSPACE_DENIED",
                "current_node": "load_alarm",
                "history": ["load_alarm"],
                **transition("load_alarm", "denied"),
            }
        if alarm is None:
            return {
                "status": "not_found",
                "error_code": "ALARM_NOT_FOUND",
                "current_node": "load_alarm",
                "history": ["load_alarm"],
                **transition("load_alarm", "not_found"),
            }
        return {
            "alarm": alarm,
            "status": "ready",
            "current_node": "load_alarm",
            "history": ["load_alarm"],
            **transition("load_alarm", "ready"),
        }

    def route_after_alarm(state: WorkflowState) -> Literal["dispatch_specialists", "finalize"]:
        return "dispatch_specialists" if state["status"] == "ready" else "finalize"

    def dispatch_specialists(state: WorkflowState) -> dict[str, Any]:
        return {
            "current_node": "dispatch_specialists",
            "history": ["dispatch_specialists"],
            **transition("dispatch_specialists", state["status"]),
        }

    def fan_out(state: WorkflowState) -> list[Send]:
        specialist_input = {
            "workspace_id": state["workspace_id"],
            "alarm": state["alarm"],
        }
        return [
            Send("equipment_specialist", specialist_input),
            Send("sop_specialist", specialist_input),
        ]

    def synthesize(state: WorkflowState) -> dict[str, Any]:
        results = sorted(state["specialist_results"], key=lambda result: result["specialist"])
        equipment = next(result for result in results if result["specialist"] == "equipment_specialist")
        sop = next(result for result in results if result["specialist"] == "sop_specialist")
        return {
            "recommendation": {
                "action": "inspect_and_remeasure",
                "reason": equipment["finding"],
                "citations": sop["citations"],
                "guidance": sop["guidance"],
            },
            "current_node": "synthesize",
            "history": ["synthesize"],
            **transition("synthesize", state["status"]),
        }

    def policy_route(state: WorkflowState) -> dict[str, Any]:
        """高等级告警只允许 operator 提交人工审批；此节点没有副作用。"""
        needs_review = (
            state["actor_role"] == "operator" and state["alarm"]["severity"] == "high"
        )
        if not needs_review:
            return {
                "status": "ready",
                "current_node": "policy_route",
                "history": ["policy_route"],
                **transition("policy_route", "ready"),
            }
        draft = {
            "alarm_id": state["alarm_id"],
            "title": f"{state['alarm']['equipment_id']} 告警处置工单",
            "instructions": state["recommendation"]["guidance"][0],
        }
        return {
            "status": "awaiting_review",
            "review_request": {
                "action": "create_work_order",
                "draft": draft,
                "allowed_decisions": ["approve", "reject", "edit"],
            },
            "work_order_draft": draft,
            "current_node": "policy_route",
            "history": ["policy_route"],
            **transition("policy_route", "awaiting_review"),
        }

    def route_after_policy(state: WorkflowState) -> Literal["human_review", "finalize"]:
        return "human_review" if state["status"] == "awaiting_review" else "finalize"

    def human_review(state: WorkflowState) -> dict[str, Any]:
        """暂停等待正式决策；interrupt 前绝不执行非幂等写入。"""
        response = interrupt(state["review_request"])
        if not isinstance(response, dict):
            raise ValueError("审批决定必须是对象")
        decision = response.get("decision")
        if decision not in {"approve", "reject", "edit"}:
            raise ValueError("审批决定必须是 approve、reject 或 edit")
        draft = state["work_order_draft"]
        if decision == "edit":
            edited = response.get("work_order")
            if not isinstance(edited, dict):
                raise ValueError("edit 必须携带 work_order")
            title = edited.get("title")
            instructions = edited.get("instructions")
            if not isinstance(title, str) or not title.strip():
                raise ValueError("edit.work_order.title 不能为空")
            if not isinstance(instructions, str) or not instructions.strip():
                raise ValueError("edit.work_order.instructions 不能为空")
            draft = {**draft, "title": title.strip(), "instructions": instructions.strip()}
        return {
            "review_decision": decision,
            "work_order_draft": draft,
            "status": "rejected" if decision == "reject" else "approved",
            "current_node": "human_review",
            "history": ["human_review"],
            **transition("human_review", "rejected" if decision == "reject" else "approved"),
        }

    def route_after_review(
        state: WorkflowState,
    ) -> Literal["write_work_order", "finalize"]:
        return "finalize" if state["review_decision"] == "reject" else "write_work_order"

    def write_work_order(state: WorkflowState) -> dict[str, Any]:
        """唯一的写节点，位于 interrupt 之后且以幂等键去重。"""
        work_order = work_orders.create_once(
            workspace_id=state["workspace_id"],
            thread_id=state["thread_id"],
            action="create_work_order",
            created_by=state["actor_id"],
            draft=state["work_order_draft"],
        )
        return {
            "work_order": work_order,
            "status": "completed",
            "current_node": "write_work_order",
            "history": ["write_work_order"],
            **transition("write_work_order", "completed"),
        }

    def finalize(state: WorkflowState) -> dict[str, Any]:
        status = "completed" if state.get("status") == "ready" else state["status"]
        return {
            "status": status,
            "current_node": "finalize",
            "history": ["finalize"],
            **transition("finalize", status),
        }

    builder = StateGraph(WorkflowState)
    equipment_specialist = _build_equipment_specialist_graph(repository)
    sop_specialist = _build_sop_specialist_graph(repository)
    builder.add_node("load_context", load_context)
    builder.add_node("load_alarm", load_alarm)
    builder.add_node("dispatch_specialists", dispatch_specialists)
    builder.add_node("equipment_specialist", equipment_specialist)
    builder.add_node("sop_specialist", sop_specialist)
    builder.add_node("synthesize", synthesize)
    builder.add_node("policy_route", policy_route)
    builder.add_node("human_review", human_review)
    builder.add_node("write_work_order", write_work_order)
    builder.add_node("finalize", finalize)
    builder.add_edge(START, "load_context")
    builder.add_edge("load_context", "load_alarm")
    builder.add_conditional_edges("load_alarm", route_after_alarm)
    builder.add_conditional_edges("dispatch_specialists", fan_out)
    builder.add_edge("equipment_specialist", "synthesize")
    builder.add_edge("sop_specialist", "synthesize")
    builder.add_edge("synthesize", "policy_route")
    builder.add_conditional_edges("policy_route", route_after_policy)
    builder.add_conditional_edges("human_review", route_after_review)
    builder.add_edge("write_work_order", "finalize")
    builder.add_edge("finalize", END)
    return builder.compile(checkpointer=checkpointer)


class FireflyLangGraphService:
    """父图的进程内服务壳；SQLite 只保存 graph checkpoint。"""

    def __init__(
        self,
        repository: SyntheticEnterpriseRepository,
        checkpoint_path: str | Path,
    ) -> None:
        self.repository = repository
        self._lock = threading.RLock()
        self._connection = sqlite3.connect(str(checkpoint_path), check_same_thread=False)
        self._work_order_connection = sqlite3.connect(
            str(checkpoint_path), check_same_thread=False
        )
        self._csrf_connection = sqlite3.connect(str(checkpoint_path), check_same_thread=False)
        self._checkpointer = SqliteSaver(self._connection)
        self._work_orders = SqliteWorkOrderStore(self._work_order_connection)
        self._csrf_tokens = SqliteCsrfTokenStore(self._csrf_connection)
        self._graph = _build_graph(repository, self._checkpointer, self._work_orders)

    def close(self) -> None:
        with self._lock:
            self._connection.close()
            self._work_order_connection.close()
            self._csrf_connection.close()

    def run(self, *, actor_id: str, alarm_id: str, thread_id: str) -> dict[str, Any]:
        """运行或安全重取一个只读线程的最终 checkpoint。"""
        with self._lock:
            if not thread_id.strip():
                raise ValueError("thread_id 不能为空")
            actor = self.repository.actor(actor_id)  # 不接受 workspace 输入。
            config = {"configurable": {"thread_id": thread_id}}
            existing = dict(self._graph.get_state(config).values)
            if existing:
                if (
                    existing.get("actor_id") != actor_id
                    or existing.get("workspace_id") != actor.workspace_id
                ):
                    raise ThreadAccessDenied("线程不存在或无权访问")
                if existing.get("alarm_id") != alarm_id:
                    raise ThreadConflict("thread_id 已绑定到其他 actor 或告警，拒绝复用。")
                return existing
            return dict(
                self._graph.invoke(
                    {
                        "actor_id": actor_id,
                        "alarm_id": alarm_id,
                        "thread_id": thread_id,
                        "specialist_results": [],
                        "transitions": [],
                        "history": [],
                    },
                    config,
                )
            )

    def resume(
        self, *, actor_id: str, thread_id: str, decision: dict[str, Any]
    ) -> dict[str, Any]:
        """仅由原 actor 使用同一 thread_id 恢复待审线程。"""
        with self._lock:
            state = self.state_for(actor_id=actor_id, thread_id=thread_id)
            if state["status"] in {"completed", "rejected"}:
                return state
            if state["status"] != "awaiting_review":
                raise ValueError("线程当前不等待人工审批")
            config = {"configurable": {"thread_id": thread_id}}
            return dict(self._graph.invoke(Command(resume=decision), config))

    def work_order_count_for(self, *, actor_id: str) -> int:
        """测试与后续受限读取接口使用；workspace 始终由 actor 推导。"""
        with self._lock:
            actor = self.repository.actor(actor_id)
            return self._work_orders.count_for_workspace(actor.workspace_id)

    def state_for(self, *, actor_id: str, thread_id: str) -> dict[str, Any]:
        """只向创建该线程的 actor 返回 checkpoint；不存在与越权使用同一错误。"""
        with self._lock:
            if not thread_id.strip():
                raise ValueError("thread_id 不能为空")
            actor = self.repository.actor(actor_id)
            config = {"configurable": {"thread_id": thread_id}}
            state = dict(self._graph.get_state(config).values)
            if (
                not state
                or state.get("actor_id") != actor_id
                or state.get("workspace_id") != actor.workspace_id
            ):
                raise ThreadAccessDenied("线程不存在或无权访问")
            return state

    def csrf_token_for(self, *, actor_id: str, thread_id: str) -> str:
        """只为该 actor 的待审线程签发或重取 token。"""
        with self._lock:
            state = self.state_for(actor_id=actor_id, thread_id=thread_id)
            if state["status"] != "awaiting_review":
                raise ValueError("线程当前不等待人工审批")
            return self._csrf_tokens.issue_once(thread_id=thread_id, actor_id=actor_id)

    def csrf_matches(self, *, actor_id: str, thread_id: str, token: str | None) -> bool:
        with self._lock:
            self.state_for(actor_id=actor_id, thread_id=thread_id)
            return self._csrf_tokens.matches(
                thread_id=thread_id, actor_id=actor_id, token=token
            )

    def history_for(self, *, actor_id: str, thread_id: str) -> list[dict[str, str]]:
        """仅输出 allowlisted 节点和状态转换，不返回原始 checkpoint。"""
        with self._lock:
            state = self.state_for(actor_id=actor_id, thread_id=thread_id)
            statuses = {
                item["node"]: item["status"] for item in state.get("transitions", [])
            }
            return [
                {"node": node, "status": statuses.get(node, "running")}
                for node in state.get("history", [])
            ]
