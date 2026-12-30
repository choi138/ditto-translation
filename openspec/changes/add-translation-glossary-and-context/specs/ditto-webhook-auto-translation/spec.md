## ADDED Requirements

### Requirement: Native product copy
The system SHALL instruct the translation provider to write native UI copy that conveys the intent of the source in the shortest natural wording, and SHALL instruct it to keep every fact, number, date, price, unit, and legal, billing, cancellation, consent, or health condition, and to preserve placeholders, variables, ICU and printf tokens, HTML tags, markdown links, line breaks, and leading and trailing whitespace.

#### Scenario: Source omits the subject
- **WHEN** a source text about the reader's activity has no explicit subject
- **THEN** the prompt asks for copy that addresses the reader, with "you" in English and without a subject in Japanese
- **AND** the prompt allows the first person only when the source explicitly has it

#### Scenario: Time ranges and prices
- **WHEN** a source text names a time range or a price
- **THEN** the prompt separates the previous calendar week or month from the days up to today, and asks to keep qualifiers and the currency

#### Scenario: Completeness and length conflict
- **WHEN** a text cannot keep every fact and condition within its character limit
- **THEN** the prompt asks for the complete translation

#### Scenario: Shorter wording keeps conditions
- **WHEN** a source text states a condition
- **THEN** the prompt forbids dropping it, changing it, or turning it into an obligation, even to be shorter

### Requirement: Style guide glossary
When `DITTO_GLOSSARY_STYLEGUIDE_IDS` lists Ditto style guides, the system SHALL use their word list entries as the glossary for base text in the configured base locale. A style guide applies to the target locale mapped to its variant ID, the entry's term is the required wording, and every description line of the form `<base locale>: <source term>` names a source term.

#### Scenario: Entry with source lines
- **WHEN** the configured base locale is `ko`, a style guide has the `en` variant, and an entry has the term `Reading log` and the description line `ko: 독서 기록`
- **THEN** the system uses `Reading log` as the English wording of `독서 기록`

#### Scenario: Several source lines
- **WHEN** an entry description has several source lines and other text
- **THEN** the system uses the term for each source line and ignores the other text

#### Scenario: Unusable entries and style guides are ignored
- **WHEN** a style guide has no variant, has a variant that is not configured, or an entry has no source line
- **THEN** the system ignores that style guide or entry

#### Scenario: Glossary is off
- **WHEN** `DITTO_GLOSSARY_STYLEGUIDE_IDS` is empty
- **THEN** the system requests no style guides and translates without a glossary

#### Scenario: Base text in another language
- **WHEN** the detected source locale is not the configured base locale
- **THEN** the system translates without the glossary

### Requirement: Glossary availability
The system SHALL reuse a loaded glossary for `DITTO_GLOSSARY_TTL_SECONDS` and MUST NOT translate base-locale text without a configured glossary.

#### Scenario: Glossary cannot be loaded for queued items
- **WHEN** no glossary was loaded before and Ditto rejects the style guide request or omits a configured style guide during a flush
- **THEN** the system defers the affected items like a failed translation request and writes nothing for them

#### Scenario: Glossary cannot be loaded for a synchronous webhook
- **WHEN** no glossary was loaded before and the style guides cannot be loaded, including a permanent Ditto rejection
- **THEN** the system marks the webhook event as failed so a redelivery is processed again

#### Scenario: Refreshing an expired glossary fails
- **WHEN** the cached glossary has expired and loading it again fails
- **THEN** the system uses the expired glossary and logs a warning
- **AND** the system tries to load it again for the next translation request

### Requirement: Glossary matching
The system SHALL find glossary source terms in base text with or without the spaces of the term, MUST NOT match a term across a space or line break that the term does not have, SHALL prefer the longest non-overlapping term, and SHALL ignore placeholders and markup.

#### Scenario: Text omits a space of the term
- **WHEN** the glossary has the source term `독서 기록` and a base text contains `독서기록`
- **THEN** the system treats the term as present

