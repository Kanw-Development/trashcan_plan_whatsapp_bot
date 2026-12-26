"""Run with: python -m unittest discover tests"""

import json
import sys
import tempfile
import threading
import unittest
from collections import Counter
from datetime import date, datetime
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(ROOT / "trash_plan_bot" / "app"))
import main
import plan

ROWS = [{"date": "2026-12-31", "bin": "Bio"}]


class PlanTest(unittest.TestCase):
    def test_bundled_plan(self):
        rows, warnings = plan.parse_csv(main.BUNDLED_PLAN.read_bytes())
        self.assertEqual(warnings, [])
        counts = Counter((r["date"][:4], r["bin"]) for r in rows)
        for year in ("2026", "2027"):
            self.assertIn(counts[year, "Restmüll"], (26, 27))
            self.assertIn(counts[year, "Bio"], (26, 27))
            self.assertIn(counts[year, "Papier"], (12, 13))
            self.assertIn(counts[year, "Plastik"], (12, 13))
        # Dates moved by public holidays, checked by eye against the PDFs
        for row in (("2026-12-23", "Restmüll"), ("2027-04-02", "Restmüll"), ("2027-05-21", "Bio")):
            self.assertIn({"date": row[0], "bin": row[1]}, rows)

    def test_csv_round_trip_and_excel_encoding(self):
        rows, _ = plan.parse_csv(main.BUNDLED_PLAN.read_bytes())
        self.assertEqual(plan.parse_csv(plan.to_csv(rows).encode())[0], rows)
        self.assertEqual(plan.parse_csv("Datum;Tonne\n1.2.27;restmüll".encode("cp1252"))[0],
                         [{"date": "2027-02-01", "bin": "Restmüll"}])

    def test_bad_uploads(self):
        for bad in (b"%PDF-1.7", b"", b"1.2.27;Schadstoffe", b"30.2.27;Bio"):
            with self.assertRaises(ValueError):
                plan.parse_csv(bad)

    def test_merge_and_extend(self):
        def rows(*days):
            return [{"date": d, "bin": "Bio"} for d in days]
        old, new = rows("2027-09-23", "2027-10-07", "2028-01-05"), rows("2027-10-01", "2027-12-08")
        self.assertEqual([r["date"] for r in plan.merge(old, new)],
                         ["2027-09-23", "2027-10-01", "2027-12-08", "2028-01-05"])
        self.assertEqual([r["date"] for r in plan.extend(rows("2027-10-07"), new)], ["2027-10-07", "2027-12-08"])
        self.assertEqual(plan.extend([], new), new)

    def test_message(self):
        text = plan.message_for(date(2026, 12, 31), ROWS, main.DEFAULTS)
        for part in ("automatisch versendet", "Donnerstag, 31.12.2026", "Tonne(n): 🟢 Bio\n", "An der Reihe: Lennard"):
            self.assertIn(part, text)

    def test_several_bins_make_one_message(self):
        rows = ROWS + [{"date": "2026-12-31", "bin": "Plastik"}]
        text = plan.message_for(date(2026, 12, 31), rows, main.DEFAULTS)
        self.assertIn("🟢 Bio und 🟡 Plastik", text)
        self.assertEqual(text.count("Lennard"), 1)

    def test_last_messages_announce_the_end(self):
        rows = [{"date": d, "bin": "Bio"} for d in ("2027-12-14", "2027-12-22", "2027-12-30")]
        notes = ["Müllplan endet am 30.12.2027" in plan.message_for(date.fromisoformat(r["date"]), rows, main.DEFAULTS)
                 for r in rows]
        self.assertEqual(notes, [False, True, True])

        def announced(**changes):
            settings = {**main.DEFAULTS, "end_template": "*Ende* {enddatum}", **changes}
            return [r["date"][-2:] for r in rows
                    if "\n\n*Ende* 30.12.2027" in plan.message_for(date.fromisoformat(r["date"]), rows, settings)]
        self.assertEqual(announced(end_before=1), ["30"])
        self.assertEqual(announced(end_before=3), ["14", "22", "30"])
        self.assertEqual(announced(end_before=20), ["14", "22", "30"])  # plan is shorter
        self.assertEqual(announced(end_enabled=False), [])

    def test_due(self):
        def due(when, sent=(), **changes):
            return plan.due_pickup(datetime.fromisoformat(when), ROWS, {**main.DEFAULTS, **changes}, sent)
        self.assertIsNone(due("2026-12-30T17:59"))
        self.assertEqual(due("2026-12-30T18:00"), date(2026, 12, 31))
        self.assertEqual(due("2026-12-30T23:59"), date(2026, 12, 31))  # catch-up
        self.assertIsNone(due("2026-12-31T18:00"))
        self.assertIsNone(due("2026-12-30T18:00", sent={"2026-12-31": "x"}))
        self.assertIsNone(due("2026-12-30T18:00", enabled=False))

    def test_plan_ending(self):
        # Two bins on one day are one reminder, so the second-to-last one is for the 16th.
        rows = [{"date": d, "bin": b} for d, b in (
            ("2027-12-14", "Papier"), ("2027-12-16", "Bio"), ("2027-12-22", "Bio"), ("2027-12-22", "Plastik"))]

        def ending(when, rows=rows):
            return plan.plan_ending(datetime.fromisoformat(when), rows, main.DEFAULTS)
        self.assertIsNone(ending("2027-12-15T17:59"))
        for when in ("2027-12-15T18:00", "2027-12-16T08:00", "2028-01-05T08:00"):
            self.assertEqual(ending(when), date(2027, 12, 22))
        self.assertIsNone(ending("2027-12-15T18:00", []))
        self.assertIsNone(plan.plan_ending(datetime(2027, 12, 20), rows, {**main.DEFAULTS, "end_enabled": False}))
        self.assertEqual(ending("2026-12-30T18:00", ROWS), date(2026, 12, 31))


class SchedulerTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.requests, self.status, self.answer = [], 200, {}
        test = self

        class FakeWhatsApp(BaseHTTPRequestHandler):
            def do_POST(self):
                body = self.rfile.read(int(self.headers["Content-Length"]))
                test.requests.append((self.path, json.loads(body)))
                self.send_response(test.status)
                self.end_headers()
                self.wfile.write(json.dumps(test.answer).encode())

            def log_message(self, *args):
                pass

        server = HTTPServer(("127.0.0.1", 0), FakeWhatsApp)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        for name, value in (("DATA", Path(tmp.name)), ("WHATSAPP_URL", f"http://127.0.0.1:{server.server_port}")):
            patcher = mock.patch.object(main, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        main.save("plan.json", ROWS)
        main.save("settings.json", {"group": "1@g.us"})

    def test_sends_exactly_once_even_after_restart(self):
        for minute in range(3):
            main.Scheduler().tick(datetime(2026, 12, 30, 18, minute))
        self.assertEqual(len(self.requests), 1)
        path, body = self.requests[0]
        self.assertEqual((path, body["group"]), ("/send", "1@g.us"))
        self.assertIn("Lennard", body["text"])

    def test_failure_is_retried_after_a_pause(self):
        scheduler = main.Scheduler()
        self.status, self.answer = 500, {"error": "WhatsApp is not linked", "maybe_sent": False}
        scheduler.tick(datetime(2026, 12, 30, 18, 0))
        scheduler.tick(datetime(2026, 12, 30, 18, 5))
        self.assertEqual(len(self.requests), 1)
        self.assertIn("not linked", main.get_state()["last_error"])
        self.status, self.answer = 200, {}
        scheduler.tick(datetime(2026, 12, 30, 18, 10))
        scheduler.tick(datetime(2026, 12, 30, 18, 30))
        self.assertEqual(len(self.requests), 2)
        self.assertIsNone(main.get_state()["last_error"])

    def test_unclear_result_is_tried_at_most_twice(self):
        scheduler = main.Scheduler()
        self.status, self.answer = 500, {"error": "not confirmed", "maybe_sent": True}
        for minute in range(0, 60, 10):
            scheduler.tick(datetime(2026, 12, 30, 18, minute))
        self.assertEqual(len(self.requests), 2)

    def test_plan_end_is_notified_once_a_day(self):
        main.save("plan.json", [{"date": "2026-12-23", "bin": "Restmüll"}] + ROWS)
        scheduler = main.Scheduler()
        with mock.patch.object(main, "notify_ha") as notify:
            scheduler.tick(datetime(2026, 12, 22, 17, 59))
            notify.assert_not_called()
            scheduler.tick(datetime(2026, 12, 22, 18, 0))
            scheduler.tick(datetime(2026, 12, 22, 18, 1))
        notify.assert_called_once()
        self.assertIn("31.12.2026", notify.call_args[0][1])

    def test_bundled_plan_keeps_own_changes(self):
        main.add_bundled_plan()
        rows = main.load("plan.json", [])
        self.assertEqual(rows[0], ROWS[0])
        self.assertEqual(rows[-1]["date"], "2027-12-30")

    def test_end_preview(self):
        def preview(**changes):
            return main.api_preview_end(json.dumps(changes).encode())
        main.save("plan.json", [{"date": d, "bin": "Bio"} for d in ("2099-12-14", "2099-12-22", "2099-12-30")])
        end = preview(end_before="3", time="17:30")
        self.assertEqual((end["send"], end["past"], end["last"]), ("2099-12-13T17:30", False, "2099-12-30"))
        self.assertIn("endet am 30.12.2099", end["message"])
        self.assertIsNone(preview(end_enabled=False)["send"])

    def test_settings_validation(self):
        self.assertEqual(main.clean_settings({"end_before": "3"})["end_before"], 3)
        for bad in ({"time": "25:00"}, {"template": "{nmae}"}, {"template": " "}, {"end_template": " "},
                    {"end_template": "{datum}"}, {"end_before": "0"}, {"end_before": ""}, {"end_before": 21}):
            with self.assertRaises(ValueError):
                main.clean_settings(bad)


if __name__ == "__main__":
    unittest.main()
