# Tasks

## 1. Edited translations

- [x] 1.1 Record fingerprints of machine texts in Upstash Redis and SQLite.
- [x] 1.2 Decide per target variant whether it is pinned, kept, revised, or translated from scratch.
- [x] 1.3 Add a revision request with its own prompt, and accept the format of the edited text.
- [x] 1.4 Write the source-language variant after the target variants on both paths.
- [x] 1.5 Log the number of revised texts per flush.

## 2. Missed changes

- [x] 2.1 Record source fingerprints for finished and permanently rejected items.
- [x] 2.2 Add the workspace check with a recording first run.
- [x] 2.3 Add the signed endpoint and register the QStash schedule from the flush endpoint.

## 3. Tests

- [x] 3.1 Cover edited, revised, machine-written, unrecorded, and untranslated texts, renames, and partial failures.
- [x] 3.2 Cover the revision request, accepted format differences, and corrections.
- [x] 3.3 Cover the first run, missed and new items, queued items, renames, rejections, and repeated failures.
- [x] 3.4 Cover the stores, the schedule, the endpoint, and the synchronous path.
- [x] 3.5 Compare revisions of real copy with Gemini, and run the flow on one item of the Ditto test project.

## 4. Documentation and validation

- [x] 4.1 Update README and `.env.example`.
- [x] 4.2 Run format, lint, type, unit test, and strict OpenSpec validation checks.

## 5. Review findings

- [x] 5.1 Keep the check from queueing an older text, replacing a record, or recording a queued item.
- [x] 5.2 Find items that were renamed during a translation or dropped after repeated failures.
- [x] 5.3 Detect source changes by the processed source on both paths.
- [x] 5.4 Check stale numbers and changed layouts in revisions.
- [x] 5.5 Follow every change of the schedule configuration, and check only the target locales of a new item.
