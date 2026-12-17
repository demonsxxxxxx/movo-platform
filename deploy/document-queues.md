# Document queues and cross-host delivery

The default remains one worker on `document_processing`. The optional `document-split` Compose profile adds separate consumers. Producer routing is controlled separately with `MOVO_DOC_PROCESSING_QUEUE_MODE`. Run from the repository root with the same Compose project, overrides and image versions as production.

## T21, T22. Configuration

| Operation | Queue variable under MOVO_DOC_PROCESSING_ | Default queue | Worker tuning |
| --- | --- | --- | --- |
| Preview | PREVIEW_QUEUE | document.preview | MOVO_DOC_PREVIEW_CONCURRENCY, MOVO_DOC_PREVIEW_MEMORY |
| Parse | PARSE_QUEUE | document.parse | MOVO_DOC_PARSE_CONCURRENCY, MOVO_DOC_PARSE_MEMORY |
| Index, including automatic indexing | INDEX_QUEUE | document.index | MOVO_DOC_INDEX_CONCURRENCY, MOVO_DOC_INDEX_MEMORY |

Choose distinct names and avoid sharing a queue with another deployment. Set memory limits for representative input sizes and available RAM. Monitor `/api/ready` for per-queue readiness, consumer counts, Redis depth and age in seconds. Age is unknown for old deliveries without a timestamp. A missing queue causes HTTP 503 on readiness. Liveness remains independent. Use the per-queue details for capability-specific alerts.

## T23. Migration and rollback

1. Upgrade the document API, old queue worker and callback recipients on all hosts first. Keep legacy routing. Drain or reconcile work started by earlier workers before moving to ownership-aware processing. Earlier running jobs with no lease require operator review. Stop the old worker and reconcile its storage and callback outcome first. Only for a known incomplete, unowned operation run `bash deploy/cli/document-queues.sh adopt-legacy JOB_ID`. The command conditionally moves one old running record to the legacy queue and republishes its stored payload. If publishing fails, inspect that queue and use `redeliver` for the same ID. Do not adopt work whose side effects are uncertain.
2. Verify the same shared broker, database, callback configuration and storage on every machine. Start the new consumers. On an application host with local consumers, run `bash deploy/cli/document-queues.sh split`. The command checks subscriptions before switching the API. A cold worker can take longer than the inspection window. Retry the check after it starts.
3. Persist `MOVO_DOC_PROCESSING_QUEUE_MODE=split` and enable the Compose profile on future deployments. Run `bash deploy/cli/document-queues.sh status`. Verify sample preview, parsing, automatic indexing and retrieval in both directions.
4. Keep old consumers until all producers have switched. Check `bash deploy/cli/document-queues.sh drained legacy` repeatedly and verify every expected worker is reachable. Inspector snapshots are not atomic and cannot prove an unreachable consumer has no pending jobs. Compare MongoDB job IDs with worker inventories. For a verified lost dispatch or expired claim, run `bash deploy/cli/document-queues.sh redeliver JOB_ID` only after checking the original consumer. The command targets the original queue. A worker claims the existing job before execution.
5. For rollback run `bash deploy/cli/document-queues.sh legacy` and persist legacy mode. Leave the three consumers online until `bash deploy/cli/document-queues.sh drained split` succeeds and the inventory is reconciled. These commands never purge queues or stop consumers.

For worker-only nodes start just the intended consumers with `docker compose --profile document-split up -d --no-deps document-preview-worker` or the corresponding parse and index services. Do not run the API cutover script on a worker-only machine. On API-only machines use the same preflight with `docker compose exec -T document-api python -m app.workers.queue_admin --check split`, set the producer mode and recreate only document-api. Repeat with legacy for rollback.

## T24, T25. Shared files and callbacks

Mount the same storage at `MOVO_KNOWLEDGE_MOUNT` on both hosts using an absolute existing path. Provide the same deployment secrets, external MongoDB and Redis, including the document service and callback credentials. Provision them before starting any worker with `--no-deps`. Set `MOVO_PREVIEW_CALLBACK_BASE_URL` and `MOVO_ADMIN_CALLBACK_BASE_URL` to trusted internal services reachable from the workers. Set `MOVO_DOC_PROCESSING_MONGODB_URI` and `MOVO_DOC_PROCESSING_REDIS_URL` or the corresponding external data service overrides. Keep host clocks synchronized for the document lease.

A job stores its outcome before callback delivery. Retry after lost acknowledgement must reuse that outcome. Confirm the same job ID and attempt produce a single published preview even if the source was already removed. Monitor failed callbacks separately from processing errors. A failed callback after retry exhaustion requires investigation. Do not blindly resubmit an external side effect.

## T26. Shared retrieval

Use a shared `MOVO_DOC_PROCESSING_WEAVIATE_ENDPOINT` on all hosts. A host-local DNS alias can resolve to two distinct stores even with identical configuration. The first split-mode API index or retrieval establishes a fingerprint in `knowledge_vector_profiles` per tenant. Workers compare the resolved endpoint, collection, distance, chunk stage, model identity and dimensions. A mismatch blocks indexing or search. A planned model or collection migration needs a coordinated reindex, profile migration and retrieval verification before restoring traffic. Fingerprint equality does not replace the two-way retrieval test in V13. Check identical document and chunk IDs with a randomized marker, then repeat with an unauthorized tenant.
