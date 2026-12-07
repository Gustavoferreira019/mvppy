from collections import deque
from datetime import datetime
import json
import logging
from pathlib import Path
import re
import time
import unicodedata

import cv2
import numpy as np

from .timing import missing_intervals, observed_fps
from .video_writer import H264Writer


LOGGER = logging.getLogger("vigilai.events")


class EventRecorder:
    """Mantém buffers e organiza incidentes e referências por área."""

    def __init__(self, output_dir="events", fps=20.0, before_seconds=10.0, after_seconds=5.0, max_event_seconds=60.0):
        self.output_dir = Path(output_dir)
        self.incidents_dir = self.output_dir / "incidents"
        self.incidents_dir.mkdir(parents=True, exist_ok=True)
        self.fps = max(float(fps), 1.0)
        self.before_seconds = max(float(before_seconds), 0.0)
        self.buffer = deque(maxlen=max(1, int(max(self.fps, 20) * self.before_seconds * 2) + 1))
        self.after_seconds = max(float(after_seconds), 0.0)
        self.max_event_seconds = max(float(max_event_seconds), self.after_seconds)
        self.writer = None
        self.active_event = None
        self.finish_at = None
        self.started_at = None
        self.incident_id = None
        self._area_directories = {}

    @staticmethod
    def _encode(frame):
        ok, encoded = cv2.imencode(".jpg", frame, [cv2.IMWRITE_JPEG_QUALITY, 95])
        if not ok:
            raise RuntimeError("Não foi possível guardar um quadro antes do evento")
        return encoded.tobytes()

    @staticmethod
    def _decode(encoded):
        frame = cv2.imdecode(np.frombuffer(encoded, dtype=np.uint8), cv2.IMREAD_COLOR)
        if frame is None:
            raise RuntimeError("Quadro anterior ao evento não pôde ser recuperado")
        return frame

    def _write_sample(self, timestamp, frame):
        self.writer.write(frame)
        self.active_event["source_timestamps"].append(timestamp)
        self.active_event["video_ended_at"] = timestamp

    def process(self, frame, events, annotated_frame=None, timestamp=None):
        now = time.time() if timestamp is None else float(timestamp)
        if self.buffer and now < self.buffer[-1][0]:
            if self.active_event is not None:
                self.active_event["interrupted_by_source_gap"] = True
                self._finish()
            self.reset_source()
        encoded_raw = self._encode(frame)
        self.buffer.append((now, encoded_raw))
        while len(self.buffer) > 1 and now - self.buffer[0][0] > self.before_seconds:
            self.buffer.popleft()
        if self.writer is None and events:
            self._start(frame, events[0], now)
            self.active_event["timeline"].extend(events[1:])
            return
        if self.writer is not None:
            if events:
                self.active_event["timeline"].extend(events)
                self.finish_at = min(
                    self.started_at + self.max_event_seconds,
                    max(self.finish_at, now + self.after_seconds),
                )
            self._write_sample(now, frame)
            if now >= self.finish_at:
                self._finish()

    def close(self):
        if self.writer is not None:
            self._finish()

    def reset_source(self):
        """Discard stale pre-event frames while preserving an active clip across a gap."""
        if self.active_event is not None:
            self.active_event["source_reconnected"] = True
        self.buffer.clear()

    def _start(self, frame, event, now):
        height, width = frame.shape[:2]
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S_%f")
        self.incident_id = f"event_{stamp}"
        incident_dir = self.incidents_dir / self.incident_id
        incident_dir.mkdir(parents=True, exist_ok=False)
        video_path = incident_dir / "original.mp4"
        metadata_path = incident_dir / "evento.json"
        source_fps = observed_fps([stamp for stamp, _ in self.buffer], self.fps)
        writer = H264Writer(video_path, source_fps, (width, height))
        if not writer.isOpened():
            raise RuntimeError(f"Não foi possível criar o vídeo do evento: {video_path}")
        self.writer = writer
        self.active_event = {
            **event,
            "timeline": [event],
            "incident_id": self.incident_id,
            "incident_dir": str(incident_dir),
            "video": str(video_path),
            "annotated_video": None,
            "metadata": str(metadata_path),
            "video_fps": source_fps,
            "video_started_at": self.buffer[0][0],
            "video_ended_at": self.buffer[0][0],
            "source_timestamps": [],
        }
        for captured_at, raw in self.buffer:
            self._write_sample(captured_at, self._decode(raw))
        self.metadata_path = metadata_path
        self.started_at = now
        self.finish_at = self.started_at + self.after_seconds
        LOGGER.info("Evento %s iniciado: câmera=%s área=%s classe=%s",
                    self.incident_id, event.get("camera_id"), event.get("zone_id"), event.get("label"))

    @staticmethod
    def _safe_segment(value, fallback):
        normalized = unicodedata.normalize("NFKD", str(value or "")).encode("ascii", "ignore").decode()
        segment = re.sub(r"[^a-zA-Z0-9]+", "-", normalized).strip("-").lower()
        return (segment or fallback)[:64]

    def _area_directory(self, zone_id, zone_name):
        """Return a stable, human-readable folder for one configured area."""
        known = self._area_directories.get(str(zone_id))
        if known is not None:
            return known
        return self.output_dir / self._safe_segment(zone_name, "area")

    def register_areas(self, zones):
        """Materialize one directory per configured area for direct browsing."""
        configured = [zone for zone in (zones or []) if isinstance(zone, dict)]
        names = [self._safe_segment(zone.get("name"), "area") for zone in configured]
        duplicate_names = {name for name in names if names.count(name) > 1}
        self._area_directories = {}
        for zone, folder_name in zip(configured, names):
            zone_id = str(zone.get("id") or "main")
            zone_name = str(zone.get("name") or "Área monitorada")
            if folder_name in duplicate_names:
                folder_name = f"{folder_name}__{self._safe_segment(zone_id, 'main')}"
            area_dir = self.output_dir / folder_name
            self._area_directories[zone_id] = area_dir
            area_dir.mkdir(parents=True, exist_ok=True)
            area_metadata = {
                "id": zone_id,
                "name": zone_name,
                "type": zone.get("type", "interest"),
                "coordinates": zone.get("coordinates", [0, 0, 1, 1]),
            }
            (area_dir / "area.json").write_text(
                json.dumps(area_metadata, ensure_ascii=False, indent=2), encoding="utf-8"
            )

    def _write_area_indexes(self):
        """Write small references for every area touched by one incident.

        Videos remain stored once in ``incidents``. Area directories contain
        searchable JSON references, avoiding duplicated MP4 files when a
        tracked person moves through multiple areas.
        """
        timeline = self.active_event.get("timeline", [])
        indexed = set()
        for event in timeline:
            zone_id = str(event.get("zone_id") or "main")
            zone_name = str(event.get("zone_name") or "Área monitorada")
            key = (zone_id, zone_name)
            if key in indexed:
                continue
            indexed.add(key)
            area_dir = self._area_directory(zone_id, zone_name)
            area_dir.mkdir(parents=True, exist_ok=True)
            reference = {
                "incident_id": self.incident_id,
                "area": {
                    "id": zone_id,
                    "name": zone_name,
                    "type": event.get("zone_type", "interest"),
                },
                "video": self.active_event["video"],
                "annotated_video": self.active_event["annotated_video"],
                "metadata": self.active_event["metadata"],
                "timeline": timeline,
            }
            (area_dir / f"{self.incident_id}.json").write_text(
                json.dumps(reference, ensure_ascii=False, indent=2), encoding="utf-8"
            )

    def _finish(self):
        from .retention import POLICY_VERSION

        incident_id = self.incident_id
        event_count = len(self.active_event.get("timeline", []))
        self.writer.release()
        times = self.active_event["source_timestamps"]
        self.active_event["source_frames"] = len(times)
        self.active_event["source_fps_observed"] = observed_fps(times, self.active_event["video_fps"])
        self.active_event["missing_intervals"] = missing_intervals(times, self.active_event["video_fps"])
        self.active_event["retention_version"] = POLICY_VERSION
        self.metadata_path.write_text(
            json.dumps(self.active_event, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        self._write_area_indexes()
        self.writer = None
        self.active_event = None
        self.finish_at = None
        self.started_at = None
        self.incident_id = None
        LOGGER.info("Evento %s concluído: detecções na linha do tempo=%d", incident_id, event_count)
