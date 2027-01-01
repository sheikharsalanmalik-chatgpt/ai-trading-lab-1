# Lab Core recovery and operational monitoring v0.1

**Status:** Operator-directed local recovery and phone-only monitoring reference implementation. No autonomous trading or external side effects.

## Durable task inputs and replay safety

- Task submission records now persist the exact canonical JSON input payload and stable workflow step ID.
- Runtime preparation rejects any execution payload that differs from the durable submission.
- Durable task inputs are capped at 256 KiB and worker results at 1 MiB; large datasets/artifacts must be referenced, not copied into the control-plane ledger.
- Each task attempt has an explicit attempt number. Completion, failure and recovery records are attempt-scoped.
- Worker registrations must explicitly declare \`replay_safe=True\` before a previously started RESEARCH/SIMULATION task can be replayed.
- External reads, writes and execution are not registered or automatically replayed.
- Recovery uses the same task idempotency key for replay-safe retries. A worker must be deterministic/idempotent and must not perform external side effects.

## Recovery controller

- Inspects workflow runs and classifies each step: COMPLETED, SAFE_TO_RESUME, SAFE_TO_REPLAY, WAITING_FOR_DEPENDENCIES, MANUAL_REVIEW or BLOCKED.
- Detects submitted-but-not-started tasks, started tasks without a terminal record, failed attempts, skipped descendants and missing workers.
- Persists recovery IDs, per-step decisions, replay authorization, manual-review requirements and recovery outcomes in the workflow ledger.
- Recovery is operator-directed: \`auto_resume=False\` is the default. The caller must explicitly request \`auto_resume=True\`.
- Never replays a started task unless its registered worker explicitly declares replay safety and the original submitted input is durable.
- A task never started can be resumed safely. Skipped descendants are resubmitted with dependency results rebuilt from completed prerequisites.
- Repeated recovery attempts correlate by stable workflow step ID and preserve attempt history.
- If replay safety or input provenance is uncertain, the task remains MANUAL_REVIEW / RECOVERY_REQUIRED. No blind retry.

## Monitoring and operational reports

- Workflow ledger exposes bounded run listing.
- Health snapshots report workflow status, duration, event counts, task-state counts, failures, recovery-required tasks, expired/abandoned leases and event-chain validity.
- Operational summaries report status/task counts, average duration and stale RUNNING workflows.
- Stale RUNNING runs and FAILED/PARTIAL/RECOVERY_REQUIRED runs can enqueue operational alerts.
- WorkerHeartbeatRegistry stores worker-instance heartbeats, explicit clean-stop events and bounded metadata; stale instances appear in operational summaries and can enqueue phone alerts.
- Heartbeats are opt-in: worker processes must call the registry periodically. This is a monitoring contract, not yet an autonomous process supervisor.
- Phone notification outbox supports deduplication, delivery/failure state, retry and append-only notification event history. Delivery is at-least-once across a crash between provider send and local acknowledgement; the phone sink must deduplicate by notification ID.
- The outbox enforces \`channel='PHONE'\`; there is no email channel.

## Notification boundary

The outbox does not itself send a push notification. A trusted phone-notification sink must be connected to dispatch pending records. No push provider or external notification service is connected in this increment. This preserves phone-only routing without inventing a delivery capability.

## Recovery safety boundary

Python cannot safely terminate an already-running thread. If a worker times out or the process is interrupted after its durable start event, the run remains RECOVERY_REQUIRED until an operator or recovery controller establishes that replay is safe. No OS-level process supervisor or automatic worker restart is included; stale heartbeat detection only reports missing worker signals. A \`replay_safe\` flag is a trusted worker declaration, not a proof; it must only be set for local, idempotent, side-effect-free work.

SQLite remains the single-host shared-file backend from Step 4. No distributed worker supervisor, multi-host lease service, process sandbox, real model/agent loop, live exchange connection or trading execution is activated.

## Verification completed

- GitHub Actions PR validation run 53199314389: **156 tests passed**; Stage 5 CLI help smoke check passed.
- Coverage includes started-without-completion, replay-safe recovery, manual review for non-replay-safe workers, never-started task resumption, dependency-aware resubmission, repeated recovery correlation, stale-run detection, worker-heartbeat freshness, health summaries, phone-only notification deduplication and failed delivery/retry.
- Latest verified PR head: `a1da7910e8d4097017a1d54e7f0894153dade505`.
- PR #10 is open, draft, mergeable, unmerged and undeployed.
