from __future__ import annotations

import logging

from .bot import CentsBot
from .config import load_config


def configure_logging() -> None:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s | %(levelname)s | %(name)s | %(message)s",
    )


def main() -> None:
    configure_logging()
    config = load_config()
    bot = CentsBot(config)
    bot.run_forever()


if __name__ == "__main__":
    main()

