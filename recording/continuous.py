"""Short-lived, reduced-size video buffer for incident highlights."""

from bisect import bisect_left
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
from threading import Lock

import cv2
import numpy as np


def safe_name(value):
    normalized = re.sub(r"[^a-zA-Z0-9_-]+", "-", str(value)).strip("-")[:48] or "camera"
    digest = hashlib.sha1(str(value).encode("utf-8")).hexdigest()[:8]
    return f"{normalized}-{digest}"


class ContinuousRecorder:
    def __init__(self, root, camera_id, fps=5, segment_seconds=10, retention_seconds=900,
                 max_size=(960, 540)):
        self.camera_id = str(camera_id)
        self.directory = Path(root) / "continuous" / safe_name(camera_id)
        self.directory.mkdir(parents=True, exist_ok=True)
        # Enforce storage ceilings even for installations with an older YAML.
        self.fps = min(max(float(fps), 1.0), 5.0)
        self.segment_seconds = min(max(float(segment_seconds), 1.0), 10.0)
        self.retention_seconds = min(max(float(retention_seconds), self.segment_seconds), 900.0)
        self.max_size = tuple(int(value) for value in max_size)
        if len(self.max_size) != 2 or min(self.max_size) < 2:
            raise ValueError("Dimensões máximas do buffer inválidas")
        self.max_size = (min(self.max_size[0], 960), min(self.max_size[1], 540))
        self.writer = None
        self.current = None
        self.last_written_at = float("-inf")
        self.segments = []
        self.lock = Lock()
        for metadata in self.directory.glob("*.json"):
            try:
                data = json.loads(metadata.read_text(encoding="utf-8"))
                video = metadata.with_suffix(".mp4")
                if video.is_file() and data.get("timestamps"):
                    data["video_path"] = str(video)
                    self.segments.append(data)
            except (OSError, ValueError, TypeError):
                continue
        self.segments.sort(key=lambda item: item["timestamps"][0])

    def _finish_segment(self):
        if self.writer is None:
            return
        self.writer.release()
        self.writer = None
        if self.current and self.current["timestamps"]:
            metadata_path = Path(self.current["video_path"]).with_suffix(".json")
            metadata_path.write_text(json.dumps(self.current, ensure_ascii=False), encoding="utf-8")
            self.segments.append(self.current)
        self.current = None

    def _start_segment(self, frame, timestamp):
        height, width = frame.shape[:2]
        stamp = datetime.fromtimestamp(timestamp, timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
        video = self.directory / f"{stamp}.mp4"
        writer = cv2.VideoWriter(str(video), cv2.VideoWriter_fourcc(*"mp4v"), self.fps, (width, height))
        if not writer.isOpened():
            raise RuntimeError(f"Não foi possível iniciar a gravação contínua: {video}")
        self.writer = writer
        self.current = {
            "camera_id": self.camera_id,
            "video_path": str(video),
            "fps": self.fps,
            "width": width,
            "height": height,
            "timestamps": [],
        }

    def append(self, frame, timestamp):
        timestamp = float(timestamp)
        with self.lock:
            if timestamp - self.last_written_at < 1.0 / self.fps:
                return
            height, width = frame.shape[:2]
            scale = min(1.0, self.max_size[0] / width, self.max_size[1] / height)
            target_width = max(2, int(width * scale) // 2 * 2)
            target_height = max(2, int(height * scale) // 2 * 2)
            if (target_width, target_height) != (width, height):
                frame = cv2.resize(frame, (target_width, target_height), interpolation=cv2.INTER_AREA)
            if self.current is not None and (
                timestamp - self.current["timestamps"][0] >= self.segment_seconds
                or frame.shape[1] != self.current["width"]
                or frame.shape[0] != self.current["height"]
            ):
                self._finish_segment()
            if self.writer is None:
                self._start_segment(frame, timestamp)
            self.writer.write(frame)
            self.current["timestamps"].append(timestamp)
            self.last_written_at = timestamp
            self._prune(timestamp)

    def _prune(self, now):
        keep = []
        for segment in self.segments:
            if segment["timestamps"][-1] >= now - self.retention_seconds:
                keep.append(segment)
                continue
            video = Path(segment["video_path"])
            video.unlink(missing_ok=True)
            video.with_suffix(".json").unlink(missing_ok=True)
        self.segments = keep

    def collect(self, start_at, end_at, destination):
        """Preserve originals in a case folder and return their metadata."""
        destination = Path(destination)
        destination.mkdir(parents=True, exist_ok=True)
        with self.lock:
            self._finish_segment()
            chosen = [
                segment for segment in self.segments
                if segment["timestamps"][0] <= end_at and segment["timestamps"][-1] >= start_at
            ]
            copied = []
            for segment in chosen:
                source = Path(segment["video_path"])
                target = destination / source.name
                if not target.exists():
                    try:
                        os.link(source, target)
                    except OSError:
                        shutil.copy2(source, target)
                preserved = {**segment, "video_path": str(target)}
                # The complete timestamps are needed to resume evidence
                # rendering after a process crash.
                target.with_suffix(".json").write_text(
                    json.dumps(preserved, ensure_ascii=False), encoding="utf-8"
                )
                copied.append(preserved)
            return copied

    def close(self):
        with self.lock:
            self._finish_segment()


class SegmentCursor:
    """Read recorded frames sequentially at requested wall-clock times."""

    def __init__(self, segments):
        self.segments = sorted(segments, key=lambda item: item["timestamps"][0])
        self.segment_index = 0
        self.frame_index = 0
        self.capture = None
        self.current_frame = None
        self.current_at = float("-inf")

    def frame_at(self, timestamp):
        while self.segment_index < len(self.segments):
            segment = self.segments[self.segment_index]
            times = segment["timestamps"]
            if self.capture is None:
                self.capture = cv2.VideoCapture(segment["video_path"])
                self.frame_index = 0
            stop = bisect_left(times, timestamp + 1e-6, lo=self.frame_index)
            while self.frame_index < stop:
                ok, frame = self.capture.read()
                if ok:
                    self.current_frame = frame
                    self.current_at = times[self.frame_index]
                self.frame_index += 1
            if timestamp <= times[-1] or self.frame_index < len(times):
                break
            self.capture.release()
            self.capture = None
            self.segment_index += 1
        if self.current_frame is None or timestamp - self.current_at > 1.0:
            return None
        return self.current_frame

    def close(self):
        if self.capture is not None:
            self.capture.release()
            self.capture = None


def render_case_video(destination, start_at, end_at, camera_segments, fps=5, tile_size=(640, 360),
                      windows=None):
    """Create a bounded grid of marked excerpts; missing footage remains black."""
    cameras = sorted(camera_segments)
    if not cameras:
        return None
    columns = 1 if len(cameras) == 1 else 2 if len(cameras) <= 4 else 3
    rows = (len(cameras) + columns - 1) // columns
    width, height = tile_size
    output = Path(destination)
    writer = cv2.VideoWriter(
        str(output), cv2.VideoWriter_fourcc(*"mp4v"), float(fps), (width * columns, height * rows)
    )
    if not writer.isOpened():
        raise RuntimeError(f"Não foi possível criar a evidência: {output}")
    cursors = {camera: SegmentCursor(camera_segments[camera]) for camera in cameras}
    try:
        spans = windows if windows is not None else [{"start_at": start_at, "end_at": end_at}]
        for span_index, span in enumerate(spans):
            if span_index:
                slate = np.zeros((height * rows, width * columns, 3), dtype=np.uint8)
                cv2.putText(slate, "CORTE - MOMENTOS SEPARADOS", (20, height * rows // 2),
                            cv2.FONT_HERSHEY_SIMPLEX, 0.7, (255, 255, 255), 2)
                for _ in range(max(1, int(fps))):
                    writer.write(slate)
            span_start = float(span["start_at"])
            span_end = float(span["end_at"])
            total = max(1, int((span_end - span_start) * fps) + 1)
            for index in range(total):
                timestamp = span_start + index / fps
                tiles = []
                for camera in cameras:
                    frame = cursors[camera].frame_at(timestamp)
                    if frame is None:
                        tile = np.zeros((height, width, 3), dtype=np.uint8)
                        cv2.putText(tile, "SEM IMAGEM", (30, height // 2), cv2.FONT_HERSHEY_SIMPLEX, 0.9, (200, 200, 200), 2)
                    else:
                        tile = cv2.resize(frame, (width, height))
                    cv2.rectangle(tile, (0, 0), (width, 34), (15, 15, 15), -1)
                    label = f"{camera}  {datetime.fromtimestamp(timestamp).strftime('%d/%m/%Y %H:%M:%S')}"
                    cv2.putText(tile, label, (10, 24), cv2.FONT_HERSHEY_SIMPLEX, 0.55, (255, 255, 255), 2)
                    tiles.append(tile)
                while len(tiles) < rows * columns:
                    tiles.append(np.zeros((height, width, 3), dtype=np.uint8))
                writer.write(cv2.vconcat([
                    cv2.hconcat(tiles[row * columns:(row + 1) * columns]) for row in range(rows)
                ]))
    finally:
        writer.release()
        for cursor in cursors.values():
            cursor.close()
    return output
