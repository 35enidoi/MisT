import logging
from pathlib import Path

from mist.logging_config import LOG_DIR_ENV, configure_logging, get_log_dir


def test_get_log_dir_respects_env_override(monkeypatch, tmp_path: Path) -> None:
    custom_dir = tmp_path / "custom_logs"
    monkeypatch.setenv(LOG_DIR_ENV, str(custom_dir))
    assert get_log_dir() == custom_dir


def test_configure_logging_writes_to_file_without_propagating(tmp_path: Path) -> None:
    log_path = configure_logging(level=logging.DEBUG, log_dir=tmp_path)
    assert log_path == tmp_path / "mist.log"

    logger = logging.getLogger("mist.test_probe")
    logger.info("hello mist logger")

    package_logger = logging.getLogger("mist")
    assert package_logger.propagate is False
    for handler in package_logger.handlers:
        handler.flush()

    content = log_path.read_text(encoding="utf-8")
    assert "hello mist logger" in content
