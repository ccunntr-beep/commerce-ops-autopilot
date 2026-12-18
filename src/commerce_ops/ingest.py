"""CSV feed loaders with strict header and numeric validation."""

from __future__ import annotations

import csv
from pathlib import Path

from .models import CatalogItem, OrderSnapshot


REQUIRED_CATALOG_COLUMNS = frozenset(
    {
        "sku",
        "title",
        "vendor",
        "channel",
        "currency",
        "list_price",
        "cogs",
        "shipping_cost",
        "platform_fee_pct",
        "ad_cpa",
        "inventory_on_hand",
        "daily_sales_velocity",
        "lead_time_days",
        "snapshot_date",
    }
)

REQUIRED_ORDER_COLUMNS = frozenset(
    {
        "snapshot_date",
        "sku",
        "channel",
        "orders_count",
        "units_sold",
        "gross_revenue",
    }
)


def _require_columns(fieldnames: list[str] | None, required: frozenset[str], path: Path) -> None:
    if not fieldnames:
        raise ValueError(f"{path}: CSV file is empty or missing a header row")
    missing = sorted(required - set(fieldnames))
    if missing:
        raise ValueError(f"{path}: missing required CSV columns: {', '.join(missing)}")


def load_catalog_csv(path: str | Path) -> list[CatalogItem]:
    """Parse and validate a multi-vendor catalog CSV feed into typed CatalogItem records."""
    csv_path = Path(path)
    items: list[CatalogItem] = []

    with csv_path.open("r", encoding="utf-8-sig", newline="") as handle:
        reader = csv.DictReader(handle)
        _require_columns(reader.fieldnames, REQUIRED_CATALOG_COLUMNS, csv_path)

        for row_num, row in enumerate(reader, start=2):
            if not any((v or "").strip() for v in row.values()):
                continue
            try:
                items.append(
                    CatalogItem(
                        sku=row["sku"].strip(),
                        title=row["title"].strip(),
                        vendor=row["vendor"].strip(),
                        channel=row["channel"].strip(),
                        currency=row["currency"].strip().upper() or "USD",
                        list_price=float(row["list_price"]),
                        cogs=float(row["cogs"]),
                        shipping_cost=float(row["shipping_cost"]),
                        platform_fee_pct=float(row["platform_fee_pct"]),
                        ad_cpa=float(row["ad_cpa"]),
                        inventory_on_hand=int(row["inventory_on_hand"]),
                        daily_sales_velocity=float(row["daily_sales_velocity"]),
                        lead_time_days=int(row["lead_time_days"]),
                        snapshot_date=row["snapshot_date"].strip(),
                    )
                )
            except (TypeError, ValueError) as exc:
                raise ValueError(f"{csv_path}:{row_num}: invalid catalog row ({exc})") from exc

    return items


def load_orders_csv(path: str | Path) -> list[OrderSnapshot]:
    """Parse and validate an optional order/refund performance CSV feed."""
    csv_path = Path(path)
    snapshots: list[OrderSnapshot] = []

    with csv_path.open("r", encoding="utf-8-sig", newline="") as handle:
        reader = csv.DictReader(handle)
        _require_columns(reader.fieldnames, REQUIRED_ORDER_COLUMNS, csv_path)

        for row_num, row in enumerate(reader, start=2):
            if not any((v or "").strip() for v in row.values()):
                continue
            try:
                raw_avg_ship = (row.get("avg_shipping_cost") or "").strip()
                snapshots.append(
                    OrderSnapshot(
                        snapshot_date=row["snapshot_date"].strip(),
                        sku=row["sku"].strip(),
                        channel=row["channel"].strip(),
                        orders_count=int(row["orders_count"]),
                        units_sold=int(row["units_sold"]),
                        gross_revenue=float(row["gross_revenue"]),
                        refund_count=int(row.get("refund_count") or 0),
                        ad_spend=float(row.get("ad_spend") or 0.0),
                        avg_shipping_cost=float(raw_avg_ship) if raw_avg_ship else None,
                    )
                )
            except (TypeError, ValueError) as exc:
                raise ValueError(f"{csv_path}:{row_num}: invalid order row ({exc})") from exc

    return snapshots
