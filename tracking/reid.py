"""Person descriptors from Intel's retail re-identification model."""

from pathlib import Path

import cv2
import numpy as np


class PersonEmbedder:
    """Extract a normalized appearance vector from a whole-person crop."""

    def __init__(self, model_path):
        import openvino as ov

        path = Path(model_path)
        if not path.is_file() or not path.with_suffix(".bin").is_file():
            raise FileNotFoundError(f"Modelo de reidentificação incompleto: {path}")
        self.model = ov.Core().compile_model(str(path), "CPU")
        if list(self.model.input(0).shape) != [1, 3, 256, 128]:
            raise ValueError("Formato de entrada inesperado no modelo de reidentificação")
        if list(self.model.output(0).shape) != [1, 256]:
            raise ValueError("Formato de saída inesperado no modelo de reidentificação")

    def extract(self, frame, box):
        height, width = frame.shape[:2]
        x1, y1, x2, y2 = box
        left = max(0, min(width, int(x1)))
        top = max(0, min(height, int(y1)))
        right = max(0, min(width, int(x2)))
        bottom = max(0, min(height, int(y2)))
        if right - left < 24 or bottom - top < 48:
            return None
        crop = cv2.resize(frame[top:bottom, left:right], (128, 256))
        # Intel's model expects BGR pixels in NCHW layout.
        tensor = np.ascontiguousarray(crop.transpose(2, 0, 1)[None], dtype=np.float32)
        vector = np.asarray(self.model([tensor])[self.model.output(0)]).reshape(-1)
        norm = float(np.linalg.norm(vector))
        if vector.size != 256 or not np.isfinite(vector).all() or norm <= 1e-8:
            return None
        return vector / norm
