from __future__ import annotations

import pytest

from firefly_langgraph import FireflyLangGraphService, SyntheticEnterpriseRepository
from firefly_langgraph.repository import SqliteWorkOrderStore


@pytest.fixture
def service(tmp_path):
    instance = FireflyLangGraphService(
        SyntheticEnterpriseRepository(), tmp_path / "checkpoints.sqlite"
    )
    yield instance
    instance.close()


def _start_pending_review(service: FireflyLangGraphService, thread_id: str) -> dict:
    return service.run(
        actor_id="alpha-operator", alarm_id="alm-alpha-001", thread_id=thread_id
    )


def test_work_order_path_interrupts_before_any_write(service):
    pending = _start_pending_review(service, "thread-awaiting-review")

    assert pending["status"] == "awaiting_review"
    assert pending["__interrupt__"][0].value["action"] == "create_work_order"
    assert pending["__interrupt__"][0].value["allowed_decisions"] == [
        "approve",
        "reject",
        "edit",
    ]
    assert "write_work_order" not in pending["history"]
    assert service.work_order_count_for(actor_id="alpha-operator") == 0


def test_approve_creates_one_work_order_and_duplicate_resume_reuses_it(service):
    _start_pending_review(service, "thread-approve")

    approved = service.resume(
        actor_id="alpha-operator",
        thread_id="thread-approve",
        decision={"decision": "approve"},
    )
    repeated = service.resume(
        actor_id="alpha-operator",
        thread_id="thread-approve",
        decision={"decision": "approve"},
    )

    expected_key = SqliteWorkOrderStore.idempotency_key(
        "thread-approve", "create_work_order"
    )
    assert approved["status"] == "completed"
    assert approved["work_order"]["idempotency_key"] == expected_key
    assert repeated["work_order"]["work_order_id"] == approved["work_order"]["work_order_id"]
    assert service.work_order_count_for(actor_id="alpha-operator") == 1


def test_reject_has_zero_work_order_side_effects(service):
    _start_pending_review(service, "thread-reject")

    rejected = service.resume(
        actor_id="alpha-operator",
        thread_id="thread-reject",
        decision={"decision": "reject"},
    )

    assert rejected["status"] == "rejected"
    assert "work_order" not in rejected
    assert "write_work_order" not in rejected["history"]
    assert service.work_order_count_for(actor_id="alpha-operator") == 0


def test_edit_writes_the_human_modified_work_order(service):
    _start_pending_review(service, "thread-edit")

    edited = service.resume(
        actor_id="alpha-operator",
        thread_id="thread-edit",
        decision={
            "decision": "edit",
            "work_order": {
                "title": "人工调整：主轴降载复测",
                "instructions": "先降载 20%，复测后由值班工程师安排检修。",
            },
        },
    )

    assert edited["status"] == "completed"
    assert edited["work_order"]["draft"]["title"] == "人工调整：主轴降载复测"
    assert edited["work_order"]["draft"]["instructions"] == "先降载 20%，复测后由值班工程师安排检修。"
    assert service.work_order_count_for(actor_id="alpha-operator") == 1


def test_pending_review_survives_restart_and_resumes_once(tmp_path):
    checkpoint_path = tmp_path / "checkpoints.sqlite"
    first = FireflyLangGraphService(SyntheticEnterpriseRepository(), checkpoint_path)
    pending = _start_pending_review(first, "thread-restart")
    first.close()

    restarted = FireflyLangGraphService(SyntheticEnterpriseRepository(), checkpoint_path)
    try:
        state = restarted.state_for(
            actor_id="alpha-operator", thread_id="thread-restart"
        )
        resumed = restarted.resume(
            actor_id="alpha-operator",
            thread_id="thread-restart",
            decision={"decision": "approve"},
        )

        assert pending["status"] == state["status"] == "awaiting_review"
        assert resumed["status"] == "completed"
        assert resumed["work_order"]["thread_id"] == "thread-restart"
        assert restarted.work_order_count_for(actor_id="alpha-operator") == 1
    finally:
        restarted.close()
