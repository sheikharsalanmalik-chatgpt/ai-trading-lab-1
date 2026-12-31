"""Declarative workflow DAG validation; execution is intentionally out of scope."""
from __future__ import annotations
from dataclasses import dataclass

@dataclass(frozen=True)
class WorkflowStep:
    step_id: str
    component: str
    depends_on: tuple[str, ...] = ()

@dataclass(frozen=True)
class WorkflowPlan:
    workflow_id: str
    version: str
    steps: tuple[WorkflowStep, ...]

def topological_order(plan: WorkflowPlan) -> tuple[str, ...]:
    if not plan.workflow_id or not plan.version: raise ValueError("workflow_id and version are required")
    by_id: dict[str, WorkflowStep] = {}
    for step in plan.steps:
        if not step.step_id or not step.component: raise ValueError("each step requires step_id and component")
        if step.step_id in by_id: raise ValueError(f"duplicate step_id: {step.step_id}")
        by_id[step.step_id] = step
    for step in plan.steps:
        unknown = set(step.depends_on) - set(by_id)
        if unknown: raise ValueError(f"unknown dependencies for {step.step_id}: {sorted(unknown)}")
        if step.step_id in step.depends_on: raise ValueError(f"step cannot depend on itself: {step.step_id}")
    remaining = {key: set(step.depends_on) for key, step in by_id.items()}
    ordered: list[str] = []
    while remaining:
        ready = sorted(key for key, deps in remaining.items() if not deps)
        if not ready: raise ValueError("workflow dependency cycle detected")
        for key in ready: ordered.append(key); del remaining[key]
        for deps in remaining.values(): deps.difference_update(ready)
    return tuple(ordered)
