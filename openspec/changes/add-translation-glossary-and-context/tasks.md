# Tasks

## 1. Glossary

- [x] 1.1 Read Ditto style guides and map word list entries to target locales and source terms.
- [x] 1.2 Add the style guide and cache lifetime settings, and share one cached glossary between both paths.
- [x] 1.3 Fail when the glossary cannot be loaded, and use an expired copy with a warning.
- [x] 1.4 Match source terms in text and answer exact matches without the model.

## 2. Translation requests

- [x] 2.1 Rewrite the prompt for native product copy, glossary, and item context.
- [x] 2.2 Send block name, notes, and character limits from the queue worker.
- [x] 2.3 Check glossary terms, disallowed wordings, length, and the format of the source, and correct failing translations once.

## 3. Tests

- [x] 3.1 Cover style guide mapping, matching, caching, and load failures.
- [x] 3.2 Cover exact matches, item context, checks, and correction for single and batch requests.
- [x] 3.3 Cover a queued flush and a synchronous webhook while the glossary is unavailable.

## 4. Documentation and validation

- [x] 4.1 Update README and `.env.example`.
- [x] 4.2 Run format, lint, type, unit test, and strict OpenSpec validation checks.
