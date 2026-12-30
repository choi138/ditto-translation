from __future__ import annotations

import hmac
import json
import logging
from functools import lru_cache, partial

from anyio.to_thread import run_sync
from fastapi import FastAPI, HTTPException, Request, status
from pydantic import BaseModel, ConfigDict, Field
from qstash import Receiver
from qstash.errors import SignatureError as QStashSignatureError

from app.auto_keys import AutoDeveloperIdAssigner
from app.backfill import BackfillResult, TranslationBackfill
from app.batch import BatchTranslationWorker, FlushResult
from app.config import Settings, get_settings
from app.developer_ids import (
    DeveloperIdAssigner,
    DeveloperIdAssignment,
    DeveloperIdAssignmentError,
)
from app.ditto import DittoApiClient, DittoApiError
from app.figma import FigmaApiClient, FigmaApiError
from app.glossary import DittoGlossary
from app.models import EventInProgressError
from app.queue import (
    FLUSH_ENDPOINT_PATH,
    RECONCILE_ENDPOINT_PATH,
    QStashFlushScheduler,
    QStashReconcileSchedule,
    UpstashQueueStore,
    flush_callback_url,
    reconcile_callback_url,
)
from app.reconcile import TranslationReconciler
from app.security import SignatureError
from app.service import DittoTranslationService
from app.store import TranslationStore
from app.translator import GeminiTranslator

GLOSSARY_TIMEOUT_SECONDS = 10.0


class DeveloperIdAssignRequest(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    project_id: str = Field(alias="projectId", min_length=1)
    figma_file_key: str | None = Field(default=None, alias="figmaFileKey")
    figma_node_ids: list[str] = Field(default_factory=list, alias="figmaNodeIds")
    dry_run: bool = Field(default=False, alias="dryRun")


class BackfillRequest(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    project_id: str = Field(alias="projectId", min_length=1)
    dry_run: bool = Field(default=False, alias="dryRun")


def create_app() -> FastAPI:
    configure_logging(get_settings())
    app = FastAPI(title="Ditto Translation Webhook")

    @app.get("/health")
    def health() -> dict[str, str]:
        return {"status": "ok"}

    @app.post("/webhooks/ditto")
    async def ditto_webhook(request: Request) -> dict[str, object]:
        raw_body = await request.body()
        headers = dict(request.headers)
        try:
            result = await run_sync(
                get_service().process_webhook,
                raw_body,
                headers,
            )
        except SignatureError as exc:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail=str(exc),
            ) from exc
        except EventInProgressError as exc:
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="Ditto webhook event is already in progress",
            ) from exc
        except Exception as exc:
            raise HTTPException(
                status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                detail="Ditto webhook processing failed",
            ) from exc

        return {
            "outcome": result.outcome,
            "reason": result.reason,
            "eventKey": result.event_key,
            "sourceLocale": result.source_locale,
            "updatedLocales": list(result.updated_locales),
        }

    @app.post("/developer-ids/assign")
    async def assign_developer_ids(
        body: DeveloperIdAssignRequest,
        request: Request,
    ) -> dict[str, object]:
        authorize_developer_id_request(
            request.headers.get("authorization"),
            get_settings().developer_id_api_key,
        )
        try:
            assignment = await run_sync(
                partial(
                    get_developer_id_assigner().assign,
                    project_id=body.project_id,
                    figma_file_key=body.figma_file_key,
                    figma_node_ids=body.figma_node_ids,
                    dry_run=body.dry_run,
                )
            )
        except DeveloperIdAssignmentError as exc:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
        except (DittoApiError, FigmaApiError) as exc:
            raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY, detail=str(exc)) from exc
        return developer_id_assignment_response(assignment)

    @app.post(FLUSH_ENDPOINT_PATH)
    async def flush_translations(request: Request) -> dict[str, object]:
        settings = get_settings()
        if not settings.queue_enabled:
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="Translation queue is not configured",
            )
        raw_body = await request.body()
        verify_qstash_request(
            settings,
            request.headers.get("upstash-signature"),
            raw_body,
            url=flush_callback_url(settings.public_base_url),
        )
        project_id = flush_project_id(raw_body)
        result = await run_sync(get_batch_worker().flush, project_id)
        await run_sync(get_reconcile_schedule().ensure)
        return flush_response(result)

    @app.post(RECONCILE_ENDPOINT_PATH)
    async def reconcile_translations(request: Request) -> dict[str, object]:
        settings = get_settings()
        if not settings.queue_enabled:
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="Translation queue is not configured",
            )
        raw_body = await request.body()
        verify_qstash_request(
            settings,
            request.headers.get("upstash-signature"),
            raw_body,
            url=reconcile_callback_url(settings.public_base_url),
        )
        if not settings.reconcile_cron.strip():
            return {"enabled": False}
        result = await run_sync(get_reconciler().reconcile)
        return {
            "enabled": True,
            "checked": result.checked,
            "recorded": result.recorded,
            "queued": result.queued,
        }

    @app.post("/translations/backfill")
    async def backfill_translations(body: BackfillRequest, request: Request) -> dict[str, object]:
        settings = get_settings()
        authorize_admin_request(
            request.headers.get("authorization"),
            settings.developer_id_api_key,
            feature="Translation backfill",
        )
        if not settings.queue_enabled:
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="Translation queue is not configured",
            )
        try:
            result = await run_sync(
                partial(
                    get_translation_backfill().backfill,
                    project_id=body.project_id,
                    dry_run=body.dry_run,
                )
            )
        except DittoApiError as exc:
            raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY, detail=str(exc)) from exc
        return backfill_response(result)

    return app


