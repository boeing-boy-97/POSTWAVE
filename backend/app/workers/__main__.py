"""Run the persistent publishing worker: `python -m app.workers`."""

from __future__ import annotations

import logging
import signal
import socket
import threading
import uuid

from app.core.config import get_settings
from app.database.session import session_factory, set_rls_system
from app.integrations.meta.setup import register_configured_connectors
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
        stop.wait(settings.worker_poll_seconds)
    logger.info("Publishing worker stopped.")


if __name__ == "__main__":
    main()
