## ADDED Requirements

### Requirement: Missing translation backfill
The system SHALL expose an authenticated endpoint that queues every text item of a Ditto project whose base text is non-empty and that lacks text for any configured target locale.

#### Scenario: Missing translations are queued
- **WHEN** an authorized caller requests a backfill for a project without `dryRun`
- **THEN** the system queues each text item missing a target-locale translation with its base text and schedules a flush

#### Scenario: Dry run reports without queueing
- **WHEN** an authorized caller requests a backfill with `dryRun` set
- **THEN** the system returns the text items that would be queued and queues nothing

#### Scenario: Library component items are skipped
- **WHEN** a text item missing a translation is linked to a library component
- **THEN** the system reports it as skipped and does not queue it

#### Scenario: Backfill requires credentials and the queue
- **WHEN** the caller lacks the configured bearer key or the queue is not configured
- **THEN** the system rejects the request without queueing anything
