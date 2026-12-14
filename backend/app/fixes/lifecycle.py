"""Fix lifecycle state machine and structured domain errors.

Fix lifecycle state is mutable and separate from the contract's human
``approvalStatus``. The allowed transitions are::

    proposed -> approved | rejected
    approved -> applying
    applying -> confirmed | rolled_back
"""

from __future__ import annotations

from app.core.models import FixLifecycleState

ALLOWED_TRANSITIONS: dict[FixLifecycleState, frozenset[FixLifecycleState]] = {
    "proposed": frozenset({"approved", "rejected"}),
    "approved": frozenset({"applying"}),
    "rejected": frozenset(),
    "applying": frozenset({"confirmed", "rolled_back"}),
    "confirmed": frozenset(),
    "rolled_back": frozenset(),
}


class LifecycleError(Exception):
    """A domain error that maps to an explicit HTTP status and code."""

    def __init__(
        self,
        code: str,
        message: str,
        *,
        status_code: int = 409,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.status_code = status_code


def require_transition(
    current: FixLifecycleState,
    target: FixLifecycleState,
) -> None:
    """Raise ``LifecycleError`` when ``current -> target`` is not allowed."""

    if target not in ALLOWED_TRANSITIONS.get(current, frozenset()):
        raise LifecycleError(
            "invalid_transition",
            f"Fix cannot move from '{current}' to '{target}'.",
        )
