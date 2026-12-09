from datetime import date, datetime
import json
from pathlib import Path
import shutil
import unittest
from unittest.mock import patch
from uuid import uuid4

from scripts import relatorio_piloto as report


def at(day, hour, minute=0):
    return datetime(2027, 1, day, hour, minute).timestamp()


class PilotReportTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(__file__).parent / f"_relatorio_{uuid4().hex}"
        self.addCleanup(shutil.rmtree, self.root, ignore_errors=True)
        (self.root / "logs" / "metricas").mkdir(parents=True)
        self.cases = self.root / "events" / "clips" / "cases"
        self.cases.mkdir(parents=True)

    def metrics(self, *records):
        path = self.root / "logs" / "metricas" / "metricas-2027-01-01.jsonl"
        with path.open("a", encoding="utf-8") as stream:
            for record in records:
                stream.write(json.dumps(record) + "\n")

    def case(self, case_id, ended_at, severity="review", decision=None, reviewed_at=None):
        directory = self.cases / case_id
        directory.mkdir()
        (directory / "caso.json").write_text(json.dumps(
            {"case_id": case_id, "ended_at": ended_at, "severity": severity}), encoding="utf-8")
        if decision:
            moment = datetime.fromtimestamp(reviewed_at).astimezone().isoformat(timespec="seconds")
            (directory / "revisao.json").write_text(json.dumps(
                {"decision": decision, "reviewed_at": moment,
                 "history": [{"decision": decision, "at": moment}]}), encoding="utf-8")

    def build(self, now, hours="08:00-18:00", last_day=2):
        return report.build_report(self.root, date(2027, 1, 1), date(2027, 1, last_day),
                                   report.parse_hours(hours), now=now)

    def test_availability_counts_only_business_hours_and_core_downtime(self):
        self.metrics(
            {"ts": at(1, 0), "kind": "core_started", "cameras": ["Entrada"]},
            # 1 h sem imagem fora do horário (madrugada): não conta.
            {"ts": at(1, 3), "kind": "camera_outage", "camera": "Entrada", "since": at(1, 2), "until": at(1, 3)},
            # 30 min sem imagem no horário: conta.
            {"ts": at(1, 10, 30), "kind": "camera_outage", "camera": "Entrada",
             "since": at(1, 10), "until": at(1, 10, 30)},
            # Queda abrupta: último registro às 12:00, volta às 13:00 (1 h parado).
            {"ts": at(1, 12), "kind": "performance", "resources": {}},
            {"ts": at(1, 13), "kind": "core_started", "cameras": ["Entrada"]},
            {"ts": at(2, 18), "kind": "core_stopped"},
        )
        result = self.build(now=at(3, 12))
        expected = 2 * 10 * 3600
        core = result["availability"]["core"]
        self.assertEqual(expected, core["expected_seconds"])
        self.assertEqual(3600, core["down_seconds"])
        camera = result["availability"]["cameras"]["Entrada"]
        self.assertEqual(5400, camera["down_seconds"])
        self.assertAlmostEqual(1 - 5400 / expected, camera["availability"])

    def test_camera_added_later_is_measured_from_registration(self):
        self.metrics(
            {"ts": at(1, 0), "kind": "core_started", "cameras": ["Entrada"]},
            {"ts": at(2, 0), "kind": "cameras", "cameras": ["Entrada", "Totem"]},
            {"ts": at(2, 18), "kind": "core_stopped"},
        )
        cameras = self.build(now=at(3, 12))["availability"]["cameras"]
        self.assertEqual(20 * 3600, cameras["Entrada"]["expected_seconds"])
        self.assertEqual(10 * 3600, cameras["Totem"]["expected_seconds"])
        self.assertEqual(1.0, cameras["Totem"]["availability"])

    def test_open_outage_and_running_core_count_until_now(self):
        self.metrics(
            {"ts": at(1, 8), "kind": "core_started", "cameras": ["Entrada"]},
            {"ts": at(1, 9), "kind": "camera_outage", "camera_id": "cam-1", "camera": "Entrada",
             "since": at(1, 8, 30), "until": at(1, 8, 40)},
            {"ts": at(1, 11, 55), "kind": "performance", "resources": {}},
        )
        (self.root / "state").mkdir()
        (self.root / "state" / "camera_health.json").write_text(
            json.dumps({"cam-1": {"id": "H-1", "since": at(1, 11), "alerted": True}}), encoding="utf-8")
        result = self.build(now=at(1, 12), last_day=1)
        self.assertEqual(0, result["availability"]["core"]["down_seconds"])
        self.assertEqual(600 + 3600, result["availability"]["cameras"]["Entrada"]["down_seconds"])

    def test_cases_false_alarms_and_review_within_48_hours(self):
        self.case("C-000000000001", at(1, 10), decision="false_alarm", reviewed_at=at(1, 11))
        self.case("C-000000000002", at(1, 11), decision="paid", reviewed_at=at(4, 11))
        self.case("C-000000000003", at(2, 10), decision="not_paid", reviewed_at=at(2, 12))
        self.case("C-000000000004", at(2, 11))
        self.case("C-000000000005", at(2, 12), severity="attention", decision="false_alarm", reviewed_at=at(2, 13))
        self.case("C-000000000006", at(5, 12))  # fora do período
        cases = self.build(now=at(5, 12))["cases"]
        self.assertEqual((5, 4, 1), (cases["total"], cases["review"], cases["attention"]))
        self.assertEqual({"not_paid": 1, "paid": 1, "false_alarm": 2, "uncertain": 0, "pending": 1},
                         cases["decisions"])
        self.assertEqual(2, cases["review_false_alarms"])
        self.assertAlmostEqual(1.0, cases["review_false_alarms_per_day"])
        self.assertEqual((4, 2), (cases["review_due_48h"], cases["review_on_time_48h"]))
        self.assertAlmostEqual(0.5, cases["reviewed_48h_rate"])

    def test_cases_still_inside_48_hours_are_not_judged_yet(self):
        self.case("C-000000000001", at(2, 10))
        cases = self.build(now=at(2, 12))["cases"]
        self.assertEqual(0, cases["review_due_48h"])
        self.assertIsNone(cases["reviewed_48h_rate"])

    def test_delivery_and_cpu_summaries(self):
        self.metrics(
            {"ts": at(1, 10), "kind": "delivery", "message": "alert", "seconds": 4.0},
            {"ts": at(1, 10, 1), "kind": "delivery", "message": "evidence", "seconds": 60.0},
            {"ts": at(1, 11), "kind": "delivery", "message": "evidence", "seconds": 180.0},
            {"ts": at(1, 12), "kind": "performance",
             "resources": {"system_cpu_percent_avg": 40.0, "total_cpu_percent_avg": 25.0}},
            {"ts": at(1, 12, 5), "kind": "performance",
             "resources": {"system_cpu_percent_avg": 80.0, "total_cpu_percent_avg": 55.0}},
        )
        result = self.build(now=at(3, 0))
        evidence = result["delivery"]["evidence"]
        self.assertEqual((2, 120.0, 180.0, 1), (evidence["count"], evidence["average"],
                                                 evidence["maximum"], evidence["over_target"]))
        self.assertEqual(1, result["delivery"]["alert"]["count"])
        self.assertEqual((60.0, 80.0, 1), (result["cpu"]["system_average"],
                                           result["cpu"]["system_highest_5min"],
                                           result["cpu"]["windows_over_target"]))
        text = report.format_report(result)
        self.assertIn("META NÃO ATINGIDA", text)
        self.assertIn("Clipe: 2 entregue(s)", text)

    def test_disk_summary(self):
        gb = 1024 ** 3
        self.metrics(
            {"ts": at(1, 10), "kind": "disk", "free_bytes": 100 * gb, "total_bytes": 250 * gb, "recordings_bytes": 2 * gb},
            {"ts": at(1, 11), "kind": "disk", "free_bytes": 30 * gb, "total_bytes": 250 * gb, "recordings_bytes": 9 * gb},
            {"ts": at(2, 10), "kind": "disk", "free_bytes": 90 * gb, "total_bytes": 250 * gb, "recordings_bytes": 5 * gb},
        )
        disk = self.build(now=at(3, 0))["disk"]
        self.assertEqual((3, 90 * gb, 30 * gb, 1, 5 * gb, 9 * gb),
                         (disk["samples"], disk["free_bytes_last"], disk["free_bytes_lowest"],
                          disk["hours_below_15"], disk["recordings_bytes_last"], disk["recordings_bytes_max"]))
        self.assertAlmostEqual(12.0, disk["free_percent_lowest"])
        text = report.format_report(self.build(now=at(3, 0)))
        self.assertIn("menor espaço livre 30.0 GB (12.0%)", text)
        self.assertIn("Gravações do VIGIL.AI: 5.0 GB no fim", text)

    def test_disk_without_samples(self):
        self.assertIn("ESPAÇO EM DISCO", report.format_report(self.build(now=at(3, 0))))
        self.assertEqual(0, self.build(now=at(3, 0))["disk"]["samples"])

    def test_overnight_and_full_day_hours(self):
        self.assertEqual((0, 0), report.parse_hours("00:00-00:00"))
        windows = report.business_windows(date(2027, 1, 1), date(2027, 1, 1), report.parse_hours("22:00-02:00"),
                                          at(9, 0))
        self.assertEqual([(at(1, 22), at(2, 2))], windows)
        with self.assertRaises(report.ReportError):
            report.parse_hours("7h-23h")

    def test_missing_metrics_folder_is_explained(self):
        shutil.rmtree(self.root / "logs")
        with self.assertRaises(report.ReportError):
            self.build(now=at(3, 0))

    def test_command_line_prints_report_and_writes_json(self):
        self.metrics({"ts": datetime(2026, 11, 1, 8).timestamp(), "kind": "core_started", "cameras": ["Entrada"]})
        output = self.root / "relatorio.json"
        with patch("sys.stdout") as stdout:
            code = report.main(["--dados", str(self.root), "--de", "2026-11-01", "--ate", "2026-11-02",
                                "--horario", "08:00-18:00", "--json", str(output),
                                "--saida", str(self.root / "relatorio.txt")])
        self.assertEqual(0, code)
        self.assertIn("Relatório do piloto", "".join(call.args[0] for call in stdout.write.call_args_list))
        self.assertIn("Relatório do piloto", (self.root / "relatorio.txt").read_text(encoding="utf-8-sig"))
        self.assertEqual("2026-11-01", json.loads(output.read_text(encoding="utf-8"))["period"]["from"])


if __name__ == "__main__":
    unittest.main()
