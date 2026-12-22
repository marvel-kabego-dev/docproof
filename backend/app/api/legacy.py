"""Helpers for the transitional global routes.

Every legacy request resolves the latest run exactly once, then reads or
writes through the same run-scoped storage used by the canonical routes.

A4c marks these routes deprecated with standards-based response headers:

- ``Deprecation`` is an Item Structured Field whose value is a Date
  (RFC 9745, RFC 9651 section 3.3.7), here the UTC date this deprecation
  took effect.
- ``Link`` uses the registered ``successor-version`` relation (RFC 5829)
  to point at the canonical run-scoped replacement route (RFC 8288).
- No ``Warning`` header is sent because RFC 9111 section 5.5 obsoletes it.
"""
from __future__ import annotations

from datetime import datetime, timezone
import re

from fastapi import HTTPException, Response

from app.storage import history_db, run_state

# Deprecation took effect when A4c shipped (2026-12-22T00:00:00Z).
LEGACY_DEPRECATION_DATE = datetime(2026, 12, 22, tzinfo=timezone.utc)
LEGACY_DEPRECATION_TIMESTAMP = int(LEGACY_DEPRECATION_DATE.timestamp())
LEGACY_DEPRECATION_HEADER = f"@{LEGACY_DEPRECATION_TIMESTAMP}"
LEGACY_LINK_REL = "successor-version"
LEGACY_COLLECTION_PATH = "/runs"

_LEGACY_GET_PATTERNS = (
    re.compile(r"^/verify/status$"),
    re.compile(r"^/contracts(?:/[^/]+)?$"),
    re.compile(r"^/fixes$"),
    re.compile(r"^/trust-score$"),
    re.compile(r"^/history$"),
)
_LEGACY_POST_PATTERNS = (
    re.compile(r"^/verify$"),
    re.compile(r"^/(?:approve|reject|reverify)/[^/]+$"),
)


def is_legacy_route(method: str, path: str) -> bool:
    """Return whether *method* + *path* is one of the deprecated adapters."""

    normalized = path.rstrip("/") or "/"
    patterns = (
        _LEGACY_GET_PATTERNS
        if method.upper() == "GET"
        else _LEGACY_POST_PATTERNS
        if method.upper() == "POST"
        else ()
    )
    return any(pattern.match(normalized) for pattern in patterns)


def legacy_header_values(successor_path: str) -> dict[str, str]:
    """Return the deprecation and successor link headers for a legacy route."""

    return {
        "Deprecation": LEGACY_DEPRECATION_HEADER,
        "Link": f'<{successor_path}>; rel="{LEGACY_LINK_REL}"',
    }


def apply_legacy_headers(response: Response, successor_path: str) -> None:
    """Attach deprecation headers to an in-progress legacy response."""

    response.headers.update(legacy_header_values(successor_path))


def legacy_http_exception(
    status_code: int,
    detail: str,
    successor_path: str,
) -> HTTPException:
    """Build a legacy error response that still carries deprecation headers."""

    return HTTPException(
        status_code=status_code,
        detail=detail,
        headers=legacy_header_values(successor_path),
    )


def latest_run_id_or_404() -> str:
    run_id = run_state.get_latest_run_id()
    if run_id is None:
        raise legacy_http_exception(
            404,
            "No verification run exists in this process.",
            LEGACY_COLLECTION_PATH,
        )

    if history_db.get_run_record(run_id) is None:
        raise legacy_http_exception(
            404,
            "No verification run exists in this process.",
            LEGACY_COLLECTION_PATH,
        )

    return run_id
