"""Keep stream credentials out of diagnostics and runtime status files."""

import logging
import re


NETWORK_URL = re.compile(r"(?:rtsp|rtsps|rtmp|rtmps|https?)://[^\s\"'<>]+", re.IGNORECASE)
ENCODED_URL = re.compile(r"(?:rtsp|rtsps|rtmp|rtmps|https?)%3A%2F%2F[^\s&\"'<>]+", re.IGNORECASE)
PASSWORD_FIELD = re.compile(r"(?i)(password|senha|token)(\s*[=:]\s*)[^\s&,}\"']+")
RTMP_CHANNEL = re.compile(r"(?i)\blive/[0-9a-f]{48}\b")
IPV4_ADDRESS = re.compile(r"\b(?:\d{1,3}\.){3}\d{1,3}\b")


def redact_text(value):
    text = str(value)
    text = NETWORK_URL.sub("<fonte-de-rede>", text)
    text = ENCODED_URL.sub("<fonte-de-rede>", text)
    text = RTMP_CHANNEL.sub("live/<canal-oculto>", text)
    text = IPV4_ADDRESS.sub("<ip-oculto>", text)
    return PASSWORD_FIELD.sub(r"\1\2<oculto>", text)


class RedactingFormatter(logging.Formatter):
    def format(self, record):
        return redact_text(super().format(record))


def install_log_redaction():
    for handler in logging.getLogger().handlers:
        if not isinstance(handler.formatter, RedactingFormatter):
            original = handler.formatter
            pattern = original._style._fmt if original else "%(levelname)s:%(name)s:%(message)s"
            handler.setFormatter(RedactingFormatter(pattern))
