"""Persist bounded incident highlights and their review metadata."""

from concurrent.futures import ThreadPoolExecutor
import json
import logging
from pathlib import Path
import re
from threading import Lock
import time

from .continuous import evidence_video_properties, render_case_video, safe_name
from .timing import missing_intervals, observed_fps
from .retention import POLICY_VERSION


LOGGER = logging.getLogger("vigilai.cases")


def bounded_clip_seconds(value):
    return min(max(int(value), 2), 60)


def parse_quiet_hours(start, end):
    """Return minute-of-day bounds, or None when notification silence is off."""
    start, end = str(start or "").strip(), str(end or "").strip()
    if not start and not end:
        return None
    if not re.fullmatch(r"(?:[01]\d|2[0-3]):[0-5]\d", start) or not re.fullmatch(
            r"(?:[01]\d|2[0-3]):[0-5]\d", end) or start == end:
        raise ValueError("Informe início e fim diferentes no formato HH:MM para o horário silencioso")
    return tuple(int(value[:2]) * 60 + int(value[3:]) for value in (start, end))


def select_evidence_windows(case, clip_seconds=30):
    """One clip centered on the exit fact that triggered the review case."""
    duration = bounded_clip_seconds(clip_seconds)
    event_at = float(case["ended_at"])
    before = duration / 2.0
    return [{"start_at": event_at - before, "end_at": event_at + (duration - before),
             "events": ["possible_incident"]}]


def available_evidence_windows(requested, camera_segments):
    """Omit empty excerpts and trim unavailable lead-in or tail frames."""
    available = []
    missing_events = []
    segments = [segment for camera in camera_segments.values() for segment in camera]
    for window in requested:
        overlaps = [
            (max(window["start_at"], segment["timestamps"][0]),
             min(window["end_at"], segment["timestamps"][-1]))
            for segment in segments
            if segment["timestamps"][0] <= window["end_at"]
            and segment["timestamps"][-1] >= window["start_at"]
        ]
        if not overlaps:
            missing_events.extend(window["events"])
            continue
        actual_start = min(start for start, _ in overlaps)
        actual_end = max(end for _, end in overlaps)
        available.append({**window, "start_at": actual_start, "end_at": actual_end,
                          "truncated_before": actual_start > window["start_at"],
                          "truncated_after": actual_end < window["end_at"]})
    return available, missing_events


