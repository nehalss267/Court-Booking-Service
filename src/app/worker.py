import logging
import time

from app.config import get_settings
from app.db import SessionLocal
from app.services.reservations import expire_stale_holds

logger = logging.getLogger("court-booking.worker")


def sweep_once() -> int:
    with SessionLocal() as session:
        count = expire_stale_holds(session)
        session.commit()
        return count


def main() -> None:
    settings = get_settings()
    logging.basicConfig(level=logging.INFO)
    while True:
        try:
            count = sweep_once()
            logger.info("expiry sweep finished", extra={"expired": count})
        except Exception as exc:
            logger.error("expiry sweep failed", extra={"error": str(exc)})
        time.sleep(settings.worker_interval_seconds)


if __name__ == "__main__":
    main()
