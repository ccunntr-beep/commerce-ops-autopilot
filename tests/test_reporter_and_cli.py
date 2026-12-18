"""Unit tests for Markdown/JSON brief rendering and end-to-end CLI commands."""

from __future__ import annotations

import io
import json
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path

from commerce_ops.analyzer import CommerceOpsAnalyzer
from commerce_ops.cli import main as cli_main
from commerce_ops.ingest import load_catalog_csv
from commerce_ops.ledger import OpsLedger
from commerce_ops.reporter import render_json_payload, render_markdown_brief


EXAMPLES_DIR = Path(__file__).resolve().parent.parent / "examples"


class TestReporterAndCli(unittest.TestCase):
    def test_markdown_and_json_rendering(self) -> None:
        day1 = load_catalog_csv(EXAMPLES_DIR / "sample_catalog.csv")
        day2 = load_catalog_csv(EXAMPLES_DIR / "sample_catalog_day2.csv")
        analyzer = CommerceOpsAnalyzer()

        with OpsLedger(":memory:") as ledger:
            analyzer.analyze_catalog(day1, ledger, source_file="day1.csv", run_id="run-1")
            summary = analyzer.analyze_catalog(day2, ledger, source_file="day2.csv", run_id="run-2")

        md = render_markdown_brief(summary, include_deduplicated=True)
        self.assertIn("# Commerce Operations Executive Brief", md)
        self.assertIn("`AC-101`", md)
        self.assertIn("`KT-615`", md)
        self.assertIn("## Deduplicated Ongoing Anomalies", md)
        self.assertIn("`DK-310`", md)

        payload = render_json_payload(summary)
        self.assertEqual(payload["schema_version"], "1.0")
        self.assertEqual(payload["kpis"]["alerts_new"], 6)
        self.assertEqual(payload["kpis"]["alerts_deduplicated"], 2)
        self.assertEqual(len(payload["new_alerts"]), 6)
        self.assertEqual(len(payload["deduplicated_alerts"]), 2)
        self.assertGreaterEqual(len(payload["webhook_blocks"]), 3)

    def test_cli_ingest_status_and_resolve_workflow(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            db_path = tmp / "ops.db"
            brief1 = tmp / "brief_day1.md"
            brief2 = tmp / "brief_day2.md"
            json2 = tmp / "brief_day2.json"

            out1 = io.StringIO()
            with redirect_stdout(out1):
                rc1 = cli_main(
                    [
                        "ingest",
                        "--input",
                        str(EXAMPLES_DIR / "sample_catalog.csv"),
                        "--db",
                        str(db_path),
                        "--out",
                        str(brief1),
                    ]
                )
            self.assertEqual(rc1, 0)
            self.assertTrue(brief1.is_file())
            self.assertIn("Alerts: 2 new, 0 deduplicated", out1.getvalue())

            out2 = io.StringIO()
            with redirect_stdout(out2):
                rc2 = cli_main(
                    [
                        "ingest",
                        "--input",
                        str(EXAMPLES_DIR / "sample_catalog_day2.csv"),
                        "--db",
                        str(db_path),
                        "--out",
                        str(brief2),
                        "--json-out",
                        str(json2),
                        "--include-deduplicated",
                    ]
                )
            self.assertEqual(rc2, 0)
            self.assertIn("Alerts: 6 new, 2 deduplicated", out2.getvalue())

            parsed_json = json.loads(json2.read_text(encoding="utf-8"))
            self.assertEqual(parsed_json["kpis"]["alerts_new"], 6)
            target_fp = parsed_json["new_alerts"][0]["fingerprint"]

            status_out = io.StringIO()
            with redirect_stdout(status_out):
                rc_status = cli_main(["status", "--db", str(db_path)])
            self.assertEqual(rc_status, 0)
            self.assertIn("Open alerts (8):", status_out.getvalue())

            resolve_out = io.StringIO()
            with redirect_stdout(resolve_out):
                rc_resolve = cli_main(
                    ["resolve", "--db", str(db_path), "--fingerprint", target_fp[:12]]
                )
            self.assertEqual(rc_resolve, 0)
            self.assertIn(f"Resolved alert {target_fp}", resolve_out.getvalue())

            status_after = io.StringIO()
            with redirect_stdout(status_after):
                cli_main(["status", "--db", str(db_path)])
            self.assertIn("Open alerts (7):", status_after.getvalue())


if __name__ == "__main__":
    unittest.main()
