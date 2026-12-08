"""Run the persistent publishing worker: `python -m app.workers`."""

from __future__ import annotations

import logging
import signal
import socket
import threading
import uuid
from collections.abc import Callable
from datetime import timedelta

from sqlalchemy import delete
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.time import utcnow
from app.database.session import session_factory, set_rls_system
from app.integrations.meta.setup import register_configured_connectors
from app.models.ops import WorkerHeartbeat
from app.publishing.worker import run_once

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
logger = logging.getLogger("socialpilot.worker")


def main() -> None:
    settings = get_settings()
    register_configured_connectors()  # the worker publishes, so it needs the same connectors as the API
    worker_id = f"{socket.gethostname()}-{uuid.uuid4().hex[:8]}"[:64]
    stop = threading.Event()

    def _request_stop(signum: int, _frame: object) -> None:
        logger.info("Stop requested (signal %s); finishing the current job.", signum)
        stop.set()

    signal.signal(signal.SIGTERM, _request_stop)
    signal.signal(signal.SIGINT, _request_stop)

    logger.info("Publishing worker %s started (poll every %.1fs)", worker_id, settings.worker_poll_seconds)
    factory = session_factory()
    while not stop.is_set():
        try:
            with factory() as db:
                set_rls_system(db)  # the worker serves every workspace; it is a trusted server path
                result = run_once(db, worker_id=worker_id)
            if result["processed"] or result["promoted"]:
                logger.info("Pass complete: %s", result)
        except Exception:  # keep the worker alive; log and retry on the next poll
            logger.exception("Worker pass failed; retrying after the poll interval.")
        _heartbeat(factory, worker_id)
        stop.wait(settings.worker_poll_seconds)
    logger.info("Publishing worker stopped.")


def _heartbeat(factory: Callable[[], Session], worker_id: str) -> None:
    """Record that this worker is alive. A failure here is logged and never stops publishing."""
    try:
        with factory() as db:
            set_rls_system(db)
            row = db.get(WorkerHeartbeat, worker_id)
            now = utcnow()
            # Keep the table small: drop rows from workers that have not been seen for a day.
            db.execute(delete(WorkerHeartbeat).where(WorkerHeartbeat.last_seen_at < now - timedelta(days=1)))
            if row is None:
                db.add(WorkerHeartbeat(worker_id=worker_id, last_seen_at=now))
            else:
                row.last_seen_at = now
            db.commit()
    except Exception:
        logger.exception("Could not record worker heartbeat.")


if __name__ == "__main__":
    main()
