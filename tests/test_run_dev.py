from contextlib import redirect_stdout
import io
from types import SimpleNamespace
import unittest

from scripts.run_dev import forward_output


class RunDevTests(unittest.TestCase):
    def test_child_output_is_visible_labeled_and_redacted(self):
        stream = io.StringIO("Falha em rtsp://admin:segredo@camera.local/live\n")
        output = io.StringIO()
        with redirect_stdout(output):
            forward_output(SimpleNamespace(stdout=stream), "CONFIG")
        self.assertIn("[CONFIG] Falha em <fonte-de-rede>", output.getvalue())
        self.assertNotIn("segredo", output.getvalue())


if __name__ == "__main__":
    unittest.main()
