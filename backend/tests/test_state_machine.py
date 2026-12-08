from __future__ import annotations

import pytest

from app.core.errors import Conflict
from app.domain.enums import PostStatus as S
from app.domain.post_state import EDITABLE, TERMINAL, TRANSITIONS, apply_transition, can_transition


class _Post:
    def __init__(self, status: str) -> None:
        self.status = status


def test_published_and_cancelled_are_terminal():
    assert TERMINAL == {S.PUBLISHED, S.CANCELLED}
    for status in TERMINAL:
        assert TRANSITIONS[status] == frozenset()


def test_every_status_has_a_transition_entry():
    assert set(TRANSITIONS) == set(S.ALL)


def test_publish_cannot_skip_approval():
    assert not can_transition(S.DRAFT, S.PUBLISHING)
    assert not can_transition(S.DRAFT, S.PUBLISHED)
    assert not can_transition(S.PENDING_APPROVAL, S.PUBLISHED)
    assert not can_transition(S.REJECTED, S.PENDING_APPROVAL)


def test_only_publishing_or_failed_reaches_published():
    sources = {s for s, targets in TRANSITIONS.items() if S.PUBLISHED in targets}
    assert sources == {S.PUBLISHING, S.FAILED}


def test_apply_transition_rejects_illegal_move_without_changing_state():
    post = _Post(S.DRAFT)
    with pytest.raises(Conflict) as info:
        apply_transition(post, S.PUBLISHED)
    assert info.value.code == "INVALID_TRANSITION"
    assert post.status == S.DRAFT


def test_apply_transition_follows_the_approval_path():
    post = _Post(S.DRAFT)
    for target in (S.PENDING_APPROVAL, S.APPROVED, S.SCHEDULED, S.PUBLISHING, S.PUBLISHED):
        apply_transition(post, target)
    assert post.status == S.PUBLISHED


def test_editable_statuses_exclude_in_flight_and_terminal():
    assert S.PUBLISHING not in EDITABLE
    assert S.PUBLISHED not in EDITABLE
    assert S.CANCELLED not in EDITABLE
