"""Publishing worker heartbeat and GET /api/health/worker.

These tests use no provider and no network. They exercise the database heartbeat only.
"""

from __future__ import annotations

import logging
from datetime import timedelta

import pytest
from fastapi.testclient import TestClient

from app.core.config import get_settings
from app.core.time import utcnow
from app.database.session import session_factory, set_rls_system
from app.main import create_app
from app.models.ops import WorkerHeartbeat
from app.workers.__main__ import _heartbeat


@pytest.fixture()
def client(db):
    return TestClient(create_app())


def _write(worker_id: str, seen_at):
    s = session_factory()()
    set_rls_system(s)
    s.add(WorkerHeartbeat(worker_id=worker_id, last_seen_at=seen_at))
    s.commit()
    s.close()


def test_health_reports_missing_when_no_worker_has_ever_run(client):
    body = client.get("/api/health/worker").json()
    assert body == {
        "status": "missing",
        "seconds_since_heartbeat": None,
        "stale_after_seconds": get_settings().worker_stale_seconds,
    }


def test_health_reports_ok_for_a_recent_heartbeat(client):
    _write("w-recent", utcnow() - timedelta(seconds=5))
    body = client.get("/api/health/worker").json()
    assert body["status"] == "ok"
    assert 0 <= body["seconds_since_heartbeat"] < get_settings().worker_stale_seconds


def test_health_reports_stale_when_the_last_heartbeat_is_old(client):
    stale = get_settings().worker_stale_seconds + 60
    _write("w-old", utcnow() - timedelta(seconds=stale))
    body = client.get("/api/health/worker").json()
    assert body["status"] == "stale"
    assert body["seconds_since_heartbeat"] >= stale


def test_health_uses_the_most_recent_worker(client):
    _write("w-old", utcnow() - timedelta(hours=3))
    _write("w-new", utcnow() - timedelta(seconds=2))
    assert client.get("/api/health/worker").json()["status"] == "ok"


def test_health_response_never_exposes_worker_ids(client):
    _write("secret-worker-host-abc123", utcnow())
    assert "secret-worker-host" not in client.get("/api/health/worker").text


def test_heartbeat_inserts_then_updates_the_same_row(db):
    factory = session_factory()
    _heartbeat(factory, "w-1")
    _heartbeat(factory, "w-1")
    rows = db.query(WorkerHeartbeat).all()
    assert [r.worker_id for r in rows] == ["w-1"]


def test_heartbeat_prunes_workers_not_seen_for_a_day(db):
    _write("w-gone", utcnow() - timedelta(days=2))
    _heartbeat(session_factory(), "w-live")
    ids = {r.worker_id for r in db.query(WorkerHeartbeat).all()}
    assert ids == {"w-live"}


def test_heartbeat_failure_is_logged_and_does_not_raise(caplog):
    def broken_factory():
        raise RuntimeError("database unreachable")

    caplog.set_level(logging.ERROR, logger="socialpilot.worker")
    _heartbeat(broken_factory, "w-x")  # must not raise: publishing continues
    assert "Could not record worker heartbeat" in caplog.text
