"""CLI entry point for MisT (`mist` console script)."""

from __future__ import annotations

import logging

from mist import __version__
from mist.logging_config import configure_logging
from mist.model.app_model import AppModel
from mist.view.tui.app import MistTuiApp

logger = logging.getLogger(__name__)


def main() -> None:
    """Configure file logging and launch the Textual TUI application."""
    log_path = configure_logging()
    logger.info("Starting MisT v%s (log_path=%s)", __version__, log_path)
    try:
        app = MistTuiApp(model=AppModel(enable_streaming=True))
        app.run()
    except Exception:
        logger.exception("Fatal unhandled exception in MisT")
        raise
    finally:
        logger.info("MisT exited")


if __name__ == "__main__":
    main()
