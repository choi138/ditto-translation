from __future__ import annotations

import json
import logging
import time
import uuid
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Protocol

from qstash import QStash
from upstash_redis import Redis

from app.records import TextRecords

FLUSH_ENDPOINT_PATH = "/jobs/translate"
RECONCILE_ENDPOINT_PATH = "/jobs/reconcile"
RECONCILE_SCHEDULE_ID = "ditto-translation-reconcile"
RECONCILE_SCHEDULE_REFRESH_SECONDS = 24 * 3600

logger = logging.getLogger(__name__)

_COMPARE_AND_DELETE_FIELD = """
if redis.call('HGET', KEYS[1], ARGV[1]) == ARGV[2] then
  return redis.call('HDEL', KEYS[1], ARGV[1])
end
return 0
"""
_COMPARE_AND_SET_FIELD = """
if redis.call('HGET', KEYS[1], ARGV[1]) == ARGV[2] then
  redis.call('HSET', KEYS[1], ARGV[1], ARGV[3])
  return 1
end
return 0
"""
_MOVE_FIELD = """
local value = redis.call('HGET', KEYS[1], ARGV[1])
if value then
  if redis.call('HEXISTS', KEYS[1], ARGV[2]) == 0 then
    redis.call('HSET', KEYS[1], ARGV[2], value)
  end
  redis.call('HDEL', KEYS[1], ARGV[1])
  return 1
end
return 0
"""
_ADD_FIELDS = """
for index = 1, #ARGV, 2 do
  redis.call('HSETNX', KEYS[1], ARGV[index], ARGV[index + 1])
end
return 1
"""
_COMPARE_AND_DELETE_KEY = """
if redis.call('GET', KEYS[1]) == ARGV[1] then
  return redis.call('DEL', KEYS[1])
end
return 0
"""


@dataclass(frozen=True)
class PendingTranslation:
    developer_id: str
    text: str
    attempts: int
    raw: str


class TranslationQueueStore(TextRecords, Protocol):
    def claim_event(self, event_key: str, *, ttl_seconds: int) -> bool: ...

    def release_event(self, event_key: str) -> None: ...

    def enqueue(self, project_id: str, developer_id: str, text: str) -> None: ...

    def enqueue_if_absent(self, project_id: str, developer_id: str, text: str) -> bool: ...

    def pending(self, project_id: str) -> list[PendingTranslation]: ...

    def complete(self, project_id: str, item: PendingTranslation) -> bool: ...

    def retry_later(self, project_id: str, item: PendingTranslation) -> bool: ...

    def move_pending(self, project_id: str, current_id: str, new_id: str) -> bool: ...

    def mark_flush_scheduled(self, project_id: str, *, ttl_seconds: int) -> bool: ...

    def clear_flush_scheduled(self, project_id: str) -> None: ...

    def acquire_flush_lock(self, project_id: str, *, ttl_seconds: int) -> str | None: ...

    def release_flush_lock(self, project_id: str, token: str) -> None: ...

    def add_source_fingerprints(self, project_id: str, fingerprints: Mapping[str, str]) -> None:
        """Save the fingerprints of items that have none yet."""
        ...

    def has_source_baseline(self) -> bool: ...

    def mark_source_baseline(self) -> None: ...

    def installed_schedule(self) -> str | None: ...

    def save_installed_schedule(self, description: str, *, ttl_seconds: int) -> None: ...


class FlushScheduler(Protocol):
    def schedule(self, project_id: str, *, delay_seconds: int) -> None: ...


def encode_pending(text: str, attempts: int) -> str:
    return json.dumps(
        {"text": text, "attempts": attempts, "queuedAt": time.time()},
        ensure_ascii=False,
        separators=(",", ":"),
    )


def decode_pending(developer_id: str, raw: str) -> PendingTranslation | None:
    try:
        payload = json.loads(raw)
    except json.JSONDecodeError:
        return None
    if not isinstance(payload, dict) or not isinstance(payload.get("text"), str):
        return None
    attempts = payload.get("attempts")
    return PendingTranslation(
        developer_id=developer_id,
        text=payload["text"],
        attempts=attempts if isinstance(attempts, int) else 0,
        raw=raw,
    )


