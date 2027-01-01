# Lab Core end-to-end integration and validation v0.1

**Status:** Synthetic end-to-end reference validation. No deployment, production agent connection or trading activation.

## Integrated path

1. A versioned workflow definition is validated against the DAG.
2. The workflow orchestrator schedules eligible registered RESEARCH/SIMULATION workers with bounded parallelism.
3. Each successful worker result is written to the workflow ledger before the completion callback runs.
4. The workflow handoff coordinator publishes that completed step as a validated HandoffEnvelope to the message bus immediately on the coordinator thread, before dependent steps are scheduled.
5. The message bus fans out the result to matching consumers with durable delivery state, leases, retries and append-only delivery events.
6. The coordinator publishes a run summary after orchestration ends, including partial/failed/blocked workflow status and completed step IDs.
7. A consumer claims and acknowledges messages; its processing remains at-least-once and must be idempotent.
8. The workflow monitor reads the workflow ledger and notification outbox to produce health and recovery summaries.

## Idempotency and recovery

- Step event IDs and producer idempotency keys are deterministic from run ID, workflow ID/version and step ID.
- Step envelope timestamps come from the durable task.completed event. Re-publication therefore uses the same envelope content and does not conflict.
- A transient bus failure is recorded in the workflow ledger as handoff.publish_failed. Calling publish_report again with the same WorkflowExecutionReport safely retries.
- Repeated publication returns the same message ID and does not create duplicate bus messages.
- A successful step handoff is published before a dependent step is scheduled. This allows downstream work to consume upstream findings during the same workflow.
- If the durable handoff fails, the completed step is marked RECOVERY_REQUIRED and its dependents are skipped. After publication is repaired, the recovery controller can resume those dependent steps.
- Recovered results can be published through the same publish_report path after a durable recovery completion.

## Stage 5 adapter boundary

- The Stage 5 replay v0.2 adapter remains read-only.
- Its envelope must pass the authenticated AdapterGateway approval and record-type allowlist before it is published.
- Integration tests use one synthetic replay event only. No Binance Vision files, archive data, historical strategy results or frozen Stage 5 experiment rules are modified or ingested.
- No Stage 5 strategy is qualified by this integration test.

## Validation coverage

- Sequential orchestration with immediate upstream-to-downstream handoff.
- Consumer claim, acknowledgement and append-only delivery audit.
- Authenticated adapter approval, allowlist acceptance and Stage 5 replay envelope publication.
- Interrupted task, operator-directed safe recovery, replay authorization and recovered-result handoff.
- Transient message-bus failure, durable failure record, retry and no duplicate message.
- External execution blocked at workflow policy boundary; no execution result is published.
- Existing quality tests continue to cover missing provenance, stale/future timestamps and conflicting evidence. Existing concurrency tests cover file-backed shared SQLite access and competing connections.

## Known limitations

- This is a local reference integration test, not a deployed multi-agent runtime. No live market-intelligence, social-intelligence, risk, Judge, reporting or execution agent is connected.
- The workflow-to-bus coordinator publishes completed step results immediately, but consumer worker processes and their heartbeats are not deployed.
- Message delivery is at-least-once, not exactly-once. Consumers must make processing idempotent.
- SQLite remains a single-host shared-file backend. Multi-host high availability, production process supervision, distributed identity-provider integration, backup/restore drills and external audit anchoring are not established.
- The phone notification outbox still requires a separately approved phone push sink/provider for actual delivery.
- External reads/writes and trading execution remain blocked by policy. No live or paper trading is activated.

## Verification completed

- GitHub Actions run 53200202855: **162 tests passed**; Stage 5 CLI help smoke check passed.
- Tested code head: 1c6930c4dd6423ce3c7e246e0236c8b947496dcc.
- Latest PR head db9e1da3bba244caa442296c12d1f023173734f2 adds documentation only after the passing run.
- PR #11 is open, draft, mergeable and unmerged. No deployment or merge.

Do not merge PR #11 or earlier stacked PRs without explicit user approval.
