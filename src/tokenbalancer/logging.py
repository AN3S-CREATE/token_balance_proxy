import logging
import re

import structlog

_SENSITIVE_KEY_PATTERN = re.compile(r"(key|token|secret|authorization|password)", re.IGNORECASE)
_REDACTED = "***redacted***"


def _redact_sensitive_fields(_logger, _method_name, event_dict):
    """Never let anything shaped like a credential reach the log sink.

    Only redacts string values — booleans/counts like `backend_key_configured`
    are metadata about a credential, not the credential itself, and are safe
    (and useful) to log as-is.
    """
    for field_name, value in list(event_dict.items()):
        if isinstance(value, str) and _SENSITIVE_KEY_PATTERN.search(field_name):
            event_dict[field_name] = _REDACTED
    return event_dict


def configure_logging(log_level: str = "INFO") -> None:
    logging.basicConfig(format="%(message)s", level=log_level)

    structlog.configure(
        processors=[
            structlog.contextvars.merge_contextvars,
            structlog.processors.add_log_level,
            structlog.processors.TimeStamper(fmt="iso"),
            _redact_sensitive_fields,
            structlog.processors.StackInfoRenderer(),
            structlog.processors.format_exc_info,
            structlog.processors.JSONRenderer(),
        ],
        wrapper_class=structlog.make_filtering_bound_logger(logging.getLevelName(log_level)),
        context_class=dict,
        logger_factory=structlog.PrintLoggerFactory(),
        cache_logger_on_first_use=True,
    )


def get_logger(name: str | None = None):
    return structlog.get_logger(name)
