from dataclasses import dataclass
import logging
import os
from pathlib import Path

import numpy as np
import yaml

# Ultralytics tries to pip-install missing packages by default. On a client
# computer that must never happen.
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
    # Pontos do corpo (x, y, confiança) no formato COCO, quando a pessoa veio
    # do modelo de pose; None para objetos e para o detector sem pose.
    keypoints: tuple | None = None


# Compatibilidade com integrações antigas que importavam Person.
Person = Detection

LOGGER = logging.getLogger("vigilai.detector")
BACKEND_ENV = "VIGILAI_DETECTOR_BACKEND"
BACKENDS = ("openvino", "pytorch")
DEFAULT_BACKEND = "openvino"
# Ultralytics device string that keeps OpenVINO on the CPU.
OPENVINO_DEVICE = "intel:cpu"


def int8_model_dir(model_path):
    """Folder of the INT8 OpenVINO model generated next to the .pt (scripts/exportar_openvino.py)."""
    path = Path(model_path)
    return path.with_name(f"{path.stem}_int8_openvino_model")


def resolve_model_source(model_path, imgsz=640, backend=None):
    """Choose the engine; return (path, backend, reason for falling back to PyTorch).

    The default is the INT8 (quantized) OpenVINO model on the CPU: in the full
    core it analyzed about twice as fast as PyTorch, with 4 or 12 logical
    CPUs, and the hand-in-bag test on 182 videos lost no theft. The FP32
    OpenVINO model gave no gain on the CPU and is not used.
    """
    requested = str(backend or os.environ.get(BACKEND_ENV) or DEFAULT_BACKEND).strip().casefold()
    if requested not in BACKENDS:
        LOGGER.warning("Detector: motor desconhecido %r em %s; usando %s", requested, BACKEND_ENV, DEFAULT_BACKEND)
        requested = DEFAULT_BACKEND
    if requested == "pytorch":
        return str(model_path), "pytorch", None
    directory = int8_model_dir(model_path)
    metadata_path = directory / "metadata.yaml"
    if not metadata_path.is_file() or not any(directory.glob("*.xml")):
        return str(model_path), "pytorch", f"modelo INT8 ausente em {directory.name}"
    try:
        metadata = yaml.safe_load(metadata_path.read_text(encoding="utf-8")) or {}
    except (OSError, yaml.YAMLError):
        return str(model_path), "pytorch", "metadados do modelo INT8 ilegíveis"
    exported = metadata.get("imgsz") or []
    if exported and list(exported) != [int(imgsz), int(imgsz)]:
        # The exported network has a fixed input size.
        return str(model_path), "pytorch", (
            f"modelo INT8 exportado para {exported[0]} px e configuração pede {imgsz} px")
    return str(directory), "openvino", None


class OpenVINOModel:
    """A YOLO OpenVINO model that always runs on the CPU.

    Two Ultralytics behaviours made OpenVINO slow in the core (Alpha 0.4.1):
    - without a device, it compiles for AUTO, which moves inference to an
      integrated GPU; fed a few frames per second the GPU idles between
      calls and some inferences took over 1 s;
    - reading .names before the first predict builds an extra copy of the
      model on AUTO, which slowed every inference by about 20 ms on 4 CPUs.
    A first predict on the CPU, before anything else, avoids both.
    """

    def __init__(self, model, imgsz=640):
        model.predict(np.zeros((int(imgsz), int(imgsz), 3), dtype=np.uint8), imgsz=int(imgsz),
                      device=OPENVINO_DEVICE, verbose=False)
        self._model = model

    @property
    def names(self):
        return self._model.names

    def predict(self, *args, **kwargs):
        kwargs["device"] = OPENVINO_DEVICE
        return self._model.predict(*args, **kwargs)


def load_yolo(model_path, imgsz=640, task="detect", name="Detector", backend=None):
    """Load a YOLO model on the chosen engine; return (model, backend)."""
    source, chosen, reason = resolve_model_source(model_path, imgsz, backend)
    model = None
    if chosen == "openvino":
        try:
            model = OpenVINOModel(YOLO(source, task=task), imgsz)
        except Exception:
            LOGGER.exception("%s: falha ao carregar o modelo INT8; usando PyTorch", name)
            source, chosen, reason = str(model_path), "pytorch", "falha ao carregar o modelo INT8"
    if chosen == "pytorch":
        model = YOLO(str(source), task=task)
    if reason:
        LOGGER.warning("%s: usando PyTorch (%s)", name, reason)
    LOGGER.info("%s: motor %s, modelo %s", name, "OpenVINO INT8 na CPU" if chosen == "openvino" else "PyTorch",
                Path(source).name)
    return model, chosen


