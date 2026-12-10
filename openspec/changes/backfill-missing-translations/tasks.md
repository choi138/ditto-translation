# Tasks

## 1. Backfill

- [x] 1.1 List project text items with target-locale variants and select items missing any target translation.
- [x] 1.2 Queue the missing items and schedule a flush unless `dryRun` is set; skip library component items.
- [x] 1.3 Add the authenticated `POST /translations/backfill` endpoint that requires the queue.

## 2. Tests, docs, and validation

- [x] 2.1 Cover selection, dry run, queueing, and endpoint authentication.
- [x] 2.2 Document usage in README.
- [x] 2.3 Run format, lint, type, unit test, and strict OpenSpec validation checks.
