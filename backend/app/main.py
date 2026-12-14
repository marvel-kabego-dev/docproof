"""DocProof FastAPI application entry point."""
from __future__ import annotations

from contextlib import asynccontextmanager
from typing import AsyncGenerator

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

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


# ---------------------------------------------------------------------------
# Health check
# ---------------------------------------------------------------------------
@app.get("/health")
def health() -> dict:
    return {"status": "ok"}
