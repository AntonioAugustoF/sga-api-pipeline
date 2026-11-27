import logging

from infra.logger import _running_under_pytest, get_logger


def test_that_detects_that_it_is_running_under_pytest():
    assert _running_under_pytest()


def test_no_file_handler_is_attached_under_pytest():
    """Fabricated errors from the suite must never reach the daily production log."""
    logger = get_logger("test_logger_isolation")

    assert [h for h in logger.handlers if isinstance(h, logging.FileHandler)] == []


def test_console_handler_is_still_attached():
    logger = get_logger("test_logger_console")

    # FileHandler subclasses StreamHandler, so excluding it is what makes this
    # assertion mean "console" rather than "any handler at all".
    assert any(
        isinstance(h, logging.StreamHandler) and not isinstance(h, logging.FileHandler)
        for h in logger.handlers
    )

def _fresh_logger(name: str, monkeypatch, tmp_path) -> logging.Logger:
    """A logger configured as outside pytest, writing any daily file under tmp_path."""
    from infra import logger as logger_module

    monkeypatch.setattr(logger_module, "_running_under_pytest", lambda: False)
    monkeypatch.setattr(logger_module, "LOG_DIR", str(tmp_path))
    built = get_logger(name)
    # Leave no open file handle behind for the next test.
    for handler in built.handlers:
        if isinstance(handler, logging.FileHandler):
            handler.close()
    return built


def test_log_to_file_false_drops_the_file_handler(monkeypatch, tmp_path):
    monkeypatch.setenv("LOG_TO_FILE", "false")

    logger = _fresh_logger("test_logger_container", monkeypatch, tmp_path)

    assert [h for h in logger.handlers if isinstance(h, logging.FileHandler)] == []
    assert list(tmp_path.iterdir()) == []


def test_log_to_file_defaults_to_the_daily_file(monkeypatch, tmp_path):
    monkeypatch.delenv("LOG_TO_FILE", raising=False)

    logger = _fresh_logger("test_logger_default_file", monkeypatch, tmp_path)

    assert any(isinstance(h, logging.FileHandler) for h in logger.handlers)


def test_json_format_writes_cloud_logging_severity():
    import json

    from infra.logger import _CloudLoggingFormatter

    record = logging.LogRecord("x", logging.ERROR, __file__, 1, "boom %s", ("now",), None)
    entry = json.loads(_CloudLoggingFormatter().format(record))

    assert entry == {"severity": "ERROR", "message": "boom now", "logger": "x"}
