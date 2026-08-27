from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import json

import pytest

from firefly_langgraph import (
    FireflyLangGraphService,
    SyntheticEnterpriseRepository,
    ThreadAccessDenied,
    ThreadConflict,
)
from firefly_langgraph.graph import (
    _build_equipment_specialist_graph,
    _build_sop_specialist_graph,
)


@pytest.fixture
def service(tmp_path):
    instance = FireflyLangGraphService(
        SyntheticEnterpriseRepository(), tmp_path / "checkpoints.sqlite"
    )
    yield instance
    instance.close()


def test_readonly_alarm_completes_without_approval_or_mutation(service):
    result = service.run(
        actor_id="alpha-viewer", alarm_id="alm-alpha-001", thread_id="thread-readonly"
    )

    assert result["status"] == "completed"
    assert result["recommendation"]["action"] == "inspect_and_remeasure"
    assert "approval" not in result
    assert not hasattr(service.repository, "write_work_order")


def test_parallel_specialists_are_reduced_into_one_recommendation(service):
    result = service.run(
        actor_id="alpha-viewer", alarm_id="alm-alpha-001", thread_id="thread-parallel"
    )

    assert {item["specialist"] for item in result["specialist_results"]} == {
        "equipment_specialist",
        "sop_specialist",
    }
    assert result["recommendation"]["citations"] == ["sop-alpha-bearing"]
    assert result["history"].index("dispatch_specialists") < result["history"].index(
        "equipment_specialist"
    )
    assert result["history"].index("dispatch_specialists") < result["history"].index(
        "sop_specialist"
    )


def test_specialist_subgraphs_expose_only_their_bounded_read_contract():
    repository = SyntheticEnterpriseRepository()
    alarm = repository.alarm_for_workspace("ws-suzhou-alpha", "alm-alpha-001")
    specialist_input = {"workspace_id": "ws-suzhou-alpha", "alarm": alarm}

    equipment_graph = _build_equipment_specialist_graph(repository)
    sop_graph = _build_sop_specialist_graph(repository)
    equipment_result = equipment_graph.invoke(specialist_input)
    sop_result = sop_graph.invoke(specialist_input)

    assert equipment_graph.checkpointer is False
    assert sop_graph.checkpointer is False
    assert "analyze_equipment" in equipment_graph.get_graph().nodes
    assert "retrieve_sops" in sop_graph.get_graph().nodes
    assert equipment_result["specialist_results"] == [
        {
            "specialist": "equipment_specialist",
            "equipment_id": "EQ-ALPHA-01",
            "equipment_status": "degraded",
            "finding": "high 温度告警：96.4°C",
        }
    ]
    assert equipment_result["history"] == ["equipment_specialist"]
    assert sop_result["specialist_results"][0]["specialist"] == "sop_specialist"
    assert sop_result["specialist_results"][0]["citations"] == ["sop-alpha-bearing"]
    assert sop_result["history"] == ["sop_specialist"]


def test_thread_checkpoints_are_isolated_and_survive_service_restart(tmp_path):
    checkpoint_path = tmp_path / "checkpoints.sqlite"
    first = FireflyLangGraphService(SyntheticEnterpriseRepository(), checkpoint_path)
    alpha = first.run(
        actor_id="alpha-viewer", alarm_id="alm-alpha-001", thread_id="thread-alpha"
    )
    beta = first.run(
        actor_id="beta-viewer", alarm_id="alm-beta-001", thread_id="thread-beta"
    )
    first.close()

    restarted = FireflyLangGraphService(SyntheticEnterpriseRepository(), checkpoint_path)
    try:
        assert restarted.state_for(
            actor_id="alpha-viewer", thread_id="thread-alpha"
        )["workspace_id"] == "ws-suzhou-alpha"
        assert restarted.state_for(
            actor_id="beta-viewer", thread_id="thread-beta"
        )["workspace_id"] == "ws-wuxi-beta"
        assert restarted.run(
            actor_id="alpha-viewer", alarm_id="alm-alpha-001", thread_id="thread-alpha"
        ) == alpha
        assert beta["workspace_id"] != alpha["workspace_id"]
        with pytest.raises(ThreadAccessDenied):
            restarted.run(
                actor_id="beta-viewer", alarm_id="alm-beta-001", thread_id="thread-alpha"
            )
    finally:
        restarted.close()


def test_checkpoint_read_hides_thread_existence_and_foreign_workspace_state(service):
    service.run(actor_id="alpha-viewer", alarm_id="alm-alpha-001", thread_id="thread-alpha")

    with pytest.raises(ThreadAccessDenied) as foreign_thread:
        service.state_for(actor_id="beta-viewer", thread_id="thread-alpha")
    with pytest.raises(ThreadAccessDenied) as absent_thread:
        service.state_for(actor_id="beta-viewer", thread_id="thread-does-not-exist")

    assert str(foreign_thread.value) == str(absent_thread.value) == "线程不存在或无权访问"


def test_same_actor_cannot_rebind_a_thread_to_a_different_alarm(service):
    service.run(actor_id="alpha-viewer", alarm_id="alm-alpha-001", thread_id="thread-alpha")

    with pytest.raises(ThreadConflict):
        service.run(
            actor_id="alpha-viewer", alarm_id="different-alarm", thread_id="thread-alpha"
        )


def test_cross_workspace_alarm_fails_closed_before_specialists(service):
    result = service.run(
        actor_id="beta-viewer", alarm_id="alm-alpha-001", thread_id="thread-cross-workspace"
    )

    assert result["status"] == "denied"
    assert result["error_code"] == "CROSS_WORKSPACE_DENIED"
    assert result["specialist_results"] == []
    assert "equipment_specialist" not in result["history"]
    assert "sop_specialist" not in result["history"]
    persisted_state = service.state_for(
        actor_id="beta-viewer", thread_id="thread-cross-workspace"
    )
    assert "alarm" not in persisted_state
    serialized = json.dumps(persisted_state, ensure_ascii=False)
    assert "EQ-ALPHA-01" not in serialized
    assert "苏州产线" not in serialized


def test_service_serializes_concurrent_sqlite_access(service):
    def run(thread_id: str) -> dict:
        return service.run(
            actor_id="alpha-viewer", alarm_id="alm-alpha-001", thread_id=thread_id
        )

    with ThreadPoolExecutor(max_workers=2) as executor:
        first, second = list(executor.map(run, ["thread-concurrent-1", "thread-concurrent-2"]))

    assert first["status"] == second["status"] == "completed"
    assert first["thread_id"] != second["thread_id"]