class CaseManager:
    def __init__(self, output_dir, review_fps=30, notifier=None, clip_seconds=30,
                 notify_attention=False, quiet_hours=None):
        self.directory = Path(output_dir) / "cases"
        self.directory.mkdir(parents=True, exist_ok=True)
        self.pending_directory = Path(output_dir) / "pending_cases"
        self.pending_directory.mkdir(parents=True, exist_ok=True)
        self.review_fps = float(review_fps)
        self.clip_seconds = bounded_clip_seconds(clip_seconds)
        self.notifier = notifier
        self.notify_attention = bool(notify_attention)
        self.quiet_hours = quiet_hours
        self.executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="vigilai-case")
        self.lock = Lock()
        self._recover_existing()

    def _deleted(self, case_id):
        return (self.pending_directory / f"{safe_name(case_id)}.deleted").exists()

    def _notification_intent(self, case):
        if "notification_intent" in case:
            return bool(case["notification_intent"])
        if self.notifier is None:
            return False
        if case.get("severity", "review") == "attention" and not self.notify_attention:
            return False
        if self.quiet_hours:
            from datetime import datetime
            start, end = self.quiet_hours
            moment = datetime.fromtimestamp(float(case["ended_at"]))
            minute = moment.hour * 60 + moment.minute
            if (start < end and start <= minute < end) or (start > end and
                    (minute >= start or minute < end)):
                return False
        return True

    @staticmethod
    def _render_and_commit(destination, start_at, end_at, segments, fps, windows, tile_size):
        temporary = destination.with_name("evidencia.partial.mp4")
        temporary.unlink(missing_ok=True)
        render_case_video(temporary, start_at, end_at, segments, fps,
                          tile_size=tile_size, windows=windows)
        temporary.replace(destination)

    def _submit_render(self, metadata_path, metadata, segments):
        future = self.executor.submit(
            self._render_and_commit, metadata_path.with_name("evidencia.mp4"),
            metadata["evidence_start_at"], metadata["evidence_end_at"],
            segments, metadata.get("evidence_fps", self.review_fps),
            metadata.get("evidence_windows"), metadata.get("evidence_tile_size"),
        )
        future.add_done_callback(lambda completed: self._complete(metadata_path, completed))

    def _recover_existing(self):
        """Resume interrupted renders and requeue intended deliveries."""
        for metadata_path in self.directory.glob("*/caso.json"):
            try:
                metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
                case_id = metadata["case_id"]
                if self._deleted(case_id):
                    continue
                if self.notifier is not None and metadata.get("notification_intent"):
                    self.notifier.alert(metadata)
                status = metadata.get("video_status")
                video_path = metadata_path.with_name("evidencia.mp4")
                if status == "ready" and video_path.is_file():
                    if self.notifier is not None and metadata.get("notification_intent"):
                        self.notifier.evidence(metadata, video_path)
                elif status == "ready":
                    metadata["video_status"] = "failed"
                    metadata["video_error"] = "Arquivo de evidência ausente após reinício"
                    self._write_metadata(metadata_path, metadata)
                    if self.notifier is not None and metadata.get("notification_intent"):
                        self.notifier.unavailable(case_id, "O arquivo de evidência não está mais disponível.")
                elif status == "processing":
                    segments = {}
                    missing_originals = 0
                    for camera, originals in metadata.get("originals", {}).items():
                        camera_segments = []
                        for original in originals:
                            video = metadata_path.parent / original["file"]
                            sidecar = video.with_suffix(".json")
                            if video.is_file() and sidecar.is_file():
                                segment = json.loads(sidecar.read_text(encoding="utf-8"))
                                segment["video_path"] = str(video)
                                camera_segments.append(segment)
                            else:
                                missing_originals += 1
                        if camera_segments:
                            segments[camera] = camera_segments
                    if segments and not missing_originals:
                        self._submit_render(metadata_path, metadata, segments)
                    else:
                        metadata["video_status"] = "failed"
                        metadata["video_error"] = "Gravações originais incompletas após reinício"
                        self._write_metadata(metadata_path, metadata)
                        if self.notifier is not None and metadata.get("notification_intent"):
                            self.notifier.unavailable(case_id, "A evidência não pôde ser recuperada após reinício.")
                elif status in ("failed", "no_video") and self.notifier is not None and metadata.get("notification_intent"):
                    self.notifier.unavailable(case_id, "A evidência não está disponível para este caso.")
            except Exception:
                LOGGER.exception("Falha ao recuperar caso %s", metadata_path.parent.name)

    @staticmethod
    def _write_metadata(path, payload):
        temporary = path.with_suffix(".tmp")
        temporary.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        temporary.replace(path)

    def queue(self, case, clip_seconds=None):
        """Persist the event now; finish its post-event video later."""
        if self._deleted(case["case_id"]):
            return None
        case = {"retention_version": POLICY_VERSION, **case, "notification_intent": self._notification_intent(case)}
        binding = getattr(self.notifier, "chat_id", "")
        if isinstance(binding, str):
            case.setdefault("telegram_binding", binding)
        store_name = getattr(self.notifier, "store_name", "")
        if isinstance(store_name, str) and store_name and not case.get("store_name"):
            case = {**case, "store_name": store_name}
        duration = bounded_clip_seconds(self.clip_seconds if clip_seconds is None else clip_seconds)
        pending_path = self.pending_directory / f"{safe_name(case['case_id'])}.json"
        metadata_path = self.directory / safe_name(case["case_id"]) / "caso.json"
        if not pending_path.is_file() and not metadata_path.is_file():
            self._write_metadata(pending_path, {
                "case": case, "clip_seconds": duration,
                "due_at": float(case["ended_at"]) + duration / 2.0,
            })
            metadata_path.parent.mkdir(parents=True, exist_ok=True)
            self._write_metadata(metadata_path, {
                **case, "video_status": "recording", "review_video": None,
                "clip_seconds_requested": duration,
                "notification_intent": case["notification_intent"],
            })
            reasons = sorted({reason for item in case.get("items", []) for reason in item.get("reasons", [])})
            cameras = sorted({str(fact.get("camera_id")) for fact in case.get("facts", []) if fact.get("camera_id")})
            LOGGER.info("Caso %s aberto para revisão: critérios=%s câmeras=%s clipe=%ds",
                        case["case_id"], ",".join(reasons), ",".join(cameras), duration)
        if self.notifier is not None and case["notification_intent"]:
            self.notifier.alert(case)
        return pending_path

    def flush_due(self, visits, recorders, now=None):
        """Finalize cases whose post-event interval has elapsed, including after restart."""
        now = time.time() if now is None else float(now)
        completed = 0
        for pending_path in self.pending_directory.glob("*.json"):
            try:
                pending = json.loads(pending_path.read_text(encoding="utf-8"))
                if now < float(pending["due_at"]):
                    continue
                case = pending["case"]
                if self._deleted(case["case_id"]):
                    pending_path.unlink(missing_ok=True)
                    continue
                if self.notifier is not None and self._notification_intent(case):
                    self.notifier.alert(case)
                self.save(case, visits, recorders, clip_seconds=pending["clip_seconds"])
                pending_path.unlink()
                completed += 1
            except Exception:
                LOGGER.exception("Falha ao concluir caso pendente %s", pending_path.name)
        return completed

    def save(self, case, visits, recorders, clip_seconds=None):
        if self._deleted(case["case_id"]):
            return None
        case = {**case, "notification_intent": self._notification_intent(case)}
        binding = getattr(self.notifier, "chat_id", "")
        if isinstance(binding, str):
            case.setdefault("telegram_binding", binding)
        case_dir = self.directory / safe_name(case["case_id"])
        case_dir.mkdir(parents=True, exist_ok=True)
        existing_path = case_dir / "caso.json"
        if existing_path.is_file():
            existing = json.loads(existing_path.read_text(encoding="utf-8"))
            if existing.get("video_status") != "recording":
                LOGGER.info("Caso %s já existe; gravação duplicada ignorada", case["case_id"])
                return case_dir
        else:
            case.setdefault("retention_version", POLICY_VERSION)
        duration = bounded_clip_seconds(self.clip_seconds if clip_seconds is None else clip_seconds)
        windows = select_evidence_windows(case, duration)
        photo = case_dir / "retirada.jpg"
        if not photo.is_file():
            for fact in case.get("facts", []):
                recorder = recorders.get(str(fact.get("camera_id")))
                if fact.get("type") == "pickup" and recorder is not None:
                    try:
                        if recorder.capture_still(float(fact["occurred_at"]), photo):
                            break
                    except (AttributeError, OSError, ValueError):
                        LOGGER.warning("Caso %s: imagem de retirada indisponível", case["case_id"])
        originals = {}
        camera_segments = {}
        involved_cameras = {str(fact.get("camera_id")) for fact in case.get("facts", []) if fact.get("camera_id")}
        for camera_id, recorder in recorders.items():
            if involved_cameras and camera_id not in involved_cameras:
                continue
            by_path = {}
            for window in windows:
                for segment in recorder.collect(window["start_at"], window["end_at"],
                                                case_dir / "originais" / safe_name(camera_id)):
                    by_path[segment["video_path"]] = segment
            segments = sorted(by_path.values(), key=lambda segment: segment["timestamps"][0])
            if segments:
                camera_segments[camera_id] = segments
                originals[camera_id] = [
                    {
                        "file": str(Path(segment["video_path"]).relative_to(case_dir)),
                        "first_frame_at": segment["timestamps"][0],
                        "last_frame_at": segment["timestamps"][-1],
                        "frame_count": len(segment["timestamps"]),
                    }
                    for segment in segments
                ]
        requested_windows = windows
        windows, missing_events = available_evidence_windows(requested_windows, camera_segments)
        coverage_gaps = []
        for camera_id, segments in camera_segments.items():
            for window in windows:
                stamps = sorted(
                    stamp for segment in segments for stamp in segment["timestamps"]
                    if window["start_at"] <= stamp <= window["end_at"]
                )
                fps = observed_fps(stamps, self.review_fps)
                coverage_gaps.extend({"camera_id": camera_id, **gap}
                                     for gap in missing_intervals(stamps, fps))
        start_at = windows[0]["start_at"] if windows else requested_windows[0]["start_at"]
        end_at = windows[-1]["end_at"] if windows else requested_windows[-1]["end_at"]
        evidence_fps, evidence_size = (
            evidence_video_properties(camera_segments, self.review_fps, windows)
            if camera_segments else (None, None)
        )
        tracks = {}
        for actor in case["participants"]:
            visit = visits.get(actor)
            if visit is None:
                continue
            tracks[actor] = [vars(segment) for segment in visit.tracks.values()]
        metadata = {
            **case,
            "video_status": "processing" if camera_segments else "no_video",
            "review_video": "evidencia.mp4" if camera_segments else None,
            "pickup_photo": photo.name if photo.is_file() else None,
            "evidence_start_at": start_at,
            "evidence_end_at": end_at,
            "evidence_windows": windows,
            "clip_seconds_requested": duration,
            "evidence_missing_events": missing_events,
            "evidence_gaps": coverage_gaps,
            "evidence_fps": evidence_fps,
            "evidence_tile_size": evidence_size,
            "originals": originals,
            "tracks": tracks,
            "notification_intent": case["notification_intent"],
            "coverage_note": "Clipe centrado na saída observada. Lacunas de uma câmera são cortadas; com várias câmeras, as demais continuam e a fonte indisponível é indicada. Os intervalos ausentes constam em evidence_gaps. Não representa a visita completa.",
        }
        metadata_path = case_dir / "caso.json"
        self._write_metadata(metadata_path, metadata)
        if self.notifier is not None and case["notification_intent"]:
            try:
                self.notifier.alert(case)
            except Exception:
                LOGGER.exception("Não foi possível enfileirar alerta do caso %s", case["case_id"])
        if camera_segments:
            self._submit_render(metadata_path, metadata, camera_segments)
        elif self.notifier is not None and case["notification_intent"]:
            try:
                self.notifier.unavailable(case["case_id"], "Não houve vídeo disponível para montar a evidência.")
            except Exception:
                LOGGER.exception("Não foi possível enfileirar ausência de vídeo do caso %s", case["case_id"])
        LOGGER.info("Caso %s salvo em %s", case["case_id"], case_dir)
        return case_dir

    def _complete(self, metadata_path, future):
        try:
            future.result()
            status = "ready"
            error = None
        except Exception as failure:
            LOGGER.exception("Falha ao montar evidência %s", metadata_path)
            status = "failed"
            error = str(failure)
            metadata_path.with_name("evidencia.partial.mp4").unlink(missing_ok=True)
        with self.lock:
            if not metadata_path.exists():
                return
            metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
            if self._deleted(metadata["case_id"]):
                return
            metadata["video_status"] = status
            if error:
                metadata["video_error"] = error
            self._write_metadata(metadata_path, metadata)
        LOGGER.info("Caso %s: montagem do clipe=%s", metadata["case_id"], status)
        if status == "ready" and self.notifier is not None and metadata.get("notification_intent"):
            try:
                self.notifier.evidence(metadata, metadata_path.with_name("evidencia.mp4"))
            except Exception:
                LOGGER.exception("Não foi possível enfileirar evidência do caso %s", metadata["case_id"])
        elif status == "failed" and self.notifier is not None and metadata.get("notification_intent"):
            try:
                self.notifier.unavailable(metadata["case_id"], "Falha ao montar os trechos de evidência.")
            except Exception:
                LOGGER.exception("Não foi possível enfileirar falha do caso %s", metadata["case_id"])

    def close(self):
        self.executor.shutdown(wait=True)
        if self.notifier is not None:
            self.notifier.close()
