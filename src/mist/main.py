"""CLI entry point for MisT (`mist` console script)."""

from __future__ import annotations

from mist.logging_config import configure_logging
from mist.model.app_model import AppModel
from mist.view.tui.app import MistTuiApp


def main() -> None:
    """Configure file logging and launch the Textual TUI application."""
    configure_logging()
    app = MistTuiApp(model=AppModel())
    app.run()


if __name__ == "__main__":
    main()
