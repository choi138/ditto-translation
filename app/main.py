from __future__ import annotations

import hmac
import logging
from functools import lru_cache, partial

from anyio.to_thread import run_sync
from fastapi import FastAPI, HTTPException, Request, status
from pydantic import BaseModel, ConfigDict, Field

from app.config import Settings, get_settings
from app.developer_ids import (
    DeveloperIdAssigner,
    DeveloperIdAssignment,
    DeveloperIdAssignmentError,
)
from app.ditto import DittoApiClient, DittoApiError
from app.figma import FigmaApiClient, FigmaApiError
from app.models import EventInProgressError
from app.security import SignatureError
from app.service import DittoTranslationService
from app.store import TranslationStore
from app.translator import GeminiTranslator


class DeveloperIdAssignRequest(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    project_id: str = Field(alias="projectId", min_length=1)
    figma_file_key: str | None = Field(default=None, alias="figmaFileKey")
    figma_node_ids: list[str] = Field(default_factory=list, alias="figmaNodeIds")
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

    return app


def authorize_developer_id_request(authorization: str | None, api_key: str) -> None:
    if not api_key.strip():
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Developer ID assignment is not configured",
        )
    provided = (authorization or "").removeprefix("Bearer ").strip()
    if not hmac.compare_digest(provided.encode(), api_key.strip().encode()):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid developer ID assignment credentials",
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
def get_service() -> DittoTranslationService:
    settings = get_settings()
    store = TranslationStore(settings.sqlite_path)
    translator = GeminiTranslator(
        api_key=settings.gemini_api_key,
        model=settings.translation_model,
        timeout_seconds=settings.translation_timeout_seconds,
        batch_timeout_seconds=settings.translation_batch_timeout_seconds,
    )
    ditto_client = DittoApiClient(
        base_url=settings.ditto_api_base_url,
        api_token=settings.ditto_api_token,
        force_variant_creation=settings.ditto_force_variant_creation,
    )
    return DittoTranslationService(
        settings=settings,
        store=store,
        translator=translator,
        ditto_client=ditto_client,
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
