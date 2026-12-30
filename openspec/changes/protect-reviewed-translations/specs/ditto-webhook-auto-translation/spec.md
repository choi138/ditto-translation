## ADDED Requirements

### Requirement: Machine translations wait for review
The system SHALL set the Ditto status `REVIEW` in the same update that writes a machine-translated target variant. The system MUST NOT send a status when it writes the unchanged source text to the source-locale variant.

#### Scenario: Translated targets are marked for review
- **WHEN** a Korean base text is translated to `en` and `ja`
- **THEN** each target update contains the translated text and the status `REVIEW`
- **AND** the update of the `ko` variant contains no status

### Requirement: Reviewed translations keep their text
The system MUST NOT write the text of a target variant whose Ditto status is `FINAL` or `WIP` and whose text is not blank. This applies to queued and synchronous processing.

#### Scenario: Other targets of a partly protected item are written
- **WHEN** a base text changes, its `en` variant is `FINAL`, and its `ja` variant is not protected
- **THEN** the system keeps the `en` text
- **AND** the system writes the `ja` translation

#### Scenario: Unreviewed text is replaced
- **WHEN** a target variant has the status `REVIEW` or `NONE`, or has no status
- **THEN** the system writes the new translation to that variant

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

### Requirement: Outdated approvals are marked
When the source text of a protected `FINAL` target variant changed, the system SHALL set that variant's status to `WIP` without sending text. The source text changed when it differs from the stored text of the source-locale variant, or when that variant is not configured, missing, or empty.

#### Scenario: Approved translation of a changed source
- **WHEN** a base text changes and its `en` variant is `FINAL`
- **THEN** the system sets the `en` status to `WIP` and keeps the `en` text

#### Scenario: Source changes again after the mark
- **WHEN** the base text changes again while the `en` variant is `WIP`
- **THEN** the system keeps the approved `en` text and its `WIP` status

#### Scenario: Unchanged source keeps the approval
- **WHEN** an item is queued only to fill a missing `ja` translation and its source text is unchanged
- **THEN** the system leaves the `FINAL` status of the `en` variant
- **AND** the system writes the `ja` translation

#### Scenario: Translation of another target fails
- **WHEN** a base text changes, its `en` variant is `FINAL`, and the `ja` translation fails or is missing in the response
- **THEN** the system has already set the `en` status to `WIP`
- **AND** the system does not sync the source-locale variant in that attempt

#### Scenario: Marks precede the source sync
- **WHEN** marking an outdated approval fails temporarily
- **THEN** the system does not sync the source-locale variant in that attempt
- **AND** the next attempt marks the approval

#### Scenario: Status-only update does not create a variant
- **WHEN** the system marks an outdated approval
- **THEN** the Ditto update contains no text and no `forceVariantCreation`
