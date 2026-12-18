"""Typed domain models for catalog economics, order telemetry, alerts, and run summaries."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any


SEVERITY_ORDER: dict[str, int] = {
    "critical": 0,
    "high": 1,
    "medium": 2,
}


@dataclass(frozen=True)
class CatalogItem:
    """Point-in-time SKU economics and inventory snapshot from a vendor/channel feed."""

    sku: str
    title: str
    vendor: str
    channel: str
    currency: str
    list_price: float
    cogs: float
    shipping_cost: float
    platform_fee_pct: float
    ad_cpa: float
    inventory_on_hand: int
    daily_sales_velocity: float
    lead_time_days: int
    snapshot_date: str

    def __post_init__(self) -> None:
        if not self.sku.strip():
            raise ValueError("sku must be non-empty")
        if self.list_price < 0:
            raise ValueError(f"{self.sku}: list_price cannot be negative")
        if self.cogs < 0 or self.shipping_cost < 0 or self.ad_cpa < 0:
            raise ValueError(f"{self.sku}: cost fields cannot be negative")
        if not (0.0 <= self.platform_fee_pct <= 100.0):
            raise ValueError(f"{self.sku}: platform_fee_pct must be between 0 and 100")
        if self.inventory_on_hand < 0:
            raise ValueError(f"{self.sku}: inventory_on_hand cannot be negative")
        if self.daily_sales_velocity < 0:
            raise ValueError(f"{self.sku}: daily_sales_velocity cannot be negative")
        if self.lead_time_days < 0:
            raise ValueError(f"{self.sku}: lead_time_days cannot be negative")

    @property
    def platform_fee_amount(self) -> float:
        return round(self.list_price * (self.platform_fee_pct / 100.0), 4)

    @property
    def total_unit_cost(self) -> float:
        return round(
            self.cogs + self.shipping_cost + self.platform_fee_amount + self.ad_cpa,
            4,
        )

    @property
    def net_margin_amount(self) -> float:
        return round(self.list_price - self.total_unit_cost, 4)

    @property
    def net_margin_pct(self) -> float:
        if self.list_price <= 0:
            return 0.0
        return round((self.net_margin_amount / self.list_price) * 100.0, 2)

    @property
    def days_of_inventory(self) -> float:
        if self.daily_sales_velocity <= 0:
            return float("inf")
        return round(self.inventory_on_hand / self.daily_sales_velocity, 1)

    @property
    def inventory_value(self) -> float:
        return round(self.inventory_on_hand * self.cogs, 2)

    def to_dict(self) -> dict[str, Any]:
        payload = asdict(self)
        payload.update(
            {
                "platform_fee_amount": self.platform_fee_amount,
                "total_unit_cost": self.total_unit_cost,
                "net_margin_amount": self.net_margin_amount,
                "net_margin_pct": self.net_margin_pct,
                "days_of_inventory": (
                    None if self.days_of_inventory == float("inf") else self.days_of_inventory
                ),
                "inventory_value": self.inventory_value,
            }
        )
        return payload


@dataclass(frozen=True)
class OrderSnapshot:
    """Aggregated order, refund, and ad performance telemetry for a SKU/channel."""

    snapshot_date: str
    sku: str
    channel: str
    orders_count: int
    units_sold: int
    gross_revenue: float
    refund_count: int = 0
    ad_spend: float = 0.0
    avg_shipping_cost: float | None = None

    def __post_init__(self) -> None:
        if not self.sku.strip():
            raise ValueError("sku must be non-empty")
        if self.orders_count < 0 or self.units_sold < 0 or self.refund_count < 0:
            raise ValueError(f"{self.sku}: order counts cannot be negative")
        if self.gross_revenue < 0 or self.ad_spend < 0:
            raise ValueError(f"{self.sku}: monetary values cannot be negative")

    @property
    def refund_rate_pct(self) -> float:
        if self.orders_count <= 0:
            return 0.0
        return round((self.refund_count / self.orders_count) * 100.0, 2)

    @property
    def effective_cpa(self) -> float:
        if self.orders_count <= 0:
            return 0.0
        return round(self.ad_spend / self.orders_count, 2)

    @property
    def average_order_value(self) -> float:
        if self.orders_count <= 0:
            return 0.0
        return round(self.gross_revenue / self.orders_count, 2)


@dataclass
class OpsAlert:
    """Actionable operations anomaly with deterministic fingerprint and root-cause triage."""

    alert_type: str
    severity: str
    sku: str
    vendor: str
    channel: str
    title: str
    metric_name: str
    current_value: float
    baseline_value: float | None
    threshold_value: float
    summary: str
    root_cause: str
    recommended_action: str
    fingerprint: str
    detected_at: str
    status: str = "open"
    is_new: bool = True
    occurrence_count: int = 1
    metadata: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class RunSummary:
    """Aggregate KPI and alert summary produced by a single ingestion/analysis run."""

    run_id: str
    started_at: str
    source_file: str
    source_sha256: str
    items_ingested: int
    alerts_detected: int
    alerts_new: int
    alerts_deduplicated: int
    critical_count: int
    high_count: int
    medium_count: int
    avg_net_margin_pct: float
    total_inventory_value: float
    alerts: list[OpsAlert] = field(default_factory=list)

    @property
    def new_alerts(self) -> list[OpsAlert]:
        return [alert for alert in self.alerts if alert.is_new]

    @property
    def deduplicated_alerts(self) -> list[OpsAlert]:
        return [alert for alert in self.alerts if not alert.is_new]

    def to_dict(self) -> dict[str, Any]:
        return {
            "run_id": self.run_id,
            "started_at": self.started_at,
            "source_file": self.source_file,
            "source_sha256": self.source_sha256,
            "items_ingested": self.items_ingested,
            "alerts_detected": self.alerts_detected,
            "alerts_new": self.alerts_new,
            "alerts_deduplicated": self.alerts_deduplicated,
            "critical_count": self.critical_count,
            "high_count": self.high_count,
            "medium_count": self.medium_count,
            "avg_net_margin_pct": self.avg_net_margin_pct,
            "total_inventory_value": self.total_inventory_value,
            "alerts": [alert.to_dict() for alert in self.alerts],
        }
