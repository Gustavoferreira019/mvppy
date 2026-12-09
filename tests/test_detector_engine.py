import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from detector import detector as detector_module


def make_int8(folder: Path, stem="yolov8n", imgsz=640):
    directory = folder / f"{stem}_int8_openvino_model"
    directory.mkdir(parents=True)
    (directory / f"{stem}.xml").write_text("<net/>", encoding="utf-8")
    (directory / "metadata.yaml").write_text(f"imgsz:\n- {imgsz}\n- {imgsz}\n", encoding="utf-8")
    return directory


class RecordingYOLO:
    """Stands in for ultralytics.YOLO and records the order of calls."""

    def __init__(self, source, task=None):
        self.source, self.task, self.calls = source, task, []

    @property
    def names(self):
        self.calls.append(("names",))
        return {0: "person"}

    def predict(self, *args, **kwargs):
        self.calls.append(("predict", kwargs.get("device")))
        return [None]


class ResolveTests(unittest.TestCase):
    def setUp(self):
        self.folder = Path(tempfile.mkdtemp())
        self.model = self.folder / "yolov8n.pt"
        env = patch.dict(os.environ, {}, clear=False)
        env.start()
        self.addCleanup(env.stop)
        os.environ.pop(detector_module.BACKEND_ENV, None)

    def test_int8_is_default_when_present(self):
        directory = make_int8(self.folder)
        self.assertEqual((str(directory), "openvino", None), detector_module.resolve_model_source(self.model))

    def test_missing_int8_falls_back_to_pytorch(self):
        source, backend, reason = detector_module.resolve_model_source(self.model)
        self.assertEqual((str(self.model), "pytorch"), (source, backend))
        self.assertIn("ausente", reason)

    def test_other_imgsz_falls_back_to_pytorch(self):
        make_int8(self.folder, imgsz=480)
        _, backend, reason = detector_module.resolve_model_source(self.model, imgsz=640)
        self.assertEqual("pytorch", backend)
        self.assertIn("480", reason)

    def test_env_forces_pytorch(self):
        make_int8(self.folder)
        with patch.dict(os.environ, {detector_module.BACKEND_ENV: "pytorch"}):
            self.assertEqual((str(self.model), "pytorch", None), detector_module.resolve_model_source(self.model))

    def test_unknown_env_uses_default(self):
        directory = make_int8(self.folder)
        with patch.dict(os.environ, {detector_module.BACKEND_ENV: "tensorrt"}), \
                self.assertLogs("vigilai.detector", "WARNING"):
            self.assertEqual(str(directory), detector_module.resolve_model_source(self.model)[0])


class LoadTests(unittest.TestCase):
    def setUp(self):
        self.folder = Path(tempfile.mkdtemp())
        self.model = self.folder / "yolov8n.pt"
        make_int8(self.folder)
        os.environ.pop(detector_module.BACKEND_ENV, None)

    def test_openvino_runs_on_cpu_and_predicts_before_names(self):
        with patch.object(detector_module, "YOLO", RecordingYOLO), self.assertLogs("vigilai.detector", "INFO"):
            model, backend = detector_module.load_yolo(self.model, 640, "detect")
        self.assertEqual("openvino", backend)
        model.names
        model.predict("frame", conf=0.5)
        calls = model._model.calls
        # The first call is a predict on the CPU, before .names (see OpenVINOModel).
        self.assertEqual(("predict", detector_module.OPENVINO_DEVICE), calls[0])
        self.assertEqual([("predict", detector_module.OPENVINO_DEVICE)] * 2,
                         [call for call in calls if call[0] == "predict"])

    def test_load_failure_falls_back_to_pytorch(self):
        created = []

        def fake_yolo(source, task=None):
            if str(source).endswith("_int8_openvino_model"):
                raise RuntimeError("modelo corrompido")
            created.append(source)
            return RecordingYOLO(source, task)

        with patch.object(detector_module, "YOLO", fake_yolo), self.assertLogs("vigilai.detector", "INFO") as logs:
            model, backend = detector_module.load_yolo(self.model, 640, "detect")
        self.assertEqual("pytorch", backend)
        self.assertEqual([str(self.model)], created)
        self.assertTrue(any("falha ao carregar o modelo INT8" in line for line in logs.output))

    def test_pytorch_model_gets_no_device(self):
        with patch.dict(os.environ, {detector_module.BACKEND_ENV: "pytorch"}), \
                patch.object(detector_module, "YOLO", RecordingYOLO), self.assertLogs("vigilai.detector", "INFO"):
            model, backend = detector_module.load_yolo(self.model, 640, "detect")
        self.assertEqual("pytorch", backend)
        self.assertIsInstance(model, RecordingYOLO)
        self.assertEqual([], model.calls)


if __name__ == "__main__":
    unittest.main()
