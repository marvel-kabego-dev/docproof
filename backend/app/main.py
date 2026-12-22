"""DocProof FastAPI application entry point."""
from __future__ import annotations

from contextlib import asynccontextmanager
import logging
from typing import AsyncGenerator

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import PlainTextResponse

from app.core import config
from app.runs import reverification
from app.storage import history_db, run_state
from app.api import (
    approve,
    contracts,
    fix,
    history,
    reverify,
    runs,
    trust_score,
    verify,
)
from app.api.legacy import (
    LEGACY_COLLECTION_PATH,
    LEGACY_DEPRECATION_HEADER,
    is_legacy_route,
    legacy_header_values,
)

logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(application: FastAPI) -> AsyncGenerator[None, None]:
    """Clear process-local pointers and recover interrupted file applies."""

    run_state.clear()
    verify.reset_state()
    history_db.init_db()
    reverification.recover_interrupted_fixes()
    yield


app = FastAPI(title=config.APP_TITLE, version=config.APP_VERSION, lifespan=lifespan)

# ---------------------------------------------------------------------------
# CORS — allow the Vite frontend dev server (and any configured origins)
# ---------------------------------------------------------------------------
app.add_middleware(
    CORSMiddleware,
    allow_origins=config.CORS_ORIGINS,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# ---------------------------------------------------------------------------
# Routers
# ---------------------------------------------------------------------------
app.include_router(runs.router)
app.include_router(contracts.router)
app.include_router(verify.router)
app.include_router(approve.router)
app.include_router(reverify.router)
app.include_router(history.router)
app.include_router(trust_score.router)
app.include_router(fix.router)


@app.middleware("http")
async def legacy_deprecation_headers_fallback(request: Request, call_next):
    """Ensure even framework-generated legacy errors carry deprecation headers."""

    try:
        response = await call_next(request)
    except Exception:
        if not is_legacy_route(request.method, request.url.path):
            raise

        logger.exception(
            "Unhandled exception while handling legacy route %s",
            request.url.path,
        )
        response = PlainTextResponse(
            "Internal Server Error",
            status_code=500,
            headers=legacy_header_values(LEGACY_COLLECTION_PATH),
        )

    if is_legacy_route(request.method, request.url.path):
        if "deprecation" not in response.headers:
            response.headers["Deprecation"] = LEGACY_DEPRECATION_HEADER
        if "link" not in response.headers:
            response.headers["Link"] = legacy_header_values(
                LEGACY_COLLECTION_PATH
            )["Link"]
    return response


# ---------------------------------------------------------------------------
# Health check
# ---------------------------------------------------------------------------
@app.get("/health")
def health() -> dict:
    return {"status": "ok"}
