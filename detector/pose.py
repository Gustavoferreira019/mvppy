"""Estimativa de pose: encontra pessoas e os pontos do corpo (punhos, ombros...).

Roda junto com o detector de objetos (detector.detector). As pessoas, com os
pontos do corpo, vêm daqui; o detector procura só objetos e pode rodar com
menos frequência. Usa o mesmo motor do detector (OpenVINO INT8 por padrão).
"""

import numpy as np

from detector.detector import load_yolo


# Índices dos pontos do corpo no formato COCO usado pelo yolov8n-pose.
LEFT_WRIST = 9
RIGHT_WRIST = 10


class PoseEstimator:
    def __init__(self, model_path, confidence=0.5, imgsz=640, backend=None):
        self.model, self.backend = load_yolo(model_path, imgsz, "pose", "Pose", backend)
        self.confidence = float(confidence)
        self.imgsz = int(imgsz)

    def estimate(self, frame):
        """Return (rows, keypoints): rows x1, y1, x2, y2, conf, class; keypoints (N, 17, 3)."""
        result = self.model.predict(frame, conf=self.confidence, imgsz=self.imgsz, verbose=False)[0]
        boxes = result.boxes
        rows = boxes.cpu().numpy().data if boxes is not None else np.empty((0, 6), dtype=np.float32)
        points = getattr(result, "keypoints", None)
        keypoints = (points.data.cpu().numpy() if points is not None and points.data is not None
                     else np.empty((0, 17, 3), dtype=np.float32))
        if len(keypoints) != len(rows):
            keypoints = np.zeros((len(rows), 17, 3), dtype=np.float32)
        return rows, keypoints