class Detector:
    def __init__(self, model_path: str, confidence: float, imgsz: int = 640, classes=None, backend=None):
        self.model, self.backend = load_yolo(model_path, imgsz, "detect", "Detector", backend)
        self.confidence = confidence
        # Confiança mínima por classe abaixo da geral (ex.: mochila e bolsa para
        # a regra de mão na bolsa). Essas detecções extras saem com conf menor
        # que self.confidence; use visible() para as demais regras.
        self.class_confidence = {}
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
        self._last_objects = {}
        self._last_raw_objects = {}
        self.configure_classes(classes)

    def reset_camera(self, camera_id):
        """Descarta rastros quando uma fonte e removida ou reconectada."""
        self._trackers.pop(str(camera_id), None)
        self._last_objects.pop(str(camera_id), None)
        self._last_raw_objects.pop(str(camera_id), None)

    def last_raw_objects(self, camera_id):
        """Objects from the latest detector run, before tracking (track_id None).

        The tracker only returns a new object after it is seen in two runs in
        a row; a bag that shows up briefly during a gesture would be missed.
        """
        return list(self._last_raw_objects.get(str(camera_id), []))

    @property
    def person_class_id(self):
        return next((class_id for class_id, label in self.class_names.items() if label == "person"), 0)

    def configure_class_confidence(self, overrides=None):
        """Set per-class minimum confidences, by class name, below the general one."""
        names = {label.casefold(): class_id for class_id, label in self.class_names.items()}
        self.class_confidence = {
            names[str(label).casefold()]: float(value)
            for label, value in (overrides or {}).items() if str(label).casefold() in names
        }

    def visible(self, detections):
        """Detections at or above the general confidence (what the other rules see)."""
        return [item for item in detections
                if item.conf >= self.confidence or item.class_id not in self.class_confidence]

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

    def _predict(self, frame, class_ids):
        thresholds = [self.class_confidence[class_id] for class_id in self.class_confidence
                      if class_ids is None or class_id in class_ids]
        result = self.model.predict(
            frame,
            conf=min([self.confidence, *thresholds]),
            imgsz=self.imgsz,
            classes=class_ids,
            verbose=False,
        )[0]
        boxes = result.boxes
        raw = boxes.cpu().numpy().data if boxes is not None else np.empty((0, 6), dtype=np.float32)
        if len(raw) and self.class_confidence:
            minimum = np.array([self.class_confidence.get(int(class_id), self.confidence)
                                for class_id in raw[:, 5]], dtype=np.float32)
            raw = raw[raw[:, 4] >= minimum]
        return raw

    def _track(self, frame, camera_trackers, class_id, rows, keypoints=None):
        if class_id not in camera_trackers:
            args = IterableSimpleNamespace(**self._tracker_config)
            camera_trackers[class_id] = BYTETracker(args=args)
        tracks = camera_trackers[class_id].update(Boxes(rows, frame.shape[:2]), frame)
        detections = []
        for row in tracks:
            index = int(row[7]) if len(row) > 7 else -1
            points = None
            if keypoints is not None and 0 <= index < len(keypoints):
                points = tuple(tuple(float(value) for value in point) for point in keypoints[index])
            detections.append(Detection(
                track_id=class_id * 1_000_000 + int(row[4]),
                box=tuple(float(value) for value in row[:4]),
                conf=float(row[5]),
                label=self.class_names.get(class_id, str(class_id)),
                class_id=class_id,
                keypoints=points,
            ))
        return detections

    def _track_classes(self, frame, camera_trackers, raw, skip=()):
        present_classes = {int(value) for value in raw[:, 5]} if len(raw) else set()
        detections = []
        # ByteTrack matches by position. Keep one tracker per class so a
        # passing bottle cannot inherit a person's identity (or vice versa).
        for class_id in (present_classes | set(camera_trackers)) - set(skip):
            selected = raw[raw[:, 5] == class_id] if len(raw) else raw
            detections.extend(self._track(frame, camera_trackers, class_id, selected))
        return detections

    def detect(self, frame, camera_id="default", people=None, run_objects=True) -> list[Detection]:
        """Detect and track people and objects in one camera.

        ``people`` comes from the pose model as (rows, keypoints): rows are
        x1, y1, x2, y2, conf, class. In that mode the people (with their body
        points) come from the pose, the detector looks only for objects, and
        with ``run_objects=False`` the last objects of the camera are reused,
        so the detector can run less often than the pose.
        """
        key = str(camera_id)
        camera_trackers = self._trackers.setdefault(key, {})
        if people is None:
            return self._track_classes(frame, camera_trackers, self._predict(frame, self.class_ids))

        person_id = self.person_class_id
        rows, keypoints = people
        rows = np.asarray(rows, dtype=np.float32).reshape(-1, 6)
        if len(rows):
            rows = rows.copy()
            rows[:, 5] = person_id
        detections = self._track(frame, camera_trackers, person_id, rows, keypoints)
        if run_objects:
            object_ids = None if self.class_ids is None else [c for c in self.class_ids if c != person_id]
            if object_ids == []:
                raw = np.empty((0, 6), dtype=np.float32)
            else:
                raw = self._predict(frame, object_ids)
                raw = raw[raw[:, 5] != person_id] if len(raw) else raw
            self._last_objects[key] = self._track_classes(frame, camera_trackers, raw, skip=(person_id,))
            self._last_raw_objects[key] = [Detection(
                track_id=None, box=tuple(float(value) for value in row[:4]), conf=float(row[4]),
                label=self.class_names.get(int(row[5]), str(int(row[5]))), class_id=int(row[5]),
            ) for row in raw]
        return detections + list(self._last_objects.get(key, []))
