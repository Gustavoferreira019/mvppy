import contextlib
import io
import os
import shutil
import sys
import unittest
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

from scripts.build_release import (BuildError, BuildLog, annotation, format_duration,
                                   numeric_version, parser)


class BuildReleaseTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(__file__).resolve().parent / f"_build_{uuid4().hex[:8]}"
        self.root.mkdir()
        self.addCleanup(shutil.rmtree, self.root, True)

    def test_windows_version_comes_from_the_build_name(self):
        self.assertEqual("0.4.0.0", numeric_version("alpha-0.4.0"))
        self.assertEqual("0.4.1.0", numeric_version("alpha-0.4.1-teste2"))
        self.assertEqual("0.0.0.0", numeric_version("piloto"))

    def test_build_options(self):
        args = parser().parse_args(["--name", "alpha-0.4.0", "--skip-tests", "--verbose"])
        self.assertEqual("alpha-0.4.0", args.name)
        self.assertTrue(args.skip_tests)
        self.assertTrue(args.verbose)
        defaults = parser().parse_args(["--name", "alpha-0.4.0"])
        self.assertFalse(defaults.skip_tests or defaults.verbose)
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            parser().parse_args(["--name", "versão inválida"])

    def test_helpers(self):
        self.assertEqual("42 s", format_duration(41.6))
        self.assertEqual("3 min 05 s", format_duration(185))
        self.assertEqual("100%25 falhou%0Alinha 2", annotation("100% falhou\nlinha 2"))

    def test_github_actions_streams_output_in_collapsible_groups(self):
        output = io.StringIO()
        with patch.dict(os.environ, {"GITHUB_ACTIONS": "true"}, clear=True), contextlib.redirect_stdout(output):
            log = BuildLog(self.root / "build.log", verbose=False)
            log.step(1, 2, "Ferramenta")
            log.run([sys.executable, "-c", "print('linha da ferramenta')"], failure="falhou")
            log.end_step()
            log.close()
        printed = output.getvalue()
        self.assertIn("::group::[1/2] Ferramenta", printed)
        self.assertIn("linha da ferramenta", printed)
        self.assertIn("::endgroup::", printed)
        self.assertIn("linha da ferramenta", (self.root / "build.log").read_text(encoding="utf-8"))

    def test_failure_keeps_the_last_lines_and_the_full_log(self):
        output = io.StringIO()
        with patch.dict(os.environ, {}, clear=True), contextlib.redirect_stdout(output):
            log = BuildLog(self.root / "build.log", verbose=False)
            with self.assertRaises(BuildError) as raised:
                log.run([sys.executable, "-c", "print('detalhe do erro'); raise SystemExit(3)"],
                        failure="Ferramenta falhou")
            log.close()
        self.assertIn("código 3", str(raised.exception))
        self.assertIn("detalhe do erro", raised.exception.details)
        self.assertNotIn("detalhe do erro", output.getvalue())
        self.assertIn("detalhe do erro", (self.root / "build.log").read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
