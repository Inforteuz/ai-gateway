"""Keep query values out of Uvicorn's HTTP and WebSocket access logs."""
from __future__ import annotations

import logging


class _WithoutQuery(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        args = record.args
        if not isinstance(args, tuple):
            return True
        # Uvicorn's WebSocket access lines are emitted on its error logger.
        if record.name == "uvicorn.access" and record.msg == '%s - "%s %s HTTP/%s" %d':
            index = 2
        elif record.name == "uvicorn.error" and isinstance(record.msg, str) and record.msg.startswith(
            '%s - "WebSocket %s" '
        ):
            index = 1
        else:
            return True
        if len(args) > index and isinstance(args[index], str) and "?" in args[index]:
            record.args = (*args[:index], args[index].split("?", 1)[0], *args[index + 1:])
        return True


_without_query = _WithoutQuery()


def configure() -> None:
    for name in ("uvicorn.access", "uvicorn.error"):
        logging.getLogger(name).addFilter(_without_query)
