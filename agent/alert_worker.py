
from __future__ import annotations

import asyncio
import logging
import os

from dotenv import load_dotenv

from .agent import create_proactive_monitor_runner


AGENT_DIR = os.path.dirname(os.path.abspath(__file__))

load_dotenv(
    dotenv_path=os.path.join(AGENT_DIR, ".env"),
    override=True,
)

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)s | %(message)s",
)

logger = logging.getLogger("kaya.alert_worker")


async def main() -> None:
    logger.info("Starting Kaya AI proactive monitoring worker...")

    alert_runner = await create_proactive_monitor_runner()

    logger.info(
        "Alert worker started. Monitoring Docker containers..."
    )

    try:
        await alert_runner.run_loop()

    except asyncio.CancelledError:
        logger.info("Alert worker shutting down.")
        raise

    except Exception:
        logger.exception("Alert worker crashed.")
        raise


if __name__ == "__main__":
    try:
        asyncio.run(main())

    except KeyboardInterrupt:
        logger.info("Alert worker stopped.")