def next_attempt_payload(item: PendingTranslation) -> str:
    return encode_pending(item.text, item.attempts + 1)


class UpstashQueueStore:
    def __init__(
        self,
        *,
        url: str,
        token: str,
        key_prefix: str = "ditto-translation",
        pending_ttl_seconds: int = 7 * 24 * 3600,
        client: Any | None = None,
    ) -> None:
        self._redis = client or Redis(url=url, token=token)
        self._prefix = key_prefix
        self._pending_ttl_seconds = pending_ttl_seconds

    def claim_event(self, event_key: str, *, ttl_seconds: int) -> bool:
        return bool(self._redis.set(self._key("event", event_key), "1", nx=True, ex=ttl_seconds))

    def release_event(self, event_key: str) -> None:
        self._redis.delete(self._key("event", event_key))

    def enqueue(self, project_id: str, developer_id: str, text: str) -> None:
        key = self._key("pending", project_id)
        self._redis.hset(key, developer_id, encode_pending(text, 0))
        self._redis.expire(key, self._pending_ttl_seconds)

    def enqueue_if_absent(self, project_id: str, developer_id: str, text: str) -> bool:
        key = self._key("pending", project_id)
        added = bool(self._redis.hsetnx(key, developer_id, encode_pending(text, 0)))
        self._redis.expire(key, self._pending_ttl_seconds)
        return added

    def pending(self, project_id: str) -> list[PendingTranslation]:
        raw_items = self._redis.hgetall(self._key("pending", project_id)) or {}
        items = (
            decode_pending(str(developer_id), str(raw))
            for developer_id, raw in dict(raw_items).items()
        )
        return sorted(
            (item for item in items if item is not None),
            key=lambda item: item.developer_id,
        )

    def complete(self, project_id: str, item: PendingTranslation) -> bool:
        return bool(
            self._redis.eval(
                _COMPARE_AND_DELETE_FIELD,
                keys=[self._key("pending", project_id)],
                args=[item.developer_id, item.raw],
            )
        )

    def retry_later(self, project_id: str, item: PendingTranslation) -> bool:
        return bool(
            self._redis.eval(
                _COMPARE_AND_SET_FIELD,
                keys=[self._key("pending", project_id)],
                args=[item.developer_id, item.raw, next_attempt_payload(item)],
            )
        )

    def move_pending(self, project_id: str, current_id: str, new_id: str) -> bool:
        return bool(
            self._redis.eval(
                _MOVE_FIELD,
                keys=[self._key("pending", project_id)],
                args=[current_id, new_id],
            )
        )

    def mark_flush_scheduled(self, project_id: str, *, ttl_seconds: int) -> bool:
        return bool(
            self._redis.set(self._key("scheduled", project_id), "1", nx=True, ex=ttl_seconds)
        )

    def clear_flush_scheduled(self, project_id: str) -> None:
        self._redis.delete(self._key("scheduled", project_id))

    def acquire_flush_lock(self, project_id: str, *, ttl_seconds: int) -> str | None:
        token = uuid.uuid4().hex
        acquired = self._redis.set(self._key("lock", project_id), token, nx=True, ex=ttl_seconds)
        return token if acquired else None

    def release_flush_lock(self, project_id: str, token: str) -> None:
        self._redis.eval(
            _COMPARE_AND_DELETE_KEY,
            keys=[self._key("lock", project_id)],
            args=[token],
        )

    def machine_fingerprints(
        self, project_id: str, item_keys: Sequence[str], locales: Sequence[str]
    ) -> dict[str, dict[str, str]]:
        fields = {
            _machine_field(item_key, locale): (item_key, locale)
            for item_key in item_keys
            for locale in locales
        }
        found: dict[str, dict[str, str]] = {}
        for name, value in self._read_fields("machine", project_id, list(fields)).items():
            item_key, locale = fields[name]
            found.setdefault(item_key, {})[locale] = value
        return found

    def save_machine_fingerprints(
        self, project_id: str, fingerprints: Mapping[str, Mapping[str, str | None]]
    ) -> None:
        key = self._key("machine", project_id)
        values = {
            _machine_field(item_key, locale): value
            for item_key, by_locale in fingerprints.items()
            for locale, value in by_locale.items()
        }
        saved = {name: value for name, value in values.items() if value is not None}
        if saved:
            self._redis.hset(key, values=saved)
        if removed := [name for name in values if name not in saved]:
            self._redis.hdel(key, *removed)

    def source_fingerprints(self, project_id: str, item_keys: Sequence[str]) -> dict[str, str]:
        return self._read_fields("source", project_id, item_keys)

    def save_source_fingerprints(self, project_id: str, fingerprints: Mapping[str, str]) -> None:
        if fingerprints:
            self._redis.hset(self._key("source", project_id), values=dict(fingerprints))

    def add_source_fingerprints(self, project_id: str, fingerprints: Mapping[str, str]) -> None:
        if fingerprints:
            self._redis.eval(
                _ADD_FIELDS,
                keys=[self._key("source", project_id)],
                args=[value for field in fingerprints.items() for value in field],
            )

    def has_source_baseline(self) -> bool:
        return bool(self._redis.exists(self._key("reconcile", "baseline")))

    def mark_source_baseline(self) -> None:
        self._redis.set(self._key("reconcile", "baseline"), "1")

    def installed_schedule(self) -> str | None:
        value = self._redis.get(self._key("reconcile", "schedule"))
        return None if value is None else str(value)

    def save_installed_schedule(self, description: str, *, ttl_seconds: int) -> None:
        self._redis.set(self._key("reconcile", "schedule"), description, ex=ttl_seconds)

    def _read_fields(self, kind: str, project_id: str, fields: Sequence[str]) -> dict[str, str]:
        if not fields:
            return {}
        values = self._redis.hmget(self._key(kind, project_id), *fields)
        return {
            name: str(value)
            for name, value in zip(fields, values, strict=True)
            if value is not None
        }

    def _key(self, kind: str, value: str) -> str:
        return f"{self._prefix}:{kind}:{value}"


