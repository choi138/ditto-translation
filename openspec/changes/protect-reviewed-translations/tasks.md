# Tasks

## 1. Protection

- [x] 1.1 Decide per text item which target variants are protected and which approvals are outdated.
- [x] 1.2 Send an optional status with Ditto updates, and allow status-only updates.
- [x] 1.3 Apply the protection in the queue worker: marks before the translation request, then the source sync, then machine translations with `REVIEW`.
- [x] 1.4 Skip the translator for fully protected items and use protected English text for Developer IDs.
- [x] 1.5 Apply the protection on the synchronous path and fail the event when text items cannot be read.
- [x] 1.6 Log the number of protected and marked variants per flush.

## 2. Tests

- [x] 2.1 Cover kept text, marked approvals (also when another translation fails), repeated source changes, and unchanged source text.
- [x] 2.2 Cover retries after each partial failure, permanent rejections, mixed batches, and fully protected items.
- [x] 2.3 Cover blank variants, missing source variants, and Developer ID text.
- [x] 2.4 Cover the synchronous path and the Ditto request payloads.

## 3. Documentation and validation

- [x] 3.1 Update README behavior notes with the status meanings.
- [x] 3.2 Run format, lint, type, unit test, and strict OpenSpec validation checks.
