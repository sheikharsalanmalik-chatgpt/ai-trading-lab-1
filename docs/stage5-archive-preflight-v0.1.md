# Stage 5 archive checksum preflight v0.1

## Purpose

Check whether the 54 final-day Binance Vision Spot checksum sidecars (27 frozen symbols x 1h/4h) are published and contain valid SHA-256 digests.

This is an availability preflight only. It does not download candle ZIP archives, ingest market data, create a replay ledger, run strategies or evaluate portfolio risk.

## Local run

\`\`\`bash
python scripts/preflight_stage5_archives.py --final-day 2026-12-31 --output stage5_archive_preflight.json
\`\`\`

The default request spacing is 0.2 seconds. The script reports each missing, invalid or failed sidecar and writes a metadata-only JSON report.

## GitHub Actions run

The manual workflow is .github/workflows/stage5-archive-preflight.yml. It can be dispatched only after the workflow file is present on the repository's default branch. After that, select Actions > Stage 5 archive checksum preflight > Run workflow and choose the UTC date.

GitHub documents that workflow_dispatch requires the workflow file to exist on the default branch. A feature-branch-only copy is not manually dispatchable until it is merged to the default branch. See https://docs.github.com/en/actions/how-tos/manage-workflow-runs/manually-run-a-workflow.

## Output interpretation

- READY_FOR_INGESTION_PREFLIGHT_ONLY: all 54 sidecars were retrieved and their digest strings passed format checks. This does not mean the candle ZIP archives have been downloaded or validated.
- BLOCKED_ARCHIVES_NOT_READY: at least one sidecar was missing, invalid or unavailable. Retry later and preserve the exact missing list.

The full OOS runner separately downloads each archive, verifies the ZIP against its sidecar and validates candle coverage. The checksum-only preflight does none of those steps.

## Safety boundary

No market data archive is downloaded. The report contains only sidecar availability metadata. The full OOS cloud workflow remains separately gated by the cloud-processing authorization input and processor/log-retention review.
