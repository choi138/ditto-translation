# Tasks

## 1. Queue

- [x] 1.1 Add the Upstash Redis store with event deduplication, latest-text pending hash, compare-and-delete completion, retry counter, scheduled flag, and owner-token lock.
- [x] 1.2 Add the QStash scheduler that publishes a delayed flush to `PUBLIC_BASE_URL/jobs/translate`.
- [x] 1.3 Queue base text webhooks when the queue is configured and keep the synchronous path otherwise.

## 2. Flush

- [x] 2.1 Add the batch worker with per-project lock, item cap, time budget, retries, drops, and rescheduling.
- [x] 2.2 Add batched Ditto text updates with per-item fallback on permanent rejection.
- [x] 2.3 Add the QStash-signed `POST /jobs/translate` endpoint.

## 3. Tests, docs, and validation

- [x] 3.1 Cover queue intake, flush behavior, the Redis store, the scheduler, and flush signature checks.
- [x] 3.2 Run the Redis store and QStash publish against the provisioned Upstash resources.
- [x] 3.3 Document settings and the rollback switch in README and `.env.example`.
- [x] 3.4 Run format, lint, type, unit test, and strict OpenSpec validation checks.
