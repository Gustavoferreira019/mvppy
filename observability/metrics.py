"""Pilot measurements: performance, availability and delivery time.

Metrics are JSON lines in ``logs/metricas``. They hold only numbers, camera
identifiers and case identifiers, never sources or credentials, so they can be
sent to support as they are.
"""

from datetime import date, datetime, timedelta
import json
import logging
import os
from pathlib import Path
import re
import shutil
import threading
import time

try:
    import psutil
except ImportError:  # pragma: no cover - psutil is a declared dependency
    psutil = None


LOGGER = logging.getLogger("vigilai.metrics")
METRICS_RETENTION_DAYS = 90


def directory_size(path):
    """Bytes used by the files under ``path``; unreadable entries are skipped."""
    total = 0
    for root, _directories, files in os.walk(path, onerror=lambda error: None):
        for name in files:
            try:
                total += os.stat(os.path.join(root, name), follow_symlinks=False).st_size
            except OSError:
                continue
    return total


def disk_snapshot(recordings_dir):
    """Free and total space of the recordings' disk and what the recordings use.

    Retention deletes by age only (recording/retention.py), never for lack of
    space; the pilot uses this to size the mini PC's disk.
    """
    usage = shutil.disk_usage(recordings_dir)
    return {"free_bytes": usage.free, "total_bytes": usage.total,
            "recordings_bytes": directory_size(recordings_dir)}


class MetricsLog:
    """Append-only daily JSON lines; safe to call from several threads."""

    def __init__(self, directory, retention_days=METRICS_RETENTION_DAYS, clock=None):
        self.directory = Path(directory)
        self.retention_days = max(1, int(retention_days))
        self.clock = clock or time.time
        self.lock = threading.Lock()
        self.pattern = re.compile(r"^metricas-(\d{4}-\d{2}-\d{2})\.jsonl$")
        self.failed = False
        self.cleaned_on = None

    def record(self, kind, **fields):
        now = self.clock()
        entry = {"ts": round(now, 3), "kind": str(kind), **fields}
        line = json.dumps(entry, ensure_ascii=False, separators=(",", ":"), default=str) + "\n"
        day = datetime.fromtimestamp(now).astimezone().date()
        with self.lock:
            try:
                self.directory.mkdir(parents=True, exist_ok=True)
                if self.cleaned_on != day:
                    self._cleanup(day)
                    self.cleaned_on = day
                with (self.directory / f"metricas-{day.isoformat()}.jsonl").open("a", encoding="utf-8") as stream:
                    stream.write(line)
                self.failed = False
            except OSError:
                if not self.failed:
                    LOGGER.warning("Não foi possível gravar métricas em %s", self.directory)
                self.failed = True

    def _cleanup(self, today):
        limit = today - timedelta(days=self.retention_days - 1)
        for path in self.directory.glob("metricas-*.jsonl"):
            match = self.pattern.fullmatch(path.name)
            if not match:
                continue
            try:
                expired = date.fromisoformat(match.group(1)) < limit
            except ValueError:
                continue
            if expired:
                path.unlink(missing_ok=True)


class PerformanceWindow:
    """Per-camera counters accumulated since the last ``take``."""

    def __init__(self, clock=None):
        self.clock = clock or time.monotonic
        self.started = self.clock()
        self.cameras = {}

    def _camera(self, name):
        return self.cameras.setdefault(name, {"frames": 0, "analyses": 0, "seconds": 0.0, "max": 0.0})

    def frame(self, name):
        self._camera(name)["frames"] += 1

    def analysis(self, name, seconds):
        camera = self._camera(name)
        camera["analyses"] += 1
        camera["seconds"] += seconds
        camera["max"] = max(camera["max"], seconds)

    def take(self):
        now = self.clock()
        elapsed = max(now - self.started, 1e-6)
        result = {}
        for name, camera in self.cameras.items():
            analyses = camera["analyses"]
            result[name] = {
                "frames_per_second": round(camera["frames"] / elapsed, 2),
                "analyses_per_second": round(analyses / elapsed, 2),
                "analysis_ms_avg": round(1000 * camera["seconds"] / analyses, 1) if analyses else None,
                "analysis_ms_max": round(1000 * camera["max"], 1) if analyses else None,
            }
        self.started = now
        self.cameras = {}
        return round(elapsed, 1), result


class PerformanceTracker:
    """Feeds a short window for the live status and a long one for the log."""

    def __init__(self, clock=None):
        self.live = PerformanceWindow(clock)
        self.summary = PerformanceWindow(clock)

    def frame(self, name):
        self.live.frame(name)
        self.summary.frame(name)

    def analysis(self, name, seconds):
        self.live.analysis(name, seconds)
        self.summary.analysis(name, seconds)


class ResourceMonitor:
    """CPU and memory of the core, its capture subprocesses and the computer."""

    def __init__(self):
        self.process = None
        self.children = {}
        self.cpu_count = 1
        if psutil is None:
            return
        try:
            self.process = psutil.Process()
            self.cpu_count = psutil.cpu_count() or 1
            # The first reading only starts the measurement interval.
            self.process.cpu_percent(None)
            psutil.cpu_percent(None)
        except Exception:
            self.process = None

    def snapshot(self):
        if self.process is None:
            return {"available": False}
        try:
            memory = psutil.virtual_memory()
            with self.process.oneshot():
                process_cpu = self.process.cpu_percent(None) / self.cpu_count
                process_rss = self.process.memory_info().rss
                threads = self.process.num_threads()
            children_cpu, children_rss, children = self._children()
            return {
                "available": True,
                "process_cpu_percent": round(process_cpu, 1),
                "process_memory_bytes": process_rss,
                "process_threads": threads,
                "capture_processes": children,
                "capture_cpu_percent": round(children_cpu, 1),
                "capture_memory_bytes": children_rss,
                "total_cpu_percent": round(process_cpu + children_cpu, 1),
                "total_memory_bytes": process_rss + children_rss,
                "system_cpu_percent": round(psutil.cpu_percent(None), 1),
                "system_memory_percent": round(memory.percent, 1),
                "system_memory_available_bytes": memory.available,
                "cpu_count": self.cpu_count,
            }
        except Exception:
            return {"available": False}

    def _children(self):
        """Keep one Process per child so cpu_percent measures between snapshots."""
        try:
            current = {child.pid: child for child in self.process.children(recursive=True)}
        except Exception:
            return 0.0, 0, 0
        for pid in set(self.children) - set(current):
            del self.children[pid]
        cpu = 0.0
        rss = 0
        for pid, child in current.items():
            known = self.children.get(pid)
            if known is None:
                self.children[pid] = child
                try:
                    child.cpu_percent(None)
                    rss += child.memory_info().rss
                except Exception:
                    pass
                continue
            try:
                cpu += known.cpu_percent(None) / self.cpu_count
                rss += known.memory_info().rss
            except Exception:
                self.children.pop(pid, None)
        return cpu, rss, len(current)
