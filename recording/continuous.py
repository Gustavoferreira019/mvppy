"""Short-lived video buffer at the resolution received from each camera."""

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

from .timing import missing_intervals, observed_fps
from .video_writer import H264Writer


def safe_name(value):
    normalized = re.sub(r"[^a-zA-Z0-9_-]+", "-", str(value)).strip("-")[:48] or "camera"
    digest = hashlib.sha1(str(value).encode("utf-8")).hexdigest()[:8]
    return f"{normalized}-{digest}"


class ContinuousRecorder:
    def __init__(self, root, camera_id, fps=30, segment_seconds=10, retention_seconds=900):
        self.camera_id = str(camera_id)
        self.directory = Path(root) / "continuous" / safe_name(camera_id)
        self.directory.mkdir(parents=True, exist_ok=True)
        self.fps = min(max(float(fps), 1.0), 30.0)
        self.segment_seconds = min(max(float(segment_seconds), 1.0), 10.0)
        self.retention_seconds = min(max(float(retention_seconds), self.segment_seconds), 900.0)
        self.writer = None
        self.current = None
        self.last_written_at = float("-inf")
        self.pending = []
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
        if self.pending:
            self._start_segment()
        if self.writer is None:
            return
        self.writer.release()
        self.writer = None
        if self.current and self.current["timestamps"]:
            self.current["source_fps_observed"] = observed_fps(
                self.current["timestamps"], self.current["fps"]
            )
            self.current["missing_intervals"] = missing_intervals(
                self.current["timestamps"], self.current["fps"]
            )
            metadata_path = Path(self.current["video_path"]).with_suffix(".json")
            metadata_path.write_text(json.dumps(self.current, ensure_ascii=False), encoding="utf-8")
            self.segments.append(self.current)
        self.current = None

    def _start_segment(self):
        timestamp, frame = self.pending[0]
        fps = observed_fps([stamp for stamp, _ in self.pending], self.fps)
        height, width = frame.shape[:2]
        stamp = datetime.fromtimestamp(timestamp, timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
        video = self.directory / f"{stamp}.mp4"
        writer = H264Writer(video, fps, (width, height))
        if not writer.isOpened():
            raise RuntimeError(f"Não foi possível iniciar a gravação contínua: {video}")
        self.writer = writer
        self.current = {
            "camera_id": self.camera_id,
            "video_path": str(video),
            "fps": fps,
            "width": width,
            "height": height,
            "timestamps": [],
        }
        for captured_at, pending_frame in self.pending:
            self._write_frame(pending_frame, captured_at)
        self.pending.clear()

    def _write_frame(self, frame, timestamp):
        self.writer.write(frame)
        self.current["timestamps"].append(timestamp)

    def append(self, frame, timestamp):
        timestamp = float(timestamp)
        with self.lock:
            first_at = (self.current["timestamps"][0] if self.current is not None
                        else self.pending[0][0] if self.pending else None)
            first_frame = self.pending[0][1] if self.pending else None
            shape_changed = (frame.shape[1] != self.current["width"] or frame.shape[0] != self.current["height"]
                             if self.current is not None else first_frame is not None and frame.shape != first_frame.shape)
            if first_at is not None and (
                timestamp - first_at >= self.segment_seconds
                or shape_changed
                or timestamp - self.last_written_at > 1.0
                or timestamp < self.last_written_at
            ):
                self._finish_segment()
            if self.writer is None:
                self.pending.append((timestamp, frame.copy()))
                if timestamp - self.pending[0][0] >= 0.75 or len(self.pending) >= 30:
                    self._start_segment()
            else:
                self._write_frame(frame, timestamp)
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

    def capture_still(self, timestamp, destination):
        """Save the frame nearest the observed event while it is still in the buffer."""
        with self.lock:
            self._finish_segment()
            candidates = [segment for segment in self.segments
                          if segment["timestamps"][0] - 0.5 <= timestamp <= segment["timestamps"][-1] + 0.5]
            if not candidates:
                return False
            _, nearest, segment = min(
                ((abs(stamp - timestamp), stamp, candidate)
                 for candidate in candidates for stamp in candidate["timestamps"]),
                key=lambda entry: entry[0],
            )
            if abs(nearest - timestamp) > 0.5:
                return False
            cursor = SegmentCursor([segment])
            try:
                frame = cursor.frame_at(nearest)
                if frame is None:
                    return False
                frame = fit_without_upscaling(frame, 1280, 720)
                temporary = Path(destination).with_suffix(".partial.jpg")
                try:
                    if not cv2.imwrite(str(temporary), frame, [cv2.IMWRITE_JPEG_QUALITY, 85]):
                        return False
                    temporary.replace(destination)
                    return True
                except cv2.error:
                    return False
                finally:
                    temporary.unlink(missing_ok=True)
            finally:
                cursor.close()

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
        fps = self.segments[self.segment_index]["fps"] if self.segment_index < len(self.segments) else 20.0
        if self.current_frame is None or timestamp - self.current_at > max(0.1, 1.5 / max(float(fps), 1.0)):
            return None
        return self.current_frame

    def close(self):
        if self.capture is not None:
            self.capture.release()
            self.capture = None


def evidence_video_properties(camera_segments, max_fps=30, windows=None):
    """Choose output dimensions and cadence from frames in the evidence window."""
    spans = None if windows is None else [
        (float(window["start_at"]), float(window["end_at"])) for window in windows
    ]

    def visible(timestamp):
        return spans is None or any(start <= timestamp <= end for start, end in spans)

    camera_rates = []
    sizes = []
    for segments in camera_segments.values():
        relevant = [
            segment for segment in segments
            if any(visible(stamp) for stamp in segment["timestamps"])
        ]
        if not relevant:
            continue
        timestamps = sorted(
            stamp for segment in relevant for stamp in segment["timestamps"]
            if visible(stamp)
        )
        fallback = float(relevant[0]["fps"])
        camera_rates.append(observed_fps(timestamps, fallback))
        sizes.extend((int(segment["width"]), int(segment["height"])) for segment in relevant)
    if not sizes:
        raise ValueError("Nenhum quadro disponivel para a evidencia")
    fps = min(max(float(max_fps), 1.0), max(camera_rates))
    if len(camera_segments) == 1:
        width = min(size[0] for size in sizes)
        height = min(size[1] for size in sizes)
    else:
        width = max(size[0] for size in sizes)
        height = max(size[1] for size in sizes)
    return fps, (max(2, width // 2 * 2), max(2, height // 2 * 2))


def fit_without_upscaling(frame, width, height):
    """Place a source frame in its tile without inventing image detail."""
    source_height, source_width = frame.shape[:2]
    if (source_width, source_height) == (width, height):
        return frame
    scale = min(1.0, width / source_width, height / source_height)
    if scale < 1.0:
        frame = cv2.resize(frame, (max(1, int(source_width * scale)),
                                   max(1, int(source_height * scale))), interpolation=cv2.INTER_AREA)
    output = np.zeros((height, width, 3), dtype=np.uint8)
    y = (height - frame.shape[0]) // 2
    x = (width - frame.shape[1]) // 2
    output[y:y + frame.shape[0], x:x + frame.shape[1]] = frame
    return output


def render_case_video(destination, start_at, end_at, camera_segments, fps=None, tile_size=None,
                      windows=None):
    """Create a grid at the quality actually available in the source segments."""
    cameras = sorted(camera_segments)
    if not cameras:
        return None
    source_fps, source_size = evidence_video_properties(camera_segments, windows=windows)
    fps = source_fps if fps is None else float(fps)
    tile_size = source_size if tile_size is None else tile_size
    columns = 1 if len(cameras) == 1 else 2 if len(cameras) <= 4 else 3
    rows = (len(cameras) + columns - 1) // columns
    width, height = tile_size
    output = Path(destination)
    writer = H264Writer(output, float(fps), (width * columns, height * rows))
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
                missing_single_camera = False
                for camera in cameras:
                    frame = cursors[camera].frame_at(timestamp)
                    if frame is None:
                        if len(cameras) == 1:
                            missing_single_camera = True
                            break
                        tile = np.zeros((height, width, 3), dtype=np.uint8)
                        cv2.putText(tile, "SEM IMAGEM", (30, height // 2), cv2.FONT_HERSHEY_SIMPLEX, 0.9, (200, 200, 200), 2)
                    else:
                        tile = fit_without_upscaling(frame, width, height)
                    cv2.rectangle(tile, (0, 0), (width, 34), (15, 15, 15), -1)
                    label = f"{camera}  {datetime.fromtimestamp(timestamp).strftime('%d/%m/%Y %H:%M:%S')}"
                    cv2.putText(tile, label, (10, 24), cv2.FONT_HERSHEY_SIMPLEX, 0.55, (255, 255, 255), 2)
                    tiles.append(tile)
                if missing_single_camera:
                    continue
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
