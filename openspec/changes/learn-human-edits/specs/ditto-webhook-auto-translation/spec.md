## ADDED Requirements

### Requirement: Edited translations are recognized without a status
The system SHALL keep a fingerprint of every target text that it translated from scratch. The system SHALL treat a non-blank target text without a matching fingerprint as edited by a person, whatever its status is. The system MUST NOT store the text itself for this purpose. This applies to queued and synchronous processing.

#### Scenario: Person edits a machine translation
- **WHEN** a target text differs from the text that the system wrote last
- **THEN** the system treats that text as edited, also when its status is `REVIEW` or `NONE`

#### Scenario: Machine translation is replaced
- **WHEN** the source changes and the target text is the one that the system wrote
- **THEN** the system translates that target from scratch

#### Scenario: Text without a record
- **WHEN** a target text was written before the system kept fingerprints
- **THEN** the system treats it as edited

#### Scenario: Untranslated copy
- **WHEN** a target text for another language than Korean contains Korean text and is not pinned
- **THEN** the system translates that target from scratch

#### Scenario: Item is renamed
- **WHEN** the Developer ID of a text item changes
- **THEN** its fingerprints still apply

### Requirement: Source changes are detected by the processed source
The system SHALL keep a fingerprint of the source text that it processed last for each item, on the queued and the synchronous path, and SHALL treat a source as changed when its fingerprint differs. The system SHALL compare the source-locale variant only for an item without a record.

#### Scenario: Source variant differs on purpose
- **WHEN** an item is processed with an unchanged base text and its source-locale variant is blank or differs from the base text
- **THEN** the system keeps edited target texts and does not change the status of a `FINAL` target

#### Scenario: Source variant was edited before the base text
- **WHEN** a person writes the new source text to the source-locale variant and then changes the base text to it
- **THEN** the system detects the source change
- **AND** the revision request does not contain the source-locale variant as the previous source

### Requirement: Edited translations follow their source
When the source of an edited target text changed, the system SHALL request a revision that contains the edited text and the previous source text, and SHALL instruct the provider to change only what the source change requires. The system SHALL send revisions in a separate request from translations. The glossary, placeholder, and number rules apply to revisions. The system MUST NOT keep a fingerprint for a revised text, so that later source changes revise it again.

#### Scenario: Source changes after an edit
- **WHEN** a person edited the `en` text and the Korean source changes
- **THEN** the system writes a revision of the edited `en` text with the status `REVIEW`
- **AND** a machine-written `ja` text of the same item is translated from scratch

#### Scenario: Source changes again
- **WHEN** the source changes after a revision
- **THEN** the system revises the revised text

#### Scenario: Source is unchanged
- **WHEN** an item is processed only to fill a missing `ja` translation and its source is unchanged
- **THEN** the system keeps the edited `en` text and its status

#### Scenario: Edited text has its own format
- **WHEN** the edited text has another number of line breaks than its source, or ends with a period that its source does not have
- **THEN** the system accepts the line breaks and the period of the edited text in the revision
- **AND** the system requests one correction for a line break count that neither the new source nor the edited text has

#### Scenario: Edited text spells out a number
- **WHEN** the edited text contains no number that its source does not have, and leaves out a number of its source, for example "once a day"
- **THEN** the system accepts a revision without that number

#### Scenario: Revision keeps a stale number
- **WHEN** a revision leaves out a number of the new source, and the edited text has another number instead or the previous source is unknown
- **THEN** the system requests one correction

#### Scenario: Revision breaks a placeholder
- **WHEN** a revision does not contain the placeholders of the new source
- **THEN** the system requests one correction

#### Scenario: Revisions are observable
- **WHEN** a flush finishes
- **THEN** the system logs how many texts it revised, without logging text

### Requirement: Source sync completes an item
The system SHALL write the source-locale variant only after every target write of that item succeeded in the same attempt.

#### Scenario: Target write fails
- **WHEN** writing one target variant fails temporarily
- **THEN** the system does not write the source-locale variant in that attempt
- **AND** the next attempt still detects the source change

### Requirement: Missed source changes are recovered
With the queue enabled, the system SHALL periodically compare every base text with the source that was last processed for that item, and SHALL queue items that differ. Items that are linked to components and blank texts are ignored. The system MUST NOT replace a text that is already queued for the item, and MUST NOT replace the record of a translation that finished during the check.

#### Scenario: Webhook was not delivered
- **WHEN** a base text changed and no translation finished for it
- **THEN** the next check queues the item with its current base text

#### Scenario: Translation finishes during the check
- **WHEN** the check read an older base text and a flush finished with a newer one in the meantime
- **THEN** the check reads the base text again and does not queue the older one

#### Scenario: Item was renamed before the write
- **WHEN** a queued change is dropped because its Developer ID no longer exists, also when the item was renamed after the flush read it
- **THEN** the next check queues the item under its new Developer ID

