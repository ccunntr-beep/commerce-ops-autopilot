"""Unit tests for anomaly detection, day-over-day drift, SQLite ledger immutability, and deduplication."""

from __future__ import annotations

import json
import sqlite3
import tempfile
import unittest
import urllib.error
from pathlib import Path
from unittest.mock import MagicMock, patch

from commerce_ops.analyzer import (
    AlertContext,
    AnalysisThresholds,
    CommerceOpsAnalyzer,
    OpenAICompatibleRecommendationEngine,
    RecommendationEngine,
)
from commerce_ops.ingest import load_catalog_csv
from commerce_ops.ledger import OpsLedger
from commerce_ops.models import CatalogItem, OrderSnapshot


EXAMPLES_DIR = Path(__file__).resolve().parent.parent / "examples"


class _StubRecommender(RecommendationEngine):
    def classify(self, context: AlertContext) -> tuple[str, str]:
        return (f"stub-cause:{context.alert_type}", f"stub-action:{context.item.sku}")


class TestAnalyzerAndLedger(unittest.TestCase):
    def test_two_day_drift_and_deduplication_pipeline(self) -> None:
        day1_items = load_catalog_csv(EXAMPLES_DIR / "sample_catalog.csv")
        day2_items = load_catalog_csv(EXAMPLES_DIR / "sample_catalog_day2.csv")
        analyzer = CommerceOpsAnalyzer()

        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = Path(tmpdir) / "ops.db"
            with OpsLedger(db_path) as ledger:
                run1 = analyzer.analyze_catalog(
                    day1_items,
                    ledger,
                    source_file=str(EXAMPLES_DIR / "sample_catalog.csv"),
                    run_id="run-day1",
                )
                self.assertEqual(run1.items_ingested, 8)
                self.assertEqual(run1.alerts_new, 2)
                self.assertEqual(run1.alerts_deduplicated, 0)
                run1_pairs = {(a.sku, a.alert_type) for a in run1.new_alerts}
                self.assertEqual(
                    run1_pairs,
                    {("DK-310", "margin_erosion"), ("TR-512", "stockout_risk")},
                )

                # Re-running Day 1 must deduplicate both alerts completely.
                run1_repeat = analyzer.analyze_catalog(
                    day1_items,
                    ledger,
                    source_file=str(EXAMPLES_DIR / "sample_catalog.csv"),
                    run_id="run-day1-repeat",
                )
                self.assertEqual(run1_repeat.alerts_new, 0)
                self.assertEqual(run1_repeat.alerts_deduplicated, 2)
                self.assertTrue(all(a.occurrence_count == 2 for a in run1_repeat.deduplicated_alerts))

                # Day 2 introduces supplier cost spikes, price drift, margin erosion, and stockout risk
                # while continuing to deduplicate unresolved Day 1 anomalies.
                run2 = analyzer.analyze_catalog(
                    day2_items,
                    ledger,
                    source_file=str(EXAMPLES_DIR / "sample_catalog_day2.csv"),
                    run_id="run-day2",
                )
                self.assertEqual(run2.alerts_new, 6)
                self.assertEqual(run2.alerts_deduplicated, 2)
                self.assertEqual(run2.critical_count, 3)
                self.assertEqual(run2.high_count, 2)
                self.assertEqual(run2.medium_count, 1)

                new_pairs = {(a.sku, a.alert_type, a.severity) for a in run2.new_alerts}
                self.assertEqual(
                    new_pairs,
                    {
                        ("AC-101", "supplier_cost_spike", "critical"),
                        ("AC-101", "margin_erosion", "medium"),
                        ("AC-204", "margin_erosion", "critical"),
                        ("AC-204", "price_drift", "high"),
                        ("KT-615", "stockout_risk", "critical"),
                        ("LT-809", "supplier_cost_spike", "high"),
                    },
                )

                dedup_skus = {a.sku for a in run2.deduplicated_alerts}
                self.assertEqual(dedup_skus, {"DK-310", "TR-512"})
                self.assertEqual(len(ledger.list_open_alerts()), 8)

    def test_ledger_immutability_triggers_block_mutation(self) -> None:
        item = CatalogItem(
            sku="IMM-1",
            title="Immutable Widget",
            vendor="Vendor Z",
            channel="Amazon-US",
            currency="USD",
            list_price=40.0,
            cogs=25.0,
            shipping_cost=5.0,
            platform_fee_pct=15.0,
            ad_cpa=6.0,
            inventory_on_hand=50,
            daily_sales_velocity=1.0,
            lead_time_days=10,
            snapshot_date="2026-06-01",
        )
        analyzer = CommerceOpsAnalyzer()
        with OpsLedger(":memory:") as ledger:
            analyzer.analyze_catalog([item], ledger, run_id="run-imm")

            with self.assertRaises(sqlite3.IntegrityError):
                ledger._conn.execute("UPDATE sku_snapshots SET cogs = 1.0")
            with self.assertRaises(sqlite3.IntegrityError):
                ledger._conn.execute("DELETE FROM sku_snapshots")
            with self.assertRaises(sqlite3.IntegrityError):
                ledger._conn.execute("UPDATE alert_events SET event_type = 'resolved'")
            with self.assertRaises(sqlite3.IntegrityError):
                ledger._conn.execute("DELETE FROM alert_events")

    def test_resolve_alert_allows_fresh_alert_on_recurrence(self) -> None:
        item = CatalogItem(
            sku="RES-1",
            title="Low Margin Item",
            vendor="Vendor R",
            channel="Shopify-US",
            currency="USD",
            list_price=50.0,
            cogs=25.0,
            shipping_cost=8.0,
            platform_fee_pct=3.0,
            ad_cpa=14.0,
            inventory_on_hand=200,
            daily_sales_velocity=2.0,
            lead_time_days=10,
            snapshot_date="2026-06-01",
        )
        analyzer = CommerceOpsAnalyzer()
        with OpsLedger(":memory:") as ledger:
            r1 = analyzer.analyze_catalog([item], ledger, run_id="run-1")
            self.assertEqual(r1.alerts_new, 1)
            fp = r1.new_alerts[0].fingerprint

            self.assertTrue(ledger.resolve_alert(fp))
            self.assertEqual(len(ledger.list_open_alerts()), 0)

            r2 = analyzer.analyze_catalog([item], ledger, run_id="run-2")
            self.assertEqual(r2.alerts_new, 1)
            self.assertEqual(r2.alerts_deduplicated, 0)

            events = [e["event_type"] for e in ledger.get_alert_events(fp)]
            self.assertEqual(events, ["created", "resolved", "created"])

    def test_order_telemetry_enrichment_and_refund_spike(self) -> None:
        item = CatalogItem(
            sku="ORD-1",
            title="Smart Kettle",
            vendor="Vendor O",
            channel="Amazon-US",
            currency="USD",
            list_price=80.0,
            cogs=20.0,
            shipping_cost=6.0,
            platform_fee_pct=15.0,
            ad_cpa=10.0,
            inventory_on_hand=500,
            daily_sales_velocity=5.0,
            lead_time_days=14,
            snapshot_date="2026-06-02",
        )
        order = OrderSnapshot(
            snapshot_date="2026-06-02",
            sku="ORD-1",
            channel="Amazon-US",
            orders_count=50,
            units_sold=52,
            gross_revenue=4000.0,
            refund_count=7,
            ad_spend=1900.0,  # effective CPA = $38 -> compresses net margin to 2.5%
            avg_shipping_cost=8.0,
        )
        analyzer = CommerceOpsAnalyzer(thresholds=AnalysisThresholds(max_refund_rate_pct=6.0))
        with OpsLedger(":memory:") as ledger:
            summary = analyzer.analyze_catalog([item], ledger, orders=[order], run_id="run-ord")
            types = {a.alert_type: a for a in summary.new_alerts}
            self.assertIn("margin_erosion", types)
            self.assertIn("refund_spike", types)
            self.assertEqual(types["refund_spike"].severity, "critical")
            self.assertEqual(types["margin_erosion"].severity, "critical")
            self.assertEqual(types["margin_erosion"].current_value, 2.5)

    def test_custom_and_llm_recommendation_engines(self) -> None:
        item = CatalogItem(
            sku="LLM-1",
            title="Headset",
            vendor="Vendor L",
            channel="Amazon-US",
            currency="USD",
            list_price=50.0,
            cogs=25.0,
            shipping_cost=8.0,
            platform_fee_pct=15.0,
            ad_cpa=9.0,
            inventory_on_hand=300,
            daily_sales_velocity=2.0,
            lead_time_days=10,
            snapshot_date="2026-06-01",
        )
        with OpsLedger(":memory:") as ledger:
            stub_summary = CommerceOpsAnalyzer(recommender=_StubRecommender()).analyze_catalog(
                [item], ledger, run_id="run-stub"
            )
            self.assertEqual(stub_summary.new_alerts[0].root_cause, "stub-cause:margin_erosion")

        llm_engine = OpenAICompatibleRecommendationEngine(
            api_url="https://example.invalid/v1/chat/completions",
            api_key="test-key",
        )
        fake_response = MagicMock()
        fake_response.__enter__.return_value.read.return_value = json.dumps(
            {
                "choices": [
                    {
                        "message": {
                            "content": json.dumps(
                                {
                                    "root_cause": "LLM identified ad CPA overshoot.",
                                    "recommended_action": "Cap bid ceiling at $7.50.",
                                }
                            )
                        }
                    }
                ]
            }
        ).encode("utf-8")

        with patch("urllib.request.urlopen", return_value=fake_response):
            with OpsLedger(":memory:") as ledger:
                llm_summary = CommerceOpsAnalyzer(recommender=llm_engine).analyze_catalog(
                    [item], ledger, run_id="run-llm-ok"
                )
                self.assertEqual(
                    llm_summary.new_alerts[0].root_cause,
                    "LLM identified ad CPA overshoot.",
                )

        # Fallback gracefully on network error.
        with patch("urllib.request.urlopen", side_effect=urllib.error.URLError("offline")):
            with OpsLedger(":memory:") as ledger:
                fallback_summary = CommerceOpsAnalyzer(recommender=llm_engine).analyze_catalog(
                    [item], ledger, run_id="run-llm-fallback"
                )
                self.assertIn("Unit economics below", fallback_summary.new_alerts[0].root_cause)


if __name__ == "__main__":
    unittest.main()