class QStashFlushScheduler:
    def __init__(
        self,
        *,
        token: str,
        base_url: str,
        callback_url: str,
        retries: int = 3,
        client: Any | None = None,
    ) -> None:
        self._client = client or QStash(token, base_url=base_url)
        self._callback_url = callback_url
        self._retries = retries

    def schedule(self, project_id: str, *, delay_seconds: int) -> None:
        self._client.message.publish_json(
            url=self._callback_url,
            body={"projectId": project_id},
            delay=f"{max(0, delay_seconds)}s",
            retries=self._retries,
        )


class QStashReconcileSchedule:
    def __init__(
        self,
        *,
        token: str,
        base_url: str,
        callback_url: str,
        cron: str,
        store: TranslationQueueStore,
        client: Any | None = None,
    ) -> None:
        self._client = client or QStash(token, base_url=base_url)
        self._callback_url = callback_url
        self._cron = cron.strip()
        self._store = store

    def ensure(self) -> None:
        """Create or refresh the schedule at most once a day, so that a deploy needs no setup."""
        if not self._cron:
            return
        description = f"{self._cron} {self._callback_url}"
        try:
            if self._store.installed_schedule() == description:
                return
            self._client.schedule.create_json(
                destination=self._callback_url,
                body={},
                cron=self._cron,
                schedule_id=RECONCILE_SCHEDULE_ID,
                retries=1,
            )
            self._store.save_installed_schedule(
                description, ttl_seconds=RECONCILE_SCHEDULE_REFRESH_SECONDS
            )
        except Exception as exc:
            logger.warning(
                "Creating the reconcile schedule failed error_type=%s", exc.__class__.__name__
            )


def flush_callback_url(public_base_url: str) -> str:
    return f"{public_base_url.rstrip('/')}{FLUSH_ENDPOINT_PATH}"


def reconcile_callback_url(public_base_url: str) -> str:
    return f"{public_base_url.rstrip('/')}{RECONCILE_ENDPOINT_PATH}"


def _machine_field(item_key: str, locale: str) -> str:
    return f"{item_key}:{locale}"
