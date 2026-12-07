"""Credential-safe, dated diagnostics for packaged VIGIL.AI processes."""

from datetime import date, datetime, timedelta
import logging
from pathlib import Path
import re
import sys

from capture.redaction import RedactingFormatter, install_log_redaction


SEGMENT_LIMIT = 10 * 1024 * 1024
# The pilot lasts 30 days; keep its whole period for the final report.
FAMILY_LIMIT = 100 * 1024 * 1024
RETENTION_DAYS = 35
LOG_FORMAT = "%(asctime)s %(levelname)s [%(name)s] %(message)s"


class DatedSizeLogHandler(logging.Handler):
    """One writer per family; keep 35 days and about 110 MiB including the active segment."""

    def __init__(self, directory, family):
        super().__init__()
        self.directory = Path(directory)
        self.family = family
        self.directory.mkdir(parents=True, exist_ok=True)
        self.pattern = re.compile(rf"^{re.escape(family)}-(\d{{4}}-\d{{2}}-\d{{2}})-(\d+)\.log$")
        self.day = None
        self.segment = 0
        self.path = None
        self.stream = None
        self.failed = False
        self._cleanup()

    def _files(self):
        for path in self.directory.glob(f"{self.family}-*.log"):
            match = self.pattern.fullmatch(path.name)
            if match:
                try:
                    yield date.fromisoformat(match.group(1)), int(match.group(2)), path
                except ValueError:
                    continue

    def _cleanup(self):
        today = datetime.now().astimezone().date()
        files = sorted(self._files())
        for day, _, path in files:
            if day < today - timedelta(days=RETENTION_DAYS - 1) and path != self.path:
                path.unlink(missing_ok=True)
        files = sorted((entry for entry in self._files() if entry[2] != self.path),
                       key=lambda entry: (entry[0], entry[1]))
        total = sum(path.stat().st_size for _, _, path in files)
        if self.path is not None and self.path.exists():
            total += self.path.stat().st_size
        for _, _, path in files:
            if total <= FAMILY_LIMIT:
                break
            size = path.stat().st_size
            path.unlink(missing_ok=True)
            total -= size

    def _open_for_today(self, day):
        if self.stream is not None:
            self.stream.close()
        self.day = day
        existing = [segment for file_day, segment, _ in self._files() if file_day == day]
        self.segment = max(existing, default=0)
        self.path = self.directory / f"{self.family}-{day.isoformat()}-{self.segment:03d}.log"
        self.stream = self.path.open("a", encoding="utf-8", errors="replace")
        self._cleanup()

    def emit(self, record):
        if self.failed:
            return
        try:
            message = self.format(record) + "\n"
            day = datetime.now().astimezone().date()
            if self.day != day:
                self._open_for_today(day)
            if self.path.stat().st_size + len(message.encode("utf-8")) > SEGMENT_LIMIT:
                self.stream.close()
                self.segment += 1
                self.path = self.directory / f"{self.family}-{day.isoformat()}-{self.segment:03d}.log"
                self.stream = self.path.open("a", encoding="utf-8", errors="replace")
                self._cleanup()
            self.stream.write(message)
            self.stream.flush()
        except OSError:
            self.failed = True
            sys.stderr.write(f"Falha ao gravar logs/{self.family}; consulte o espaço e as permissões.\n")

    def close(self):
        if self.stream is not None:
            self.stream.close()
            self.stream = None
        super().close()


def configure_logging(root, process, *, persist=False):
    """Console during development; dated files only for packaged processes."""
    root_logger = logging.getLogger()
    root_logger.setLevel(logging.INFO)
    install_log_redaction()
    if not persist:
        return None
    try:
        handler = DatedSizeLogHandler(Path(root) / "logs", process)
        handler.setFormatter(RedactingFormatter(LOG_FORMAT))
        root_logger.addHandler(handler)
        return handler
    except OSError:
        root_logger.exception("Não foi possível abrir o log persistente; usando a saída do processo")
        return None
