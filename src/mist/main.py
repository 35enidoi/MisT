"""MisT の CLI エントリポイント（`mist` コンソールスクリプト）。"""

from __future__ import annotations

import logging

from mist import __version__
from mist.logging_config import configure_logging
from mist.model.app_model import AppModel
from mist.view.tui.app import MistTuiApp

logger = logging.getLogger(__name__)


def main() -> None:
    """ファイルロガーを初期化し、Textual TUI アプリケーションを起動する。"""
    log_path = configure_logging()
    logger.info("Starting MisT v%s (log_path=%s)", __version__, log_path)

    try:
        # 本番エントリのみ WebSocket ストリーミングを有効化して TUI を起動する
        app_model = AppModel(enable_streaming=True)
        tui_app = MistTuiApp(model=app_model)
        tui_app.run()
    except Exception:
        # 捕捉されなかった致命的例外をログファイルへ記録してから再送出する
        logger.exception("Fatal unhandled exception in MisT")
        raise
    finally:
        logger.info("MisT exited")


if __name__ == "__main__":
    main()
