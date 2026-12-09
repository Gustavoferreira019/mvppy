import unittest

from scripts import benchmark_detector


class BenchmarkTests(unittest.TestCase):
    def test_load_factor_and_pilot_load(self):
        self.assertEqual(1.2, benchmark_detector.load_factor(60.0, 4, 5))
        item = {"median_ms": 60.0, "p95_ms": 62.0, "pose_median_ms": 64.0}
        self.assertEqual(1.88, benchmark_detector.pilot_load(item, 4, 5, 2.5))

    def test_verdict_levels(self):
        self.assertIn("dentro da meta", benchmark_detector.verdict({"median_ms": 30.0, "p95_ms": 31.0}, 4, 5))
        self.assertIn("cabe, mas acima", benchmark_detector.verdict({"median_ms": 45.0, "p95_ms": 46.0}, 4, 5))
        text = benchmark_detector.verdict({"median_ms": 60.0, "p95_ms": 62.0, "pose_median_ms": 64.0}, 4, 5, 2.5)
        self.assertIn("não dá conta", text)
        self.assertIn("mão na bolsa", text)
        self.assertIn("cerca de 1.5 câmera(s)", text)

    def test_report_with_and_without_pose(self):
        base = {"cpu": "x", "cpus_used": 4, "frames": 1, "source": "s", "imgsz": 640, "cameras": 4, "fps": 5,
                "object_fps": 2.5}
        without = benchmark_detector.format_report({**base, "results": [
            {"backend": "openvino", "median_ms": 60.0, "p95_ms": 62.0, "verdict": "v"}]})
        self.assertNotIn("Pose:", without)
        self.assertIn("== OpenVINO INT8 na CPU", without)
        with_pose = benchmark_detector.format_report({**base, "results": [{
            "backend": "pytorch", "median_ms": 60.0, "p95_ms": 62.0, "pose_median_ms": 64.0, "pose_p95_ms": 66.0,
            "verdict": "v"}]})
        self.assertIn("Pose:     mediana 64.0 ms", with_pose)
        self.assertNotIn("mais rápido", with_pose)

    def test_comparison(self):
        int8 = {"backend": "openvino", "median_ms": 30.0}
        torch = {"backend": "pytorch", "median_ms": 60.0}
        self.assertIn("OpenVINO INT8 foi 2.0x mais rápido", benchmark_detector.comparison([int8, torch]))
        self.assertIn("VIGILAI_DETECTOR_BACKEND=pytorch",
                      benchmark_detector.comparison([{**int8, "median_ms": 90.0}, torch]))
        self.assertEqual("", benchmark_detector.comparison([torch]))


if __name__ == "__main__":
    unittest.main()
