# Lab Core executable workflow orchestrator v0.1

**Status:** Additive local reference implementation under test. Stacked on the shared message bus increment. Not a production scheduler or autonomous agent runtime.

## Purpose

Execute a validated workflow DAG using explicitly registered local RESEARCH/SIMULATION handlers. Independent ready steps may run concurrently; dependent steps receive the structured results of their prerequisites.

## Execution contract

- Validate workflow identity, step identity, dependencies and cycles before creating a workflow run.
- Create or start only a QUEUED workflow run. Existing RUNNING or terminal runs are not implicitly resumed.
- Use deterministic task IDs and the durable task-submission checks from ControlledRuntime.
- Schedule ready steps up to a configured max_workers bound.
- Pass each worker its declared inputs and a mapping of completed dependency results.
- Record task submission, start, lease acquisition/release/expiry/abandonment, completion, failure, skip, cancellation and recovery-required events in the workflow ledger.
- Assign each running task a logical owner ID and unique lease ID. A configurable default task timeout (300 seconds unless overridden or disabled) bounds the lease; per-step timeout can override it.
- Do not schedule a dependent step unless all prerequisites completed successfully.
- Continue independent branches when another branch fails; report PARTIAL when the workflow has mixed outcomes.
- Enforce optional per-step and whole-workflow timeouts.
- Accept a cooperative cancellation token. Pending work is cancelled before start; already-running work is marked RECOVERY_REQUIRED if it cannot be stopped.
- Never automatically replay a task found started without a terminal result.

## Parallelism and timeout safety

The orchestrator uses a bounded thread pool for registered handlers. All workflow-ledger writes remain on the orchestrator thread; worker threads execute only the registered handler function. Each running task has a logical owner and unique lease record in the workflow ledger. Successful/failed completion releases the lease; a step timeout expires it; a workflow-level cancellation/timeout that abandons an active thread records lease abandonment rather than falsely claiming that the lease naturally expired. Handlers must therefore be trusted, bounded, local RESEARCH/SIMULATION code and must not directly access the shared ledger.

Python cannot safely force-kill an already-running thread. A timeout can stop scheduling, mark the task RECOVERY_REQUIRED and withhold automatic replay, but it cannot prove that the handler stopped. A handler may finish after the orchestration call has returned. This is why workers must not perform external side effects. Process isolation and supervised worker termination are later hardening work.

## Failure and reporting semantics

- FAILED: no task result completed and at least one task failed.
- PARTIAL: at least one task completed, but another task failed, was blocked or was skipped.
- CANCELLED: cancellation completed without an unresolved running worker.
- RECOVERY_REQUIRED: a worker may still be running or was interrupted after its start record; operator review is required.
- COMPLETED: all steps completed successfully.

The report includes run ID, workflow version, per-step state, successful results and elapsed time. The ledger remains the authoritative event history.

## Boundaries

- The orchestrator is an in-process coordinator, not a persistent scheduler. It does not survive process termination or automatically restart workers.
- SQLite is the existing local reference ledger. Shared multi-worker persistence and authenticated worker identities remain Step 4.
- Worker handlers are trusted callables, not sandboxed or authenticated. No arbitrary shell, external tool, network action, paid provider or trading execution is enabled.
- The message bus exists as a separate generic service; this increment does not yet connect every engine or route inter-agent requests through it.
- No voting, Judge, risk-veto or agent/model loop is activated.
- No Stage 5 experiment rules, frozen data or Rapid Gainers Scanner behavior is changed.

## Verification

Synthetic tests cover dependency ordering and result handoff, bounded parallel execution, failure propagation, blocked execution, cycle rejection, cancellation, timeout/recovery behavior, and run-state protection. The full repository test suite and Stage 5 CLI smoke check must pass before this step is accepted.
