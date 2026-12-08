"""Approval and publishing state machine for content posts.

Every status change in the application must go through `assert_transition`.
Terminal states: PUBLISHED and CANCELLED.
"""

from __future__ import annotations

from typing import Protocol

from app.core.errors import Conflict
from app.domain.enums import PostStatus as S

TRANSITIONS: dict[str, frozenset[str]] = {
    S.DRAFT: frozenset({S.PENDING_APPROVAL, S.CANCELLED}),
    S.PENDING_APPROVAL: frozenset({S.APPROVED, S.REJECTED, S.DRAFT, S.CANCELLED}),
    # A rejected post must be edited (back to DRAFT) before it can be submitted again.
    S.REJECTED: frozenset({S.DRAFT, S.CANCELLED}),
    S.APPROVED: frozenset({S.SCHEDULED, S.PUBLISHING, S.DRAFT, S.CANCELLED}),
    S.SCHEDULED: frozenset({S.APPROVED, S.PUBLISHING, S.DRAFT, S.CANCELLED}),
    S.PUBLISHING: frozenset({S.PUBLISHED, S.FAILED}),
    S.FAILED: frozenset({S.PUBLISHING, S.PUBLISHED, S.DRAFT, S.CANCELLED}),
    S.PUBLISHED: frozenset(),
    S.CANCELLED: frozenset(),
}

# Statuses in which the body/targets may be edited. Editing always creates a new version
# and returns the post to DRAFT, which invalidates any previous approval.
EDITABLE: frozenset[str] = frozenset({S.DRAFT, S.PENDING_APPROVAL, S.REJECTED, S.APPROVED, S.SCHEDULED, S.FAILED})

TERMINAL: frozenset[str] = frozenset({S.PUBLISHED, S.CANCELLED})


def can_transition(current: str, target: str) -> bool:
    return target in TRANSITIONS.get(current, frozenset())


def assert_transition(current: str, target: str) -> None:
    if not can_transition(current, target):
        raise Conflict(
            f"Cannot change content status from {current} to {target}.",
            code="INVALID_TRANSITION",
            details={"from": current, "to": target},
        )


class _HasStatus(Protocol):
    status: str


def apply_transition(post: _HasStatus, target: str) -> None:
    """The only sanctioned way to change a post's status."""
    assert_transition(post.status, target)
    post.status = target
