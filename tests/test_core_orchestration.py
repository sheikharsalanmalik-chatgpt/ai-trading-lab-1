import pytest
from atl_core.orchestration import WorkflowPlan, WorkflowStep, topological_order

def test_topological_order_is_deterministic_and_respects_dependencies():
    plan = WorkflowPlan("research-cycle", "0.1.0", (
        WorkflowStep("decision", "decision", ("research", "risk")),
        WorkflowStep("risk", "risk", ("signal",)),
        WorkflowStep("research", "research"),
        WorkflowStep("signal", "strategy", ("research",)),
    ))
    assert topological_order(plan) == ("research", "signal", "risk", "decision")

def test_unknown_dependency_is_rejected():
    plan = WorkflowPlan("x", "0.1", (WorkflowStep("a", "agent", ("missing",)),))
    with pytest.raises(ValueError, match="unknown dependencies"): topological_order(plan)

def test_dependency_cycle_is_rejected():
    plan = WorkflowPlan("x", "0.1", (WorkflowStep("a", "agent", ("b",)), WorkflowStep("b", "agent", ("a",))))
    with pytest.raises(ValueError, match="cycle"): topological_order(plan)

def test_duplicate_step_ids_are_rejected():
    plan = WorkflowPlan("x", "0.1", (WorkflowStep("a", "agent"), WorkflowStep("a", "other")))
    with pytest.raises(ValueError, match="duplicate"): topological_order(plan)
