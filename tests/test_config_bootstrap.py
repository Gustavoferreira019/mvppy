from pathlib import Path
import unittest
from uuid import uuid4

from config import load_config


class ConfigBootstrapTests(unittest.TestCase):
    def test_new_installation_starts_empty_and_keeps_saved_settings(self):
        directory = Path(__file__).resolve().parent / f"_config_{uuid4().hex}"
        directory.mkdir()
        try:
            template = directory / "config.template.yaml"
            target = directory / "config.yaml"
            template.write_text("capture:\n  cameras: []\n", encoding="utf-8")
            self.assertEqual([], load_config(str(target))["capture"]["cameras"])
            target.write_text("capture:\n  cameras:\n    - name: Cam\n", encoding="utf-8")
            self.assertEqual("Cam", load_config(str(target))["capture"]["cameras"][0]["name"])
        finally:
            tests_root = Path(__file__).resolve().parent
            if not directory.resolve().is_relative_to(tests_root):
                raise RuntimeError("Diretório de teste fora do workspace")
            for child in directory.iterdir():
                child.unlink()
            directory.rmdir()


if __name__ == "__main__":
    unittest.main()
