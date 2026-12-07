import os
import shutil
import unittest
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

from runtime_paths import DATA_DIR_ENV, load_environment_file, resolve_data_dir


class RuntimePathsTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(__file__).resolve().parent / f"_paths_{uuid4().hex[:8]}"
        self.root.mkdir()
        self.addCleanup(self._cleanup)

    def _cleanup(self):
        if not self.root.resolve().is_relative_to(Path(__file__).resolve().parent):
            raise RuntimeError("Diretório de teste fora do workspace")
        shutil.rmtree(self.root, ignore_errors=True)

    def test_without_installer_marker_data_stays_beside_the_program(self):
        with patch.dict(os.environ, {}, clear=True):
            self.assertEqual(self.root, resolve_data_dir(self.root))
            self.assertEqual(self.root, resolve_data_dir(self.root, install_root=self.root))

    def test_installed_package_uses_the_folder_chosen_by_the_installer(self):
        data = self.root / "Dados VIGIL.AI"
        (self.root / "data-dir.txt").write_text(f"{data}\r\n", encoding="utf-8-sig")
        with patch.dict(os.environ, {}, clear=True):
            self.assertEqual(data, resolve_data_dir(self.root / "core", install_root=self.root))

    def test_environment_variable_overrides_the_installer_choice(self):
        (self.root / "data-dir.txt").write_text(str(self.root / "instalado"), encoding="utf-8")
        override = self.root / "diagnostico"
        with patch.dict(os.environ, {DATA_DIR_ENV: str(override)}, clear=True):
            self.assertEqual(override, resolve_data_dir(self.root, install_root=self.root))

    def test_unreadable_marker_falls_back_to_the_default(self):
        (self.root / "data-dir.txt").write_bytes(b"\xff\xfe\x00inv\xe1lido")
        with patch.dict(os.environ, {}, clear=True):
            self.assertEqual(self.root / "core", resolve_data_dir(self.root / "core", install_root=self.root))

    def test_environment_file_applies_only_vigilai_settings_and_never_overrides(self):
        config = self.root / "config"
        config.mkdir()
        (config / "vigilai.env").write_text(
            "# comentário\n"
            "VIGILAI_HUB_URL = \"https://hub.exemplo\"\n"
            "VIGILAI_HUB_INSTALLATION_ID=store_001\n"
            "VIGILAI_HUB_INSTALLATION_KEY=existente\n"
            f"{DATA_DIR_ENV}=C:\\outro\n"
            "PATH=C:\\malicioso\n"
            "linha sem igual\n",
            encoding="utf-8-sig",
        )
        with patch.dict(os.environ, {"VIGILAI_HUB_INSTALLATION_KEY": "do-sistema"}, clear=True):
            applied = load_environment_file(self.root)
            self.assertEqual(["VIGILAI_HUB_URL", "VIGILAI_HUB_INSTALLATION_ID"], applied)
            self.assertEqual("https://hub.exemplo", os.environ["VIGILAI_HUB_URL"])
            self.assertEqual("do-sistema", os.environ["VIGILAI_HUB_INSTALLATION_KEY"])
            self.assertNotIn(DATA_DIR_ENV, os.environ)
            self.assertNotIn("PATH", os.environ)

    def test_missing_environment_file_is_not_an_error(self):
        self.assertEqual([], load_environment_file(self.root))


if __name__ == "__main__":
    unittest.main()