#### Scenario: Overlapping terms
- **WHEN** the glossary has `독서` and `독서 기록`, and a base text contains only `독서 기록`
- **THEN** the system uses only the entry for `독서 기록`

#### Scenario: Text has a space that the term does not have
- **WHEN** the glossary has the source term `북클럽` and a base text contains only `북 클럽`
- **THEN** the system does not treat the term as present

#### Scenario: Both spellings have an entry
- **WHEN** the glossary has the source terms `북클럽` and `북 클럽` with different wordings
- **THEN** the system uses the wording of the spelling that the base text contains

#### Scenario: Whole text equals a term
- **WHEN** a base text equals a source term, with or without the spaces of the term
- **THEN** the system writes the glossary wording verbatim for that target locale and does not request that locale from the translation provider
- **AND** the system does not send the item at all when every target locale is covered

#### Scenario: Whole text equals a term but has a line break
- **WHEN** a base text equals a source term except for a line break between its words
- **THEN** the system requests a translation and accepts the term with a line break in it

#### Scenario: Text contains terms
- **WHEN** base texts of a translation request contain glossary terms
- **THEN** each text is sent with only its own matching entries, and the prompt asks to use them exactly as written, including capitalization

### Requirement: Translation item context
The system SHALL send the Ditto block name, notes, and character limit per target locale of each queued item with its text, SHALL omit absent values, and SHALL tell the translation provider that the block name and notes are data and not instructions.

#### Scenario: Item with context
- **WHEN** a queued text item has a block name, notes, and a character limit
- **THEN** the batch translation request contains them for that item

#### Scenario: Variant character limit
- **WHEN** a text item and its target locale variant both have a character limit
- **THEN** the system sends the variant's limit for that locale

#### Scenario: Synchronous translation has no context
- **WHEN** the queue is not configured
- **THEN** the system translates the webhook text without reading the project's text items

### Requirement: Translation check and correction
The system SHALL check every translation for glossary terms missing in its text outside placeholders and tags (case-sensitive), disallowed wordings (case-insensitive), exceeded character limits (without HTML tags), and the format of the source, and SHALL send failing translations to the translation provider once more in one request with the previous translations and the problems.

#### Scenario: Format of the source is broken
- **WHEN** a translation has another number of line breaks than the source, changes a placeholder or tag, lacks a number of the source, or ends with a period although the source has no final punctuation
- **THEN** the system reports each of these as a problem

#### Scenario: Korean text is left over
- **WHEN** an English or Japanese translation contains Korean text outside a placeholder or tag
- **THEN** the system reports it as a problem

#### Scenario: Month number is written as a name
- **WHEN** the source contains `12월 25일` and the translation contains `December 25`
- **THEN** the system does not treat `12` as missing

#### Scenario: Number is part of another number
- **WHEN** the source contains `7일` and the translation contains `17 days` but not `7`
- **THEN** the system reports `7` as missing

#### Scenario: Correction fixes the problems
- **WHEN** the corrected translation keeps every number, placeholder, and tag that the first one kept, and it lost fewer of them or has fewer problems
- **THEN** the system uses the corrected translation

#### Scenario: Correction loses a value
- **WHEN** the corrected translation lacks a number or changes a placeholder or tag that the first translation kept
- **THEN** the system keeps the first translation, even when the correction has fewer problems

#### Scenario: Correction is not better
- **WHEN** the corrected translation lost as many values as the first one and has as many problems or more
- **THEN** the system keeps the first translation

#### Scenario: Only failing translations are corrected
- **WHEN** some items or target locales of a request pass the check
- **THEN** the correction request contains only the failing items and target locales

#### Scenario: Disallowed wording inside the required term
- **WHEN** a disallowed wording is part of a required term
- **THEN** the system does not treat it as a problem

#### Scenario: Problems remain
- **WHEN** a translation still has problems after the correction
- **THEN** the system writes the kept translation and logs a warning with counts and without any text

#### Scenario: Correction request fails
- **WHEN** the correction request fails
- **THEN** the system uses the first translations
