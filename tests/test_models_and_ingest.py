"""Unit tests for domain models, unit-economics math, and CSV ingestion."""

from __future__ import annotations

import math
import tempfile
import unittest
from pathlib import Path

from commerce_ops.ingest import load_catalog_csv, load_orders_csv
from commerce_ops.models import CatalogItem, OrderSnapshot


EXAMPLES_DIR = Path(__file__).resolve().parent.parent / "examples"


class TestDomainModels(unittest.TestCase):
    def test_catalog_item_unit_economics_math(self) -> None:
        item = CatalogItem(
            sku="SKU-1",
            title="Test Charger",
            vendor="Vendor A",
            channel="Amazon-US",
            currency="USD",
            list_price=100.0,
            cogs=25.0,
            shipping_cost=8.0,
            platform_fee_pct=15.0,
            ad_cpa=12.0,
            inventory_on_hand=200,
            daily_sales_velocity=10.0,
            lead_time_days=14,
            snapshot_date="2026-06-01",
        )
        self.assertEqual(item.platform_fee_amount, 15.0)
        self.assertEqual(item.total_unit_cost, 60.0)
        self.assertEqual(item.net_margin_amount, 40.0)
        self.assertEqual(item.net_margin_pct, 40.0)
        self.assertEqual(item.days_of_inventory, 20.0)
        self.assertEqual(item.inventory_value, 5000.0)

    def test_zero_velocity_returns_infinite_doi(self) -> None:
        item = CatalogItem(
            sku="SKU-ZERO",
            title="Slow Mover",
            vendor="Vendor A",
            channel="Shopify-US",
            currency="USD",
            list_price=50.0,
            cogs=10.0,
            shipping_cost=5.0,
            platform_fee_pct=3.0,
            ad_cpa=5.0,
            inventory_on_hand=100,
            daily_sales_velocity=0.0,
            lead_time_days=10,
            snapshot_date="2026-06-01",
        )
        self.assertTrue(math.isinf(item.days_of_inventory))
        self.assertIsNone(item.to_dict()["days_of_inventory"])

    def test_negative_or_invalid_fields_raise_value_error(self) -> None:
        with self.assertRaises(ValueError):
            CatalogItem(
                sku="SKU-BAD",
                title="Invalid Fee",
                vendor="Vendor A",
                channel="Amazon-US",
                currency="USD",
                list_price=50.0,
                cogs=10.0,
                shipping_cost=5.0,
                platform_fee_pct=120.0,
                ad_cpa=5.0,
                inventory_on_hand=10,
                daily_sales_velocity=1.0,
                lead_time_days=10,
                snapshot_date="2026-06-01",
            )

    def test_order_snapshot_metrics(self) -> None:
        snap = OrderSnapshot(
            snapshot_date="2026-06-02",
            sku="SKU-1",
            channel="Amazon-US",
            orders_count=50,
            units_sold=55,
            gross_revenue=2500.0,
            refund_count=5,
            ad_spend=750.0,
            avg_shipping_cost=6.4,
        )
        self.assertEqual(snap.refund_rate_pct, 10.0)
        self.assertEqual(snap.effective_cpa, 15.0)
        self.assertEqual(snap.average_order_value, 50.0)


class TestCsvIngestion(unittest.TestCase):
    def test_load_sample_catalog_files(self) -> None:
        day1 = load_catalog_csv(EXAMPLES_DIR / "sample_catalog.csv")
        day2 = load_catalog_csv(EXAMPLES_DIR / "sample_catalog_day2.csv")
        self.assertEqual(len(day1), 8)
        self.assertEqual(len(day2), 8)
        self.assertEqual(day1[0].sku, "AC-101")
        self.assertEqual(day2[0].cogs, 20.40)

    def test_missing_required_column_raises(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            bad_csv = Path(tmpdir) / "bad.csv"
            bad_csv.write_text("sku,title,vendor\nA1,Widget,VendorX\n", encoding="utf-8")
            with self.assertRaises(ValueError) as ctx:
                load_catalog_csv(bad_csv)
            self.assertIn("missing required CSV columns", str(ctx.exception))

    def test_load_orders_csv(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            orders_csv = Path(tmpdir) / "orders.csv"
            orders_csv.write_text(
                "snapshot_date,sku,channel,orders_count,units_sold,gross_revenue,refund_count,ad_spend,avg_shipping_cost\n"
                "2026-06-02,AC-101,Amazon-US,40,44,2399.60,4,680.00,6.25\n",
                encoding="utf-8",
            )
            orders = load_orders_csv(orders_csv)
            self.assertEqual(len(orders), 1)
            self.assertEqual(orders[0].refund_rate_pct, 10.0)
            self.assertEqual(orders[0].effective_cpa, 17.0)


if __name__ == "__main__":
    unittest.main()
