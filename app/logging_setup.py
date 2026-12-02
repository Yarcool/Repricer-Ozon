"""Logging: stdout (+ optional rotating file) with secret masking on every record."""

from __future__ import annotations

import logging
import logging.handlers
import re
import sys

_HEADER_RE = re.compile(
    r"(?i)((?:api-key|client-id|authorization|x-api-key)[\"']?\s*[:=]\s*[\"']?)([^\s\"',}]+)"
)


def mask(text: str, secrets: list[str]) -> str:
    for s in secrets:
        if s and len(s) >= 4:
            text = text.replace(s, s[:2] + "***")
    return _HEADER_RE.sub(lambda m: m.group(1) + "***", text)


class SecretMaskingFilter(logging.Filter):
    def __init__(self, secrets: list[str]):
        super().__init__()
        self.secrets = sorted({s for s in secrets if s}, key=len, reverse=True)

    def filter(self, record: logging.LogRecord) -> bool:
        msg = record.getMessage()
        record.msg = mask(msg, self.secrets)
        record.args = None
        if record.exc_info:
            record.exc_text = mask(logging.Formatter().formatException(record.exc_info), self.secrets)
            record.exc_info = None
        return True


def setup_logging(level: str = "INFO", secrets: list[str] | None = None, log_file: str = "") -> None:
    fmt = logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s")
    flt = SecretMaskingFilter(secrets or [])
    handlers: list[logging.Handler] = [logging.StreamHandler(sys.stdout)]
    if log_file:
        handlers.append(
            logging.handlers.RotatingFileHandler(
                log_file, maxBytes=10_000_000, backupCount=5, encoding="utf-8"
            )
        )
    root = logging.getLogger()
    root.handlers.clear()
    root.setLevel(level)
    for h in handlers:
        h.setFormatter(fmt)
        h.addFilter(flt)
        root.addHandler(h)
    logging.getLogger("httpx").setLevel(logging.WARNING)
