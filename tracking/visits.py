"""Conservative cross-camera association for one temporary store visit."""

from collections import deque
from dataclasses import dataclass, field
import time
from uuid import uuid4

import numpy as np


@dataclass
class Association:
    visit_id: str
    status: str
    similarity: float | None = None
    candidates: tuple[str, ...] = ()


@dataclass
class TrackSegment:
    camera_id: str
    local_track_id: int
    first_seen: float
    last_seen: float


@dataclass
class Visit:
    visit_id: str
    first_seen: float
    last_seen: float
    descriptors: deque = field(default_factory=lambda: deque(maxlen=12))
    tracks: dict = field(default_factory=dict)
    uncertain_candidates: set = field(default_factory=set)


class VisitRegistry:
    """Links local person tracks using appearance and temporal constraints.

    A weak or tied match never joins two people. It starts a separate,
    explicitly uncertain visit for human review instead.
    """

    def __init__(
        self,
        embedder,
        min_similarity=0.75,
        min_margin=0.12,
        max_gap_seconds=90.0,
        sample_interval_seconds=2.0,
        retention_seconds=3600.0,
    ):
        self.embedder = embedder
        self.min_similarity = float(min_similarity)
        self.min_margin = float(min_margin)
        self.max_gap_seconds = float(max_gap_seconds)
        self.sample_interval_seconds = float(sample_interval_seconds)
        self.retention_seconds = float(retention_seconds)
        self.visits: dict[str, Visit] = {}
        self.local_to_visit: dict[tuple[str, int], str] = {}
        self.last_sampled: dict[tuple[str, int], float] = {}

    def reset_camera(self, camera_id):
        camera_id = str(camera_id)
        for key in [key for key in self.local_to_visit if key[0] == camera_id]:
            self.local_to_visit.pop(key, None)
            self.last_sampled.pop(key, None)

    def _expire(self, now):
        expired = {
            visit_id for visit_id, visit in self.visits.items()
            if now - visit.last_seen > self.retention_seconds
        }
        for visit_id in expired:
            self.visits.pop(visit_id, None)
        for key, visit_id in list(self.local_to_visit.items()):
            if visit_id in expired:
                self.local_to_visit.pop(key, None)
                self.last_sampled.pop(key, None)

    def _score(self, vector, visit):
        if vector is None or not visit.descriptors:
            return -1.0
        return max(float(np.dot(vector, known)) for known in visit.descriptors)

    def _record(self, visit, key, now, vector):
        visit.last_seen = max(visit.last_seen, now)
        segment = visit.tracks.get(key)
        if segment is None:
            visit.tracks[key] = TrackSegment(key[0], key[1], now, now)
        else:
            segment.last_seen = max(segment.last_seen, now)
        if vector is not None:
            visit.descriptors.append(vector)
            self.last_sampled[key] = now

    def _new_visit(self, key, now, vector, candidates=()):
        visit_id = f"V-{uuid4().hex[:12].upper()}"
        visit = Visit(visit_id, now, now)
        visit.uncertain_candidates.update(candidates)
        self.visits[visit_id] = visit
        self.local_to_visit[key] = visit_id
        self._record(visit, key, now, vector)
        return visit

    def observe(self, camera_id, detections, frame, observed_at=None):
        """Return local track -> global visit association for this frame."""
        now = time.time() if observed_at is None else float(observed_at)
        camera_id = str(camera_id)
        self._expire(now)
        people = [
            detection for detection in detections
            if detection.label.casefold() == "person" and detection.track_id is not None
        ]
        present_keys = {(camera_id, int(person.track_id)) for person in people}
        output: dict[int, Association] = {}
        pending = []

        for person in people:
            key = camera_id, int(person.track_id)
            visit_id = self.local_to_visit.get(key)
            if visit_id in self.visits:
                visit = self.visits[visit_id]
                vector = None
                if now - self.last_sampled.get(key, float("-inf")) >= self.sample_interval_seconds:
                    vector = self.embedder.extract(frame, person.box)
                self._record(visit, key, now, vector)
                status = "uncertain" if visit.uncertain_candidates else "linked"
                output[key[1]] = Association(visit_id, status)
            else:
                vector = self.embedder.extract(frame, person.box)
                scored = []
                for candidate in self.visits.values():
                    if now - candidate.last_seen > self.max_gap_seconds:
                        continue
                    if any(
                        other != key and self.local_to_visit.get(other) == candidate.visit_id
                        for other in present_keys
                    ):
                        continue
                    score = self._score(vector, candidate)
                    if score >= self.min_similarity:
                        scored.append((score, candidate.visit_id))
                scored.sort(reverse=True)
                pending.append((key, vector, scored))

        # Consider the strongest match first so two people cannot claim one
        # visit while both are visible in the same camera.
        pending.sort(key=lambda item: item[2][0][0] if item[2] else -1.0, reverse=True)
        claimed = set()
        for key, vector, scored in pending:
            available = [(score, visit_id) for score, visit_id in scored if visit_id not in claimed]
            best = available[0] if available else None
            runner_up = available[1][0] if len(available) > 1 else -1.0
            if best is not None and best[0] - runner_up >= self.min_margin:
                score, visit_id = best
                visit = self.visits[visit_id]
                self.local_to_visit[key] = visit_id
                self._record(visit, key, now, vector)
                claimed.add(visit_id)
                status = "uncertain" if visit.uncertain_candidates else "matched"
                output[key[1]] = Association(visit_id, status, score)
            else:
                candidate_ids = tuple(visit_id for _, visit_id in scored[:3])
                visit = self._new_visit(key, now, vector, candidate_ids)
                status = "uncertain" if candidate_ids else "new"
                output[key[1]] = Association(visit.visit_id, status, candidates=candidate_ids)
        return output
