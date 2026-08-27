"""第三批的最小 HTTP 表面：认证头、CSRF、DTO 脱敏与 history。"""

from __future__ import annotations

from contextlib import asynccontextmanager
from pathlib import Path
from typing import Annotated, Any, Literal
from uuid import uuid4

from fastapi import Depends, FastAPI, Header, HTTPException, Request, status
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from .graph import FireflyLangGraphService, ThreadAccessDenied, ThreadConflict
from .repository import SyntheticEnterpriseRepository, UnknownActorError


class CreateRunRequest(BaseModel):
    alarm_id: str = Field(min_length=1, max_length=128)


class WorkOrderEdit(BaseModel):
    title: str = Field(min_length=1, max_length=200)
    instructions: str = Field(min_length=1, max_length=2_000)


class ResumeRunRequest(BaseModel):
    decision: Literal["approve", "reject", "edit"]
    work_order: WorkOrderEdit | None = None


def _actor_from_header(
    x_user_id: Annotated[str | None, Header()] = None,
) -> str:
    if not x_user_id or not x_user_id.strip():
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="身份无效")
    return x_user_id.strip()


def _service(request: Request) -> FireflyLangGraphService:
    return request.app.state.service


def _specialist_summaries(state: dict[str, Any]) -> list[dict[str, str]]:
    summaries: list[dict[str, str]] = []
    for item in sorted(state.get("specialist_results", []), key=lambda value: value["specialist"]):
        if item["specialist"] == "equipment_specialist":
            summaries.append({"specialist": item["specialist"], "summary": item["finding"]})
        elif item["specialist"] == "sop_specialist":
            summaries.append(
                {
                    "specialist": item["specialist"],
                    "summary": f"{len(item['citations'])} 条 SOP 引用",
                }
            )
    return summaries


def _run_response(
    state: dict[str, Any], *, csrf_token: str | None = None
) -> dict[str, Any]:
    """公开 DTO 是显式 allowlist，绝不直接序列化 LangGraph checkpoint。"""
    recommendation = state.get("recommendation")
    response: dict[str, Any] = {
        "thread_id": state["thread_id"],
        "status": state["status"],
        "current_node": state["current_node"],
        "next_action": "resume" if state["status"] == "awaiting_review" else None,
        "specialists": _specialist_summaries(state),
    }
    if recommendation:
        response["recommendation"] = {
            "action": recommendation["action"],
            "reason": recommendation["reason"],
            "citations": recommendation["citations"],
        }
    if state["status"] == "awaiting_review":
        review = state["review_request"]
        response["pending_review"] = {
            "action": review["action"],
            "draft": review["draft"],
            "allowed_decisions": review["allowed_decisions"],
        }
        response["csrf_token"] = csrf_token
    if "work_order" in state:
        work_order = state["work_order"]
        response["work_order"] = {
            "work_order_id": work_order["work_order_id"],
            "action": work_order["action"],
            "draft": work_order["draft"],
        }
    return response


def create_app(*, checkpoint_path: str | Path = "firefly-langgraph.sqlite") -> FastAPI:
    """创建本地演示 API；使用 lifespan 管理唯一的 SQLite 服务实例。"""

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        service = FireflyLangGraphService(
            SyntheticEnterpriseRepository(), checkpoint_path=checkpoint_path
        )
        app.state.service = service
        try:
            yield
        finally:
            service.close()

    app = FastAPI(title="流萤 LangGraph", version="0.1.0", lifespan=lifespan)
    web_dir = Path(__file__).parent / "web"
    app.mount("/web", StaticFiles(directory=web_dir), name="web")

    @app.get("/", include_in_schema=False)
    def workbench() -> FileResponse:
        """本地演示工作台；所有业务动作仍经由下方显式 API 合同。"""
        return FileResponse(web_dir / "index.html")

    @app.exception_handler(UnknownActorError)
    async def unknown_actor_handler(_: Request, __: UnknownActorError):
        return _error_response(status.HTTP_401_UNAUTHORIZED, "身份无效")

    @app.exception_handler(ThreadAccessDenied)
    async def thread_denied_handler(_: Request, __: ThreadAccessDenied):
        return _error_response(status.HTTP_404_NOT_FOUND, "运行不存在或无权访问")

    @app.exception_handler(ThreadConflict)
    async def thread_conflict_handler(_: Request, __: ThreadConflict):
        return _error_response(status.HTTP_409_CONFLICT, "运行线程冲突")

    @app.exception_handler(ValueError)
    async def validation_handler(_: Request, __: ValueError):
        return _error_response(status.HTTP_422_UNPROCESSABLE_ENTITY, "请求无效")

    @app.post("/v1/runs", status_code=status.HTTP_201_CREATED)
    def create_run(
        body: CreateRunRequest,
        actor_id: Annotated[str, Depends(_actor_from_header)],
        service: Annotated[FireflyLangGraphService, Depends(_service)],
    ) -> dict[str, Any]:
        state = service.run(
            actor_id=actor_id,
            alarm_id=body.alarm_id,
            thread_id=f"run-{uuid4().hex}",
        )
        if state["status"] in {"denied", "not_found"}:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="告警不存在或无权访问")
        token = (
            service.csrf_token_for(actor_id=actor_id, thread_id=state["thread_id"])
            if state["status"] == "awaiting_review"
            else None
        )
        return _run_response(state, csrf_token=token)

    @app.get("/v1/runs/{thread_id}")
    def get_run(
        thread_id: str,
        actor_id: Annotated[str, Depends(_actor_from_header)],
        service: Annotated[FireflyLangGraphService, Depends(_service)],
    ) -> dict[str, Any]:
        state = service.state_for(actor_id=actor_id, thread_id=thread_id)
        token = (
            service.csrf_token_for(actor_id=actor_id, thread_id=thread_id)
            if state["status"] == "awaiting_review"
            else None
        )
        return _run_response(state, csrf_token=token)

    @app.post("/v1/runs/{thread_id}/resume")
    def resume_run(
        thread_id: str,
        body: ResumeRunRequest,
        actor_id: Annotated[str, Depends(_actor_from_header)],
        service: Annotated[FireflyLangGraphService, Depends(_service)],
        x_csrf_token: Annotated[str | None, Header(alias="X-CSRF-Token")] = None,
    ) -> dict[str, Any]:
        if not service.csrf_matches(actor_id=actor_id, thread_id=thread_id, token=x_csrf_token):
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="CSRF 校验失败")
        state = service.resume(
            actor_id=actor_id,
            thread_id=thread_id,
            decision=body.model_dump(exclude_none=True),
        )
        return _run_response(state)

    @app.get("/v1/runs/{thread_id}/history")
    def get_history(
        thread_id: str,
        actor_id: Annotated[str, Depends(_actor_from_header)],
        service: Annotated[FireflyLangGraphService, Depends(_service)],
    ) -> dict[str, Any]:
        return {
            "thread_id": thread_id,
            "transitions": service.history_for(actor_id=actor_id, thread_id=thread_id),
        }

    return app


def _error_response(status_code: int, detail: str):
    return JSONResponse(status_code=status_code, content={"detail": detail})
