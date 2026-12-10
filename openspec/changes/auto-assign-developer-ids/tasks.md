# Tasks

## 1. Implementation

- [x] 1.1 Carry the Ditto block name on listed text items.
- [x] 1.2 Plan `{project}.{block}.{english}` keys for Ditto-generated IDs with workspace uniqueness and length trimming.
- [x] 1.3 Rename after each flush when `AUTO_DEVELOPER_IDS` is true, move queued edits to the new IDs, and keep the flush successful on failure.
- [x] 1.4 Avoid plural suffixes reserved by Ditto and retry rejected batches one rename at a time.

## 2. Tests, docs, and validation

- [x] 2.1 Cover key planning, skips, uniqueness, failure handling, queued edit moves, and the flush hook.
- [x] 2.2 Run the queue move script against the provisioned Upstash Redis.
- [x] 2.3 Document the setting in README and `.env.example`.
- [x] 2.4 Run format, lint, type, unit test, and strict OpenSpec validation checks.
