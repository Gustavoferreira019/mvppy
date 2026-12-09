"""Quando analisar cada câmera: menos vezes quando não há ninguém na imagem.

Seção 9.1 da proposta v0.4: analisar 5 quadros por segundo só faz sentido com
gente na frente da câmera. Sem pessoa há alguns segundos, a câmera passa a ser
analisada 1 vez por segundo; uma mudança na imagem (movimento) antecipa a
análise, e a primeira pessoa encontrada devolve a câmera à frequência normal.
"""

from dataclasses import dataclass

import cv2
import numpy as np


MOTION_SIZE = (96, 54)


@dataclass
class CameraSchedule:
    last_analysis: float = float("-inf")
    last_person: float | None = None
    reference: np.ndarray | None = None
    idle: bool = False


class AnalysisScheduler:
    def __init__(self, active_fps=5.0, idle_fps=1.0, idle_after_seconds=5.0, motion_wakeup=True,
                 motion_pixel_delta=25, motion_fraction=0.01):
        self.cameras: dict[str, CameraSchedule] = {}
        self.configure(active_fps, idle_fps, idle_after_seconds, motion_wakeup)
        self.motion_pixel_delta = int(motion_pixel_delta)
        self.motion_fraction = float(motion_fraction)

    def configure(self, active_fps=5.0, idle_fps=1.0, idle_after_seconds=5.0, motion_wakeup=True):
        self.active_interval = 1.0 / max(float(active_fps), 1.0)
        # idle_fps igual ou maior que active_fps desliga a redução.
        self.idle_interval = max(self.active_interval, 1.0 / max(float(idle_fps), 0.1))
        self.idle_after_seconds = max(0.0, float(idle_after_seconds))
        self.motion_wakeup = bool(motion_wakeup)

    def reset(self, camera_id):
        self.cameras.pop(str(camera_id), None)

    @staticmethod
    def _small(frame):
        gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY) if frame.ndim == 3 else frame
        return cv2.resize(gray, MOTION_SIZE, interpolation=cv2.INTER_AREA)

    def _moved(self, state, frame):
        if state.reference is None:
            return True
        delta = cv2.absdiff(self._small(frame), state.reference)
        return float(np.count_nonzero(delta > self.motion_pixel_delta)) / delta.size >= self.motion_fraction

    def is_idle(self, camera_id):
        state = self.cameras.get(str(camera_id))
        return bool(state and state.idle)

    def due(self, camera_id, now, frame):
        """True when this camera should be analysed on this frame."""
        state = self.cameras.setdefault(str(camera_id), CameraSchedule())
        if state.last_person is None:
            # Uma câmera nova ou reconectada começa na frequência normal.
            state.last_person = now
        state.idle = (self.idle_interval > self.active_interval
                      and now - state.last_person > self.idle_after_seconds)
        elapsed = now - state.last_analysis
        if elapsed >= (self.idle_interval if state.idle else self.active_interval):
            return True
        return (state.idle and self.motion_wakeup and elapsed >= self.active_interval
                and self._moved(state, frame))

    def analyzed(self, camera_id, now, frame, person_seen):
        state = self.cameras.setdefault(str(camera_id), CameraSchedule())
        state.last_analysis = now
        if person_seen or state.last_person is None:
            state.last_person = now
        if person_seen:
            state.idle = False
        if self.motion_wakeup and self.idle_interval > self.active_interval:
            state.reference = self._small(frame)
