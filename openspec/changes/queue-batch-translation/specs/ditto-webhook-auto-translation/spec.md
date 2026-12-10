## ADDED Requirements

### Requirement: Queued source text intake
When Upstash Redis, QStash, and `PUBLIC_BASE_URL` are configured, the system SHALL acknowledge base text creation and base text change webhooks by queueing the latest base text per project and text item, and SHALL NOT translate or update Ditto inside the webhook request.

#### Scenario: Source text webhook is queued
- **WHEN** the queue is configured and Ditto sends a `TextItem_Created` or `TextItem_Base_Text_Changed` event
- **THEN** the system records the base text for that project and text item, schedules a delayed flush for the project unless one is already scheduled, and responds with outcome `queued`

#### Scenario: Later base text replaces queued text
- **WHEN** a text item that is already queued receives another base text event
- **THEN** the queue keeps only the latest base text for that text item

#### Scenario: Queued webhook redelivery is a duplicate
- **WHEN** Ditto redelivers a webhook whose request ID was already queued
- **THEN** the system responds with outcome `duplicate` and queues nothing

#### Scenario: Variant and unsupported events are not queued
- **WHEN** the queue is configured and Ditto sends a variant text change, an unsupported event, or a malformed payload
- **THEN** the system responds with outcome `skipped` and queues nothing

#### Scenario: Queue failure keeps the webhook retryable
- **WHEN** recording the text or scheduling the flush fails
- **THEN** the system releases the delivery and responds with a server error so Ditto redelivers it

#### Scenario: Synchronous translation without queue settings
- **WHEN** any queue setting is missing
- **THEN** the system translates and updates Ditto inside the webhook request as before

### Requirement: Batch translation flush
The system SHALL translate a project's queued text items through a QStash-signed flush endpoint, in batches, and SHALL keep failed items queued for a later flush.

#### Scenario: Flush translates queued items in batches
- **WHEN** a flush runs for a project with queued items
- **THEN** the system sends one translation request per batch of up to `TRANSLATION_BATCH_SIZE` items and, per batch, writes the configured base-locale variant and then each target locale with one Ditto update request per locale

#### Scenario: Unsigned flush requests are rejected
- **WHEN** a flush request lacks a valid QStash signature for `PUBLIC_BASE_URL` followed by `/jobs/translate`
- **THEN** the system rejects it without processing the queue

#### Scenario: Text edited during a flush stays queued
- **WHEN** a text item's base text changes after the flush read it
- **THEN** the flush does not remove the newer text from the queue

#### Scenario: Failed items are retried later
- **WHEN** a batch translation or Ditto write fails after its retries
- **THEN** the affected items stay queued with an incremented attempt count and another flush is scheduled after `FLUSH_RETRY_DELAY_SECONDS`

#### Scenario: Items are dropped after repeated failures
- **WHEN** an item fails `PENDING_MAX_ATTEMPTS` times
- **THEN** the system removes it from the queue and logs the drop

#### Scenario: Permanent Ditto rejection isolates the item
- **WHEN** Ditto permanently rejects a batch update
- **THEN** the system retries the items one by one, drops only the rejected items, and completes the rest

#### Scenario: Concurrent flush is rescheduled
- **WHEN** a flush starts while another flush for the same project holds the lock
- **THEN** it processes nothing and schedules another flush

#### Scenario: Flush stays within its limits
- **WHEN** more than `FLUSH_MAX_ITEMS` items are queued or the flush reaches `FLUSH_TIME_BUDGET_SECONDS`
- **THEN** the flush stops starting new batches and schedules another flush for the remaining items

### Requirement: Batch translation requests
The system SHALL request batch translations as structured output containing one entry per item with a string for every target locale.

#### Scenario: Batch items are requested with short ids
- **WHEN** a batch translation is requested
- **THEN** the system sends each non-empty text with a short numeric id and requires an `items` array whose entries contain the id and every target locale

#### Scenario: Items missing from the response are not completed
- **WHEN** the response omits an item or a locale string for it
- **THEN** that item is treated as failed and stays queued
