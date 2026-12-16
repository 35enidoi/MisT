"""TUI 画面を標準エラー出力で崩さないためのファイルベースロギング設定。"""

from __future__ import annotations

import logging
import os
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import Optional

from platformdirs import user_log_dir

APP_NAME = "mist"
LOG_DIR_ENV = "MIST_LOG_DIR"
DEFAULT_LOG_FILENAME = "mist.log"


def get_log_dir() -> Path:
    """ログファイルの保存先ディレクトリを解決する（環境変数 MIST_LOG_DIR で上書き可能）。"""
    override_dir = os.environ.get(LOG_DIR_ENV)

    if override_dir:
        return Path(override_dir)

    return Path(user_log_dir(APP_NAME))


def configure_logging(
    *,
    level: int = logging.INFO,
    log_dir: Optional[Path] = None,
    filename: str = DEFAULT_LOG_FILENAME,
) -> Path:
    """`mist` および `Bromine` ロガーへローテーション付きファイルハンドラを設定する。

    Args:
        level: 設定するログレベル。
        log_dir: ログ出力先ディレクトリ。未指定時は OS 標準または環境変数のパスを使用する。
        filename: ログファイル名。

    Returns:
        解決されたログファイルのパス。
    """
    target_dir = log_dir if log_dir is not None else get_log_dir()
    target_dir.mkdir(parents=True, exist_ok=True)
    log_path = target_dir / filename

    # 標準出力・標準エラーへの伝搬を止め、既存のハンドラを閉じてから差し替える
    mist_logger = logging.getLogger("mist")
    mist_logger.setLevel(level)
    mist_logger.propagate = False

    for existing_handler in list(mist_logger.handlers):
        mist_logger.removeHandler(existing_handler)
        existing_handler.close()

    file_handler = RotatingFileHandler(
        log_path,
        maxBytes=2 * 1024 * 1024,
        backupCount=3,
        encoding="utf-8",
    )
    file_handler.setLevel(level)
    file_handler.setFormatter(
        logging.Formatter("%(asctime)s [%(levelname)s] %(name)s: %(message)s")
    )

    mist_logger.addHandler(file_handler)

    # brominecore（"Bromine"）のログも同じファイルハンドラへ集約し、TUI 描画の乱れを防ぐ
    bromine_logger = logging.getLogger("Bromine")
    bromine_logger.setLevel(level)
    bromine_logger.propagate = False

    for existing_handler in list(bromine_logger.handlers):
        bromine_logger.removeHandler(existing_handler)

    bromine_logger.addHandler(file_handler)

    return log_path
