import glob
import json
import logging
import os
import sys
import time
from datetime import date

LOG_RETENTION_DAYS = 30
LOG_DIR = "logs"


def _prune_old_logs(log_dir: str) -> None:
    """Deletes daily log files older than LOG_RETENTION_DAYS."""
    cutoff = time.time() - LOG_RETENTION_DAYS * 86400
    for path in glob.glob(os.path.join(log_dir, "pipeline_*.log")):
        if os.path.getmtime(path) < cutoff:
            os.remove(path)


def _running_under_pytest() -> bool:
    """True when the process was started by pytest.
    
    Detected via sys.modules rather than PYTEST_CURRENT_TEST because most
    get_logger calls happen at import time, during collection, when that
    environment variable has not been set yet.
    """
    return "pytest" in sys.modules


_FALSE_VALUES = frozenset({"false", "0", "no", "off"})


def _env_flag(name: str, default: bool) -> bool:
    """Reads a boolean environment variable; anything but an explicit false is true."""
    value = os.getenv(name)
    if value is None or not value.strip():
        return default
    return value.strip().lower() not in _FALSE_VALUES


def _file_logging_enabled() -> bool:
    """False when LOG_TO_FILE says so.

    In a container stdout is the log — Cloud Run ships it to Cloud Logging — and
    the filesystem is ephemeral, so a daily file there is written and thrown away
    with the instance. Defaults to true so a local run keeps its daily file.
    """
    return _env_flag("LOG_TO_FILE", default=True)


class _CloudLoggingFormatter(logging.Formatter):
    """One JSON object per line, in the shape Cloud Logging parses.

    Without it Cloud Logging cannot tell an ERROR from an INFO line, and a
    log-based alert or a severity filter has nothing to match on.
    """

    def format(self, record: logging.LogRecord) -> str:
        entry = {
            "severity": record.levelname,
            "message": record.getMessage(),
            "logger": record.name,
        }
        if record.exc_info:
            entry["message"] += "\n" + self.formatException(record.exc_info)
        return json.dumps(entry, ensure_ascii=False)


def get_logger(name: str) -> logging.Logger:
    """Returns a configured logger that writes to console and to a daily log file.

    Uses one file per calendar day (append-only, never renamed) instead of an
    in-place rotating file: Windows refuses to rename a log file another process
    still has open — which TimedRotatingFileHandler's rollover-via-rename hit on
    every write when each run lived in its own subprocess.

    LOG_TO_FILE=false drops the file handler (containers); LOG_FORMAT=json
    writes the console as structured lines to stdout for Cloud Logging.
    """

    logger = logging.getLogger(name)

    if logger.handlers:
        return logger

    logger.setLevel(logging.INFO)

    formatter = logging.Formatter(
        fmt="%(asctime)s | %(levelname)s | %(name)s | %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S"
    )

    if os.getenv("LOG_FORMAT", "").strip().lower() == "json":
        console_handler = logging.StreamHandler(sys.stdout)
        console_handler.setFormatter(_CloudLoggingFormatter())
        # Importing dbt attaches a plain handler to the root logger, so every
        # line would also reach Cloud Logging a second time, unstructured, on
        # stderr — where it reads as an error.
        logger.propagate = False
    else:
        console_handler = logging.StreamHandler()
        console_handler.setFormatter(formatter)
    logger.addHandler(console_handler)

    # The suite exercises failure paths on purpose, so its ERROR lines used to land
    # in the same daily file used to diagnose real incidents. Ruling out fabricated
    # errors already cost time twice while investigating a run that had none.
    # Returning early also keeps _prune_old_logs from deleting production logs
    # merely because a module was imported by a test.
    if _running_under_pytest() or not _file_logging_enabled():
        return logger

    # File handler: one file per day, opened in append mode. Multiple processes
    # can safely append to the same file concurrently — only rename/rollover
    # requires exclusive access on Windows.
    os.makedirs(LOG_DIR, exist_ok=True)
    _prune_old_logs(LOG_DIR)
    log_path = os.path.join(LOG_DIR, f"pipeline_{date.today():%Y-%m-%d}.log")
    file_handler = logging.FileHandler(log_path, encoding="utf-8")
    file_handler.setFormatter(formatter)
    logger.addHandler(file_handler)

    return logger
