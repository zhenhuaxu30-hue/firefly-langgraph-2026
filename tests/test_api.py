from __future__ import annotations

from fastapi.testclient import TestClient
import pytest

from firefly_langgraph.api import create_app


@pytest.fixture
def client(tmp_path):
    app = create_app(checkpoint_path=tmp_path / "checkpoints.sqlite")
    with TestClient(app) as test_client:
        yield test_client


def _headers(actor_id: str) -> dict[str, str]:
    return {"X-User-Id": actor_id}


def test_run_state_and_history_are_actor_scoped_and_allowlisted(client):
    created = client.post(
        "/v1/runs", headers=_headers("alpha-viewer"), json={"alarm_id": "alm-alpha-001"}
    )

    assert created.status_code == 201
    body = created.json()
    thread_id = body["thread_id"]
    assert body["status"] == "completed"
    assert body["next_action"] is None
    assert "workspace_id" not in body
    assert "actor_id" not in body
    assert "history" not in body

    state = client.get(f"/v1/runs/{thread_id}", headers=_headers("alpha-viewer"))
    history = client.get(f"/v1/runs/{thread_id}/history", headers=_headers("alpha-viewer"))

    assert state.status_code == history.status_code == 200
    assert state.json()["specialists"] == [
        {"specialist": "equipment_specialist", "summary": "high 温度告警：96.4°C"},
        {"specialist": "sop_specialist", "summary": "1 条 SOP 引用"},
    ]
    assert history.json()["transitions"][-1] == {"node": "finalize", "status": "completed"}
    serialized = f"{state.text}{history.text}"
    assert "workspace_id" not in serialized
    assert "actor_id" not in serialized
    assert "idempotency_key" not in serialized
    assert "tool_executions" not in serialized

    forbidden = client.get(f"/v1/runs/{thread_id}", headers=_headers("beta-viewer"))
    assert forbidden.status_code == 404
    assert forbidden.json()["detail"] == "运行不存在或无权访问"


def test_local_workbench_and_static_assets_are_served(client):
    home = client.get("/")
    script = client.get("/web/app.js")
    styles = client.get("/web/styles.css")

    assert home.status_code == script.status_code == styles.status_code == 200
    assert "流萤 LangGraph" in home.text
    assert "textContent" in script.text
    assert "--ink" in styles.text


def test_pending_review_requires_csrf_and_duplicate_api_resume_returns_same_order(client):
    created = client.post(
        "/v1/runs", headers=_headers("alpha-operator"), json={"alarm_id": "alm-alpha-001"}
    )

    assert created.status_code == 201
    pending = created.json()
    assert pending["status"] == "awaiting_review"
    assert pending["next_action"] == "resume"
    assert pending["pending_review"]["allowed_decisions"] == ["approve", "reject", "edit"]
    assert pending["csrf_token"]

    missing_csrf = client.post(
        f"/v1/runs/{pending['thread_id']}/resume",
        headers=_headers("alpha-operator"),
        json={"decision": "approve"},
    )
    assert missing_csrf.status_code == 403
    assert missing_csrf.json()["detail"] == "CSRF 校验失败"

    approved = client.post(
        f"/v1/runs/{pending['thread_id']}/resume",
        headers={**_headers("alpha-operator"), "X-CSRF-Token": pending["csrf_token"]},
        json={"decision": "approve"},
    )
    repeated = client.post(
        f"/v1/runs/{pending['thread_id']}/resume",
        headers={**_headers("alpha-operator"), "X-CSRF-Token": pending["csrf_token"]},
        json={"decision": "approve"},
    )

    assert approved.status_code == repeated.status_code == 200
    assert approved.json()["status"] == repeated.json()["status"] == "completed"
    assert approved.json()["work_order"]["work_order_id"] == repeated.json()["work_order"][
        "work_order_id"
    ]
    assert "idempotency_key" not in approved.text


def test_edit_resume_and_cross_workspace_alarm_are_fail_closed(client):
    pending = client.post(
        "/v1/runs", headers=_headers("alpha-operator"), json={"alarm_id": "alm-alpha-001"}
    ).json()

    edited = client.post(
        f"/v1/runs/{pending['thread_id']}/resume",
        headers={**_headers("alpha-operator"), "X-CSRF-Token": pending["csrf_token"]},
        json={
            "decision": "edit",
            "work_order": {"title": "人工降载复测", "instructions": "先降载，再复测。"},
        },
    )

    assert edited.status_code == 200
    assert edited.json()["work_order"]["draft"] == {
        "alarm_id": "alm-alpha-001",
        "title": "人工降载复测",
        "instructions": "先降载，再复测。",
    }

    cross_workspace = client.post(
        "/v1/runs", headers=_headers("beta-viewer"), json={"alarm_id": "alm-alpha-001"}
    )
    assert cross_workspace.status_code == 404
    assert cross_workspace.json()["detail"] == "告警不存在或无权访问"


def test_unknown_actor_and_invalid_edit_are_rejected(client):
    unknown_actor = client.post(
        "/v1/runs", headers=_headers("not-a-user"), json={"alarm_id": "alm-alpha-001"}
    )
    assert unknown_actor.status_code == 401

    pending = client.post(
        "/v1/runs", headers=_headers("alpha-operator"), json={"alarm_id": "alm-alpha-001"}
    ).json()
    invalid_edit = client.post(
        f"/v1/runs/{pending['thread_id']}/resume",
        headers={**_headers("alpha-operator"), "X-CSRF-Token": pending["csrf_token"]},
        json={"decision": "edit", "work_order": {"title": "", "instructions": "x"}},
    )
    assert invalid_edit.status_code == 422


def test_pending_api_resume_and_csrf_token_survive_app_restart(tmp_path):
    checkpoint_path = tmp_path / "checkpoints.sqlite"
    with TestClient(create_app(checkpoint_path=checkpoint_path)) as first_client:
        pending = first_client.post(
            "/v1/runs",
            headers=_headers("alpha-operator"),
            json={"alarm_id": "alm-alpha-001"},
        ).json()

    with TestClient(create_app(checkpoint_path=checkpoint_path)) as restarted_client:
        restored = restarted_client.get(
            f"/v1/runs/{pending['thread_id']}", headers=_headers("alpha-operator")
        )
        resumed = restarted_client.post(
            f"/v1/runs/{pending['thread_id']}/resume",
            headers={**_headers("alpha-operator"), "X-CSRF-Token": pending["csrf_token"]},
            json={"decision": "approve"},
        )

    assert restored.status_code == resumed.status_code == 200
    assert restored.json()["csrf_token"] == pending["csrf_token"]
    assert resumed.json()["status"] == "completed"