def backfill_response(result: BackfillResult) -> dict[str, object]:
    return {
        "projectId": result.project_id,
        "dryRun": result.dry_run,
        "queued": 0 if result.dry_run else len(result.missing),
        "missing": list(result.missing),
        "skippedComponents": list(result.skipped_components),
    }


def verify_qstash_request(
    settings: Settings, signature: str | None, raw_body: bytes, *, url: str
) -> None:
    if not signature:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Missing QStash signature",
        )
    receiver = Receiver(
        current_signing_key=settings.qstash_current_signing_key,
        next_signing_key=settings.qstash_next_signing_key,
    )
    try:
        receiver.verify(
            signature=signature,
            body=raw_body.decode("utf-8"),
            url=url,
            clock_tolerance=10,
        )
    except (QStashSignatureError, UnicodeDecodeError) as exc:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid QStash signature",
        ) from exc


def flush_project_id(raw_body: bytes) -> str:
    try:
        payload = json.loads(raw_body)
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail="Invalid flush payload"
        ) from exc
    project_id = payload.get("projectId") if isinstance(payload, dict) else None
    if not isinstance(project_id, str) or not project_id:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="projectId is required")
    return project_id


def flush_response(result: FlushResult) -> dict[str, object]:
    return {
        "projectId": result.project_id,
        "locked": result.locked,
        "translated": result.translated,
        "deferred": result.deferred,
        "dropped": result.dropped,
        "remaining": result.remaining,
    }


def authorize_developer_id_request(authorization: str | None, api_key: str) -> None:
    authorize_admin_request(authorization, api_key, feature="Developer ID assignment")


def authorize_admin_request(authorization: str | None, api_key: str, *, feature: str) -> None:
    if not api_key.strip():
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=f"{feature} is not configured",
        )
    provided = (authorization or "").removeprefix("Bearer ").strip()
    if not hmac.compare_digest(provided.encode(), api_key.strip().encode()):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail=f"Invalid {feature.lower()} credentials",
        )


def developer_id_assignment_response(assignment: DeveloperIdAssignment) -> dict[str, object]:
    return {
        "projectId": assignment.project_id,
        "dryRun": assignment.dry_run,
        "renamed": [
            {"from": rename.current_id, "to": rename.new_id} for rename in assignment.plan.renames
        ],
        "skipped": [
            {"developerId": skip.developer_id, "reason": skip.reason}
            for skip in assignment.plan.skipped
        ],
    }


def configure_logging(settings: Settings) -> None:
    logging.basicConfig(
        level=settings.log_level.upper(),
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
    )


@lru_cache
def get_glossary() -> DittoGlossary:
    settings = get_settings()
    return DittoGlossary(
        settings=settings,
        client=DittoApiClient(
            base_url=settings.ditto_api_base_url,
            api_token=settings.ditto_api_token,
            force_variant_creation=settings.ditto_force_variant_creation,
            timeout_seconds=GLOSSARY_TIMEOUT_SECONDS,
        ),
    )


