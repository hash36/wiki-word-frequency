from __future__ import annotations

import json
import logging
from typing import Any


def log_event(logger: logging.Logger, *, level: int, event: str, **fields: Any) -> None:
    """Emit a structured JSON log line.

    We keep this dependency-free (stdlib logging) and encode fields as JSON.
    """

    payload = {"event": event, **fields}
    logger.log(level, json.dumps(payload, ensure_ascii=False, separators=(",", ":"), default=str))


def truncate(value: str, *, max_len: int = 120) -> str:
    value = str(value)
    if len(value) <= max_len:
        return value
    return value[: max_len - 1] + "…"