#### Scenario: Item is waiting in the queue
- **WHEN** the check finds an item without a record that is still queued
- **THEN** the system does not record it as processed
- **AND** a later check queues it again if its translation is dropped after repeated failures

#### Scenario: First check
- **WHEN** the check runs for the first time
- **THEN** the system records the current base texts and queues nothing for items without a record

#### Scenario: New item
- **WHEN** a later check finds an item without a record
- **THEN** the system queues it when a translation for a target locale of its source language is missing, and otherwise only records it

#### Scenario: Ditto rejects the item permanently
- **WHEN** Ditto permanently rejects the writes of an item that is listed under its queued Developer ID
- **THEN** later checks do not queue the same source text again

#### Scenario: Schedule registration
- **WHEN** a flush finishes, and the schedule was not refreshed in the last day or the installed interval or URL differs from the configured one
- **THEN** the system creates or updates the QStash schedule with a fixed schedule ID
- **AND** a failure to do so does not fail the flush

#### Scenario: Unsigned check request
- **WHEN** `POST /jobs/reconcile` is called without a valid QStash signature for its URL
- **THEN** the system rejects the request and checks nothing

#### Scenario: Check is turned off
- **WHEN** `RECONCILE_CRON` is empty
- **THEN** the system creates no schedule and a signed check request does nothing

## MODIFIED Requirements

### Requirement: Reviewed translations keep their text
The system MUST NOT write the text of a target variant whose Ditto status is `FINAL` or `WIP` and whose text is not blank. This applies to queued and synchronous processing.

#### Scenario: Other targets of a partly protected item are written
- **WHEN** a base text changes, its `en` variant is `FINAL`, and its `ja` variant is not protected
- **THEN** the system keeps the `en` text
- **AND** the system writes the `ja` translation

#### Scenario: Unreviewed text is updated
- **WHEN** the source changed and a target variant has the status `REVIEW` or `NONE`, or has no status
- **THEN** the system writes a new translation or a revision to that variant

#### Scenario: Blank variant is not protected
- **WHEN** a target variant is `FINAL` or `WIP` and its text is blank
- **THEN** the system writes the translation to that variant with the status `REVIEW`

#### Scenario: Fully protected item is not translated
- **WHEN** every target variant of a queued text item is protected
- **THEN** the system does not send that item to the translation provider
- **AND** the system syncs the source-locale variant and removes the item from the queue

#### Scenario: Items with different protection share a batch
- **WHEN** one batch contains protected and unprotected target variants
- **THEN** the system writes only the unprotected variants of each item

#### Scenario: Developer ID uses the protected text
- **WHEN** automatic Developer IDs are enabled and the variant used for the key is protected
- **THEN** the system builds the key from the stored variant text

#### Scenario: Synchronous result omits protected targets
- **WHEN** the synchronous path keeps a protected target variant
- **THEN** the updated locales in the response do not contain that locale

#### Scenario: Unreadable text items do not cause unprotected writes
- **WHEN** the synchronous path cannot read the project's text items after its retries
- **THEN** the system writes nothing to Ditto and marks the event as retryable

#### Scenario: Protection is observable
- **WHEN** a flush finishes
- **THEN** the system logs how many variants it protected and how many approvals it marked, without logging text

### Requirement: Self-generated webhook loop prevention
The system SHALL prevent webhook cascades caused by its own Ditto target-locale updates.

#### Scenario: Echoed service update is received
- **WHEN** Ditto sends a webhook for the same project, text item, locale, and text that the system recently wrote
- **THEN** the system marks the event as skipped and performs no translation or Ditto update

#### Scenario: Repeated echoed service update is received
- **WHEN** Ditto sends multiple webhooks for the same project, text item, locale, and text that the system recently wrote
- **THEN** the system skips each matching webhook until the outbound update marker expires

#### Scenario: Failed service update is not marked as self-generated
- **WHEN** the system fails to write a target locale after exhausting Ditto update retries
- **THEN** the system does not create a self-generated update marker for that failed write

#### Scenario: Target-variant echo remains skipped after later target failure
- **WHEN** the system successfully writes one target-locale variant and a later target-locale update fails
- **THEN** an echoed webhook for the successful target-locale variant is skipped as self-generated while the original base webhook remains retryable

#### Scenario: Source-variant echo remains skipped after later target failure
- **WHEN** a target-locale update fails after an earlier attempt already wrote the source-locale variant
- **THEN** the system does not write the source-locale variant again in the failed attempt
- **AND** an echoed webhook for the earlier source-locale write is skipped as self-generated while the original base webhook remains retryable

#### Scenario: Real source edit is received
- **WHEN** Ditto sends a base text webhook whose text does not match a recent service-generated update
- **THEN** the system processes the webhook as a normal source edit