@lru_cache
def get_service() -> DittoTranslationService:
    settings = get_settings()
    store = TranslationStore(settings.sqlite_path)
    translator = GeminiTranslator(
        api_key=settings.gemini_api_key,
        model=settings.translation_model,
        timeout_seconds=settings.translation_timeout_seconds,
        batch_timeout_seconds=settings.translation_batch_timeout_seconds,
        glossary=get_glossary(),
    )
    ditto_client = DittoApiClient(
        base_url=settings.ditto_api_base_url,
        api_token=settings.ditto_api_token,
        force_variant_creation=settings.ditto_force_variant_creation,
    )
    queue = get_queue()
    return DittoTranslationService(
        settings=settings,
        store=store,
        translator=translator,
        ditto_client=ditto_client,
        queue_store=queue[0] if queue else None,
        scheduler=queue[1] if queue else None,
    )


@lru_cache
def get_queue() -> tuple[UpstashQueueStore, QStashFlushScheduler] | None:
    settings = get_settings()
    if not settings.queue_enabled:
        return None
    return (
        UpstashQueueStore(url=settings.kv_rest_api_url, token=settings.kv_rest_api_token),
        QStashFlushScheduler(
            token=settings.qstash_token,
            base_url=settings.qstash_url,
            callback_url=flush_callback_url(settings.public_base_url),
        ),
    )


@lru_cache
def get_batch_worker() -> BatchTranslationWorker:
    settings = get_settings()
    queue = get_queue()
    if queue is None:
        raise RuntimeError("Translation queue is not configured")
    store, scheduler = queue
    developer_id_assigner = (
        AutoDeveloperIdAssigner(
            settings=settings,
            ditto_client=DittoApiClient(
                base_url=settings.ditto_api_base_url,
                api_token=settings.ditto_api_token,
                force_variant_creation=settings.ditto_force_variant_creation,
            ),
            store=store,
        )
        if settings.auto_developer_ids
        else None
    )
    return BatchTranslationWorker(
        settings=settings,
        store=store,
        scheduler=scheduler,
        developer_id_assigner=developer_id_assigner,
        translator=GeminiTranslator(
            api_key=settings.gemini_api_key,
            model=settings.translation_model,
            timeout_seconds=settings.translation_timeout_seconds,
            batch_timeout_seconds=settings.translation_batch_timeout_seconds,
            glossary=get_glossary(),
        ),
        ditto_client=DittoApiClient(
            base_url=settings.ditto_api_base_url,
            api_token=settings.ditto_api_token,
            force_variant_creation=settings.ditto_force_variant_creation,
        ),
    )


@lru_cache
def get_reconcile_schedule() -> QStashReconcileSchedule:
    settings = get_settings()
    queue = get_queue()
    if queue is None:
        raise RuntimeError("Translation queue is not configured")
    return QStashReconcileSchedule(
        token=settings.qstash_token,
        base_url=settings.qstash_url,
        callback_url=reconcile_callback_url(settings.public_base_url),
        cron=settings.reconcile_cron,
        store=queue[0],
    )


@lru_cache
def get_reconciler() -> TranslationReconciler:
    settings = get_settings()
    queue = get_queue()
    if queue is None:
        raise RuntimeError("Translation queue is not configured")
    store, scheduler = queue
    return TranslationReconciler(
        settings=settings,
        store=store,
        scheduler=scheduler,
        ditto_client=DittoApiClient(
            base_url=settings.ditto_api_base_url,
            api_token=settings.ditto_api_token,
            force_variant_creation=settings.ditto_force_variant_creation,
        ),
    )


@lru_cache
def get_translation_backfill() -> TranslationBackfill:
    settings = get_settings()
    queue = get_queue()
    if queue is None:
        raise RuntimeError("Translation queue is not configured")
    store, scheduler = queue
    return TranslationBackfill(
        settings=settings,
        store=store,
        scheduler=scheduler,
        ditto_client=DittoApiClient(
            base_url=settings.ditto_api_base_url,
            api_token=settings.ditto_api_token,
            force_variant_creation=settings.ditto_force_variant_creation,
        ),
    )


@lru_cache
def get_developer_id_assigner() -> DeveloperIdAssigner:
    settings = get_settings()
    return DeveloperIdAssigner(
        settings=settings,
        ditto_client=DittoApiClient(
            base_url=settings.ditto_api_base_url,
            api_token=settings.ditto_api_token,
            force_variant_creation=settings.ditto_force_variant_creation,
        ),
        figma_client=FigmaApiClient(
            api_token=settings.figma_api_token,
            base_url=settings.figma_api_base_url,
        ),
    )


app = create_app()
