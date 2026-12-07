import os
from pathlib import Path
import shutil
import unittest
from unittest.mock import MagicMock, patch
from uuid import uuid4

from detector import detector as module
from scripts import benchmark_detector


class BackendSelectionTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(__file__).parent / f"_detector_{uuid4().hex}"
        self.root.mkdir()
        self.addCleanup(shutil.rmtree, self.root, ignore_errors=True)
        self.model = self.root / "yolov8n.pt"
        self.model.write_bytes(b"pesos")
        self.env = patch.dict(os.environ, {}, clear=False)
        self.env.start()
        self.addCleanup(self.env.stop)
        os.environ.pop(module.BACKEND_ENV, None)

    def export(self, imgsz=(640, 640)):
        directory = self.root / "yolov8n_openvino_model"
        directory.mkdir()
        (directory / "yolov8n.xml").write_text("<net/>", encoding="utf-8")
        (directory / "metadata.yaml").write_text(f"imgsz: [{imgsz[0]}, {imgsz[1]}]\n", encoding="utf-8")
        return directory

    def test_openvino_is_the_default_when_the_exported_model_exists(self):
        directory = self.export()
        self.assertEqual((str(directory), "openvino", None), module.resolve_model_source(self.model, 640))

    def test_missing_export_falls_back_to_pytorch_with_a_reason(self):
        source, backend, reason = module.resolve_model_source(self.model, 640)
        self.assertEqual((str(self.model), "pytorch"), (source, backend))
        self.assertIn("ausente", reason)

    def test_environment_selects_pytorch(self):
        self.export()
        os.environ[module.BACKEND_ENV] = "PyTorch"
        self.assertEqual((str(self.model), "pytorch", None), module.resolve_model_source(self.model, 640))

    def test_unknown_engine_warns_and_uses_the_default(self):
        directory = self.export()
        os.environ[module.BACKEND_ENV] = "gpu-magica"
        with self.assertLogs("vigilai.detector", "WARNING"):
            self.assertEqual("openvino", module.resolve_model_source(self.model, 640)[1])
        self.assertTrue(directory.is_dir())

    def test_different_input_size_keeps_pytorch(self):
        self.export((640, 640))
        source, backend, reason = module.resolve_model_source(self.model, 1280)
        self.assertEqual("pytorch", backend)
        self.assertIn("1280", reason)

    def test_configured_openvino_folder_is_accepted_and_maps_back_to_pt(self):
        directory = self.export()
        self.assertEqual("openvino", module.resolve_model_source(directory, 640)[1])
        self.assertEqual(str(self.model), module.resolve_model_source(directory, 640, "pytorch")[0])

    def test_detector_falls_back_when_openvino_fails_to_load(self):
        self.export()
        fake = MagicMock(names={0: "person"})
        calls = []

        def build(source, **kwargs):
            calls.append((source, kwargs))
            if kwargs.get("task") == "detect":
                raise RuntimeError("runtime ausente")
            return fake

        with patch.object(module, "YOLO", side_effect=build), self.assertLogs("vigilai.detector", "WARNING"):
            detector = module.Detector(str(self.model), 0.5, 640, ["person"])
        self.assertEqual("pytorch", detector.backend)
        self.assertEqual(str(self.model), calls[-1][0])


class BenchmarkTests(unittest.TestCase):
    def test_load_factor_and_verdict(self):
        self.assertEqual(0.69, benchmark_detector.load_factor(34.5, 4, 5))
        results = {"pytorch": {"available": True, "median_ms": 60.0},
                   "openvino": {"available": True, "median_ms": 30.0}}
        text = benchmark_detector.verdict(results, 4, 5)
        self.assertIn("OpenVINO foi 2.0x mais rápido", text)
        self.assertIn("dentro da meta", text)
        slow = {"pytorch": {"available": True, "median_ms": 70.0, "p95_ms": 80.0},
                "openvino": {"available": False, "reason": "ausente"}}
        text = benchmark_detector.verdict(slow, 4, 5)
        self.assertIn("não dá conta", text)
        self.assertIn("PyTorch", benchmark_detector.format_report({
            "cpu": "x", "cpus_used": 4, "frames": 1, "source": "s", "imgsz": 640, "cameras": 4, "fps": 5,
            "results": slow, "verdict": text}))

    def test_pytorch_winner_recommends_the_environment_variable(self):
        results = {"pytorch": {"available": True, "median_ms": 20.0},
                   "openvino": {"available": True, "median_ms": 40.0}}
        self.assertIn("VIGILAI_DETECTOR_BACKEND=pytorch", benchmark_detector.verdict(results, 1, 5))


if __name__ == "__main__":
    unittest.main()
