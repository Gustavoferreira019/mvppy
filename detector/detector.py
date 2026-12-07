from dataclasses import dataclass
import logging
import os
from pathlib import Path

import numpy as np
import yaml

# Ultralytics tries to pip-install missing packages by default. On a client
# computer that must never happen; a missing engine falls back to PyTorch.
os.environ.setdefault("YOLO_AUTOINSTALL", "false")
from ultralytics import YOLO  # noqa: E402
from ultralytics.engine.results import Boxes
from ultralytics.trackers.byte_tracker import BYTETracker
from ultralytics.utils import IterableSimpleNamespace


@dataclass
class Detection:
    track_id: int | None
    box: tuple          # x1, y1, x2, y2
    conf: float
    label: str
    class_id: int


# Compatibilidade com integrações antigas que importavam Person.
Person = Detection

LOGGER = logging.getLogger("vigilai.detector")
BACKEND_ENV = "VIGILAI_DETECTOR_BACKEND"
BACKENDS = ("openvino", "pytorch")
DEFAULT_BACKEND = "openvino"


def openvino_model_dir(model_path):
    """Pasta gerada pela exportação do Ultralytics ao lado do .pt."""
    path = Path(model_path)
    return path if path.name.endswith("_openvino_model") else path.with_name(f"{path.stem}_openvino_model")


def resolve_model_source(model_path, imgsz=640, backend=None):
    """Choose the inference engine; return (path, backend, reason for a fallback).

    OpenVINO runs the same weights converted for Intel CPUs, so the detections
    feed the same rules. It is the default because it was about twice as fast
    on a small CPU; PyTorch stays available and is the automatic fallback.
    """
    requested = str(backend or os.environ.get(BACKEND_ENV) or DEFAULT_BACKEND).strip().casefold()
    if requested not in BACKENDS:
        reason = f"motor desconhecido {requested!r} em {BACKEND_ENV}; usando {DEFAULT_BACKEND}"
        LOGGER.warning("Detector: %s", reason)
        requested = DEFAULT_BACKEND
    path = Path(model_path)
    pytorch_path = path.with_name(path.name.removesuffix("_openvino_model") + ".pt")         if path.name.endswith("_openvino_model") else path
    if requested == "pytorch":
        return str(pytorch_path), "pytorch", None
    directory = openvino_model_dir(path)
    metadata_path = directory / "metadata.yaml"
    if not metadata_path.is_file() or not any(directory.glob("*.xml")):
        return str(pytorch_path), "pytorch", f"modelo OpenVINO ausente em {directory.name}"
    try:
        metadata = yaml.safe_load(metadata_path.read_text(encoding="utf-8")) or {}
    except (OSError, yaml.YAMLError):
        return str(pytorch_path), "pytorch", "metadados do modelo OpenVINO ilegíveis"
    exported = metadata.get("imgsz") or []
    if exported and list(exported) != [int(imgsz), int(imgsz)]:
        # The exported network has a fixed input size; a different imgsz in the
        # configuration would silently change accuracy.
        return str(pytorch_path), "pytorch", (
            f"modelo OpenVINO exportado para {exported[0]} px e configuração pede {imgsz} px")
    return str(directory), "openvino", None


class Detector:
    def __init__(self, model_path: str, confidence: float, imgsz: int = 640, classes=None, backend=None):
        source, self.backend, reason = resolve_model_source(model_path, imgsz, backend)
        if self.backend == "openvino":
            try:
                self.model = YOLO(source, task="detect")
            except Exception:
                LOGGER.exception("Detector: falha ao carregar o modelo OpenVINO; usando PyTorch")
                source, self.backend, reason = resolve_model_source(model_path, imgsz, "pytorch")
                reason = "falha ao carregar o modelo OpenVINO"
        if self.backend == "pytorch":
            self.model = YOLO(source)
        if reason:
            LOGGER.warning("Detector: usando PyTorch (%s)", reason)
        LOGGER.info("Detector: motor %s, modelo %s", "OpenVINO" if self.backend == "openvino" else "PyTorch",
                    Path(source).name)
        self.model_source = source
        self.confidence = confidence
        self.imgsz = imgsz
        self.class_names = {
            int(class_id): str(name)
            for class_id, name in self.model.names.items()
        } if isinstance(self.model.names, dict) else {
            class_id: str(name) for class_id, name in enumerate(self.model.names)
        }
        # Compartilha os pesos do detector, mas isola o estado de cada camera.
        # Valores padrao do ByteTrack na versao fixada em requirements.txt.
        # Mantidos aqui para nao depender de um YAML externo no executavel.
        self._tracker_config = {
            "track_high_thresh": 0.25,
            "track_low_thresh": 0.1,
            "new_track_thresh": 0.25,
            "track_buffer": 30,
            "match_thresh": 0.8,
            "fuse_score": True,
        }
        self._trackers = {}
        self.configure_classes(classes)

    def reset_camera(self, camera_id):
        """Descarta rastros quando uma fonte e removida ou reconectada."""
        self._trackers.pop(str(camera_id), None)

    def configure_classes(self, classes=None):
        """Configura as classes que entram na inferência.

        Sem uma lista, o comportamento permanece compatível com a primeira
        versão e considera apenas pessoas. Uma lista vazia libera todas as
        classes disponíveis no modelo.
        """
        if classes is None:
            classes = ["person"]
        elif isinstance(classes, str):
            classes = [classes]
        if not classes:
            self.class_ids = None
            return

        aliases = {
            "human": "person",
            "people": "person",
            "pessoa": "person",
            "pessoas": "person",
        }
        available = {
            label.casefold(): class_id
            for class_id, label in self.class_names.items()
        }
        selected = []
        for value in classes:
            name = aliases.get(str(value).strip().casefold(), str(value).strip().casefold())
            if name in available:
                selected.append(available[name])
        if not selected:
            raise ValueError("Nenhuma classe configurada existe no modelo de detecção.")
        self.class_ids = sorted(set(selected))

    def detect(self, frame, camera_id="default") -> list[Detection]:
        result = self.model.predict(
            frame,
            conf=self.confidence,
            imgsz=self.imgsz,
            classes=self.class_ids,
            verbose=False,
        )[0]
        key = str(camera_id)
        camera_trackers = self._trackers.setdefault(key, {})
        boxes = result.boxes
        raw = (
            boxes.cpu().numpy().data
            if boxes is not None else np.empty((0, 6), dtype=np.float32)
        )
        present_classes = {int(value) for value in raw[:, 5]} if len(raw) else set()
        detections = []
        # ByteTrack matches by position. Keep one tracker per class so a
        # passing bottle cannot inherit a person's identity (or vice versa).
        for class_id in present_classes | set(camera_trackers):
            if class_id not in camera_trackers:
                args = IterableSimpleNamespace(**self._tracker_config)
                camera_trackers[class_id] = BYTETracker(args=args)
            selected = raw[raw[:, 5] == class_id] if len(raw) else raw
            class_boxes = Boxes(selected, frame.shape[:2])
            tracks = camera_trackers[class_id].update(class_boxes, frame)
            for row in tracks:
                detections.append(Detection(
                    track_id=class_id * 1_000_000 + int(row[4]),
                    box=tuple(float(value) for value in row[:4]),
                    conf=float(row[5]),
                    label=self.class_names.get(class_id, str(class_id)),
                    class_id=class_id,
                ))
        return detections
