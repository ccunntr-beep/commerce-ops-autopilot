"""Deterministic anomaly detection engine and pluggable root-cause recommendation hooks."""

from __future__ import annotations

import hashlib
import json
import math
import os
import urllib.error
import urllib.request
import uuid
from abc import ABC, abstractmethod
from dataclasses import dataclass, replace
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .ledger import BaselineSnapshot, OpsLedger, compute_alert_fingerprint
from .models import SEVERITY_ORDER, CatalogItem, OpsAlert, OrderSnapshot, RunSummary


@dataclass(frozen=True)
class AnalysisThresholds:
    """Configurable thresholds for deterministic anomaly detectors."""

    min_net_margin_pct: float = 15.0
    cogs_drift_pct: float = 8.0
    price_drift_pct: float = 10.0
    min_doi_buffer_days: float = 7.0
    max_refund_rate_pct: float = 6.0
    min_orders_for_refund_alert: int = 10


@dataclass(frozen=True)
class AlertContext:
    """Structured diagnostic payload passed to a RecommendationEngine."""

    alert_type: str
    severity: str
    item: CatalogItem
    baseline: BaselineSnapshot | None
    order: OrderSnapshot | None
    metric_name: str
    current_value: float
    baseline_value: float | None
    threshold_value: float
    thresholds: AnalysisThresholds


class RecommendationEngine(ABC):
    """Interface for deterministic or LLM-backed root-cause classification."""

    @abstractmethod
    def classify(self, context: AlertContext) -> tuple[str, str]:
        """Return (root_cause, recommended_action) for a detected anomaly."""


class RuleBasedRecommendationEngine(RecommendationEngine):
    """Deterministic, auditable root-cause classifier with exact unit-economics math."""

    def classify(self, context: AlertContext) -> tuple[str, str]:
        if context.alert_type == "margin_erosion":
            return self._classify_margin_erosion(context)
        if context.alert_type == "supplier_cost_spike":
            return self._classify_supplier_cost_spike(context)
        if context.alert_type == "price_drift":
            return self._classify_price_drift(context)
        if context.alert_type == "stockout_risk":
            return self._classify_stockout_risk(context)
        if context.alert_type == "refund_spike":
            return self._classify_refund_spike(context)
        return (
            f"{context.metric_name} breached threshold ({context.current_value} vs {context.threshold_value}).",
            "Inspect SKU cost structure and channel telemetry before next fulfillment cycle.",
        )

    def _classify_margin_erosion(self, context: AlertContext) -> tuple[str, str]:
        item = context.item
        baseline = context.baseline
        target_margin = context.thresholds.min_net_margin_pct

        drivers: list[tuple[float, str]] = []
        if baseline is not None:
            cogs_delta = item.cogs - baseline.cogs
            ship_delta = item.shipping_cost - baseline.shipping_cost
            cpa_delta = item.ad_cpa - baseline.ad_cpa
            price_delta = baseline.list_price - item.list_price
            if cogs_delta > 0.01:
                drivers.append(
                    (
                        cogs_delta,
                        f"supplier COGS rose +{item.currency} {cogs_delta:.2f} ({item.currency} {baseline.cogs:.2f} -> {item.currency} {item.cogs:.2f})",
                    )
                )
            if cpa_delta > 0.01:
                drivers.append(
                    (
                        cpa_delta,
                        f"ad CPA rose +{item.currency} {cpa_delta:.2f} ({item.currency} {baseline.ad_cpa:.2f} -> {item.currency} {item.ad_cpa:.2f})",
                    )
                )
            if ship_delta > 0.01:
                drivers.append(
                    (
                        ship_delta,
                        f"shipping rose +{item.currency} {ship_delta:.2f} ({item.currency} {baseline.shipping_cost:.2f} -> {item.currency} {item.shipping_cost:.2f})",
                    )
                )
            if price_delta > 0.01:
                drivers.append(
                    (
                        price_delta,
                        f"list price fell -{item.currency} {price_delta:.2f} ({item.currency} {baseline.list_price:.2f} -> {item.currency} {item.list_price:.2f})",
                    )
                )

        if drivers:
            drivers.sort(key=lambda pair: pair[0], reverse=True)
            top_reasons = "; ".join(desc for _, desc in drivers[:2])
            root_cause = f"Net margin compressed to {item.net_margin_pct:.1f}% ({item.currency} {item.net_margin_amount:.2f}/unit): {top_reasons}."
        else:
            cost_shares = [
                (item.cogs, f"COGS ({item.cogs / item.list_price * 100:.1f}% of price)"),
                (item.ad_cpa, f"ad CPA ({item.ad_cpa / item.list_price * 100:.1f}% of price)"),
                (
                    item.shipping_cost,
                    f"shipping ({item.shipping_cost / item.list_price * 100:.1f}% of price)",
                ),
                (
                    item.platform_fee_amount,
                    f"platform fee ({item.platform_fee_pct:.1f}% of price)",
                ),
            ] if item.list_price > 0 else []
            cost_shares.sort(key=lambda pair: pair[0], reverse=True)
            top_cost = ", ".join(label for _, label in cost_shares[:2]) or "unit cost structure"
            root_cause = (
                f"Unit economics below {target_margin:.1f}% floor ({item.net_margin_pct:.1f}% net margin); "
                f"largest cost components are {top_cost}."
            )

        denom = 1.0 - (item.platform_fee_pct / 100.0) - (target_margin / 100.0)
        fixed_costs = item.cogs + item.shipping_cost + item.ad_cpa
        if denom > 0.05:
            target_price = fixed_costs / denom
            max_cpa = max(0.0, item.list_price * denom - item.cogs - item.shipping_cost)
            action = (
                f"Raise {item.channel} list price toward {item.currency} {target_price:.2f} "
                f"or cap paid ad CPA at {item.currency} {max_cpa:.2f} to restore a {target_margin:.0f}% net margin."
            )
        else:
            action = (
                f"Pause paid acquisition on {item.channel} immediately and renegotiate vendor COGS "
                f"or fulfillment rates before scaling volume."
            )
        return root_cause, action

    def _classify_supplier_cost_spike(self, context: AlertContext) -> tuple[str, str]:
        item = context.item
        baseline = context.baseline
        prev_cogs = baseline.cogs if baseline else 0.0
        unit_delta = item.cogs - prev_cogs
        monthly_impact = unit_delta * item.daily_sales_velocity * 30.0
        root_cause = (
            f"Vendor '{item.vendor}' increased COGS by +{context.current_value:.1f}% "
            f"({item.currency} {prev_cogs:.2f} -> {item.currency} {item.cogs:.2f}, "
            f"+{item.currency} {unit_delta:.2f}/unit), threatening ~{item.currency} {monthly_impact:,.0f}/mo in gross margin."
        )
        action = (
            f"Challenge {item.vendor} invoice variance, request quotes from backup supplier, "
            f"and evaluate a +{item.currency} {unit_delta / max(0.5, 1.0 - item.platform_fee_pct / 100.0):.2f} retail price offset."
        )
        return root_cause, action

    def _classify_price_drift(self, context: AlertContext) -> tuple[str, str]:
        item = context.item
        baseline = context.baseline
        prev_price = baseline.list_price if baseline else item.list_price
        direction = "dropped" if item.list_price < prev_price else "increased"
        root_cause = (
            f"{item.channel} list price {direction} by {context.current_value:+.1f}% "
            f"({item.currency} {prev_price:.2f} -> {item.currency} {item.list_price:.2f}), "
            f"shifting net margin to {item.net_margin_pct:.1f}%."
        )
        action = (
            f"Audit {item.channel} repricer rules, active coupons, and Buy Box competition; "
            f"lock minimum advertised price floor if promo was unintended."
        )
        return root_cause, action

    def _classify_stockout_risk(self, context: AlertContext) -> tuple[str, str]:
        item = context.item
        doi = item.days_of_inventory
        shortfall_days = max(0.0, item.lead_time_days - doi)
        target_cover_days = item.lead_time_days + 30
        reorder_qty = max(
            1,
            math.ceil(item.daily_sales_velocity * target_cover_days - item.inventory_on_hand),
        )
        root_cause = (
            f"Only {item.inventory_on_hand} units on hand ({doi:.1f} DOI at {item.daily_sales_velocity:.1f} units/day) "
            f"against a {item.lead_time_days}-day vendor lead time from {item.vendor}."
        )
        if shortfall_days > 0:
            action = (
                f"Issue expedited PO for {reorder_qty:,} units to {item.vendor} today and throttle {item.channel} "
                f"ad spend by 30-50% to avoid an estimated {shortfall_days:.0f}-day stockout gap."
            )
        else:
            action = (
                f"Release replenishment PO for {reorder_qty:,} units to {item.vendor} within 48 hours "
                f"to preserve safety buffer above the {item.lead_time_days}-day lead time."
            )
        return root_cause, action

    def _classify_refund_spike(self, context: AlertContext) -> tuple[str, str]:
        item = context.item
        order = context.order
        refunds = order.refund_count if order else 0
        orders = order.orders_count if order else 0
        root_cause = (
            f"Refund rate reached {context.current_value:.1f}% ({refunds}/{orders} orders on {item.channel}), "
            f"exceeding the {context.threshold_value:.1f}% quality threshold."
        )
        action = (
            f"Inspect last 20 customer return reasons for {item.sku}, audit latest batch from {item.vendor}, "
            f"and verify listing dimensions/compatibility specs."
        )
        return root_cause, action


class OpenAICompatibleRecommendationEngine(RecommendationEngine):
    """Optional stdlib HTTP LLM hook with deterministic rule-based fallback."""

    def __init__(
        self,
        api_url: str,
        api_key: str,
        model: str = "gpt-4o-mini",
        timeout_seconds: float = 12.0,
        fallback: RecommendationEngine | None = None,
    ) -> None:
        self.api_url = api_url
        self.api_key = api_key
        self.model = model
        self.timeout_seconds = timeout_seconds
        self.fallback = fallback or RuleBasedRecommendationEngine()

    def classify(self, context: AlertContext) -> tuple[str, str]:
        prompt_payload = {
            "alert_type": context.alert_type,
            "severity": context.severity,
            "sku": context.item.sku,
            "title": context.item.title,
            "vendor": context.item.vendor,
            "channel": context.item.channel,
            "currency": context.item.currency,
            "list_price": context.item.list_price,
            "cogs": context.item.cogs,
            "shipping_cost": context.item.shipping_cost,
            "platform_fee_pct": context.item.platform_fee_pct,
            "ad_cpa": context.item.ad_cpa,
            "net_margin_pct": context.item.net_margin_pct,
            "inventory_on_hand": context.item.inventory_on_hand,
            "daily_sales_velocity": context.item.daily_sales_velocity,
            "lead_time_days": context.item.lead_time_days,
            "metric_name": context.metric_name,
            "current_value": context.current_value,
            "baseline_value": context.baseline_value,
            "threshold_value": context.threshold_value,
        }
        request_body = {
            "model": self.model,
            "temperature": 0.1,
            "response_format": {"type": "json_object"},
            "messages": [
                {
                    "role": "system",
                    "content": (
                        "You are a senior cross-border e-commerce operations analyst. "
                        "Given anomaly telemetry JSON, return a JSON object with exactly two concise string keys: "
                        "'root_cause' and 'recommended_action'."
                    ),
                },
                {
                    "role": "user",
                    "content": json.dumps(prompt_payload, sort_keys=True),
                },
            ],
        }
        req = urllib.request.Request(
            self.api_url,
            data=json.dumps(request_body).encode("utf-8"),
            headers={
                "Content-Type": "application/json",
                "Authorization": f"Bearer {self.api_key}",
            },
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=self.timeout_seconds) as resp:
                data = json.loads(resp.read().decode("utf-8"))
            content = data["choices"][0]["message"]["content"]
            parsed = json.loads(content)
            root_cause = str(parsed["root_cause"]).strip()
            recommended_action = str(parsed["recommended_action"]).strip()
            if root_cause and recommended_action:
                return root_cause, recommended_action
        except (urllib.error.URLError, TimeoutError, KeyError, IndexError, ValueError, TypeError):
            pass

        return self.fallback.classify(context)


def build_recommendation_engine(use_llm: bool = False) -> RecommendationEngine:
    """Create the rule-based engine by default, or an LLM-backed engine when configured."""
    fallback = RuleBasedRecommendationEngine()
    if not use_llm:
        return fallback

    api_key = os.environ.get("COMMERCE_OPS_LLM_API_KEY", "").strip()
    api_url = os.environ.get(
        "COMMERCE_OPS_LLM_API_URL",
        "https://api.openai.com/v1/chat/completions",
    ).strip()
    model = os.environ.get("COMMERCE_OPS_LLM_MODEL", "gpt-4o-mini").strip()

    if not api_key:
        return fallback

    return OpenAICompatibleRecommendationEngine(
        api_url=api_url,
        api_key=api_key,
        model=model,
        fallback=fallback,
    )


def _compute_source_sha256(source_file: str, items: list[CatalogItem]) -> str:
    path = Path(source_file)
    if path.is_file():
        return hashlib.sha256(path.read_bytes()).hexdigest()
    serialized = json.dumps([item.to_dict() for item in items], sort_keys=True)
    return hashlib.sha256(serialized.encode("utf-8")).hexdigest()


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


class CommerceOpsAnalyzer:
    """Orchestrates snapshot persistence, anomaly evaluation, and ledger deduplication."""

    def __init__(
        self,
        thresholds: AnalysisThresholds | None = None,
        recommender: RecommendationEngine | None = None,
    ) -> None:
        self.thresholds = thresholds or AnalysisThresholds()
        self.recommender = recommender or RuleBasedRecommendationEngine()

    def analyze_catalog(
        self,
        items: list[CatalogItem],
        ledger: OpsLedger,
        source_file: str = "inline",
        orders: list[OrderSnapshot] | None = None,
        run_id: str | None = None,
    ) -> RunSummary:
        """Ingest catalog items into the ledger, detect anomalies, and deduplicate alerts."""
        started_at = _utc_now_iso()
        resolved_run_id = run_id or f"run-{datetime.now(timezone.utc).strftime('%Y%m%d%H%M%S')}-{uuid.uuid4().hex[:6]}"
        source_sha = _compute_source_sha256(source_file, items)

        ledger.start_run(
            run_id=resolved_run_id,
            started_at=started_at,
            source_file=source_file,
            source_sha256=source_sha,
        )

        orders_by_key: dict[tuple[str, str], OrderSnapshot] = {
            (order.sku, order.channel): order for order in (orders or [])
        }

        all_alerts: list[OpsAlert] = []
        enriched_items: list[CatalogItem] = []

        for raw_item in items:
            order = orders_by_key.get((raw_item.sku, raw_item.channel))
            item = self._apply_order_telemetry(raw_item, order)
            enriched_items.append(item)

            baseline = ledger.get_latest_baseline(
                sku=item.sku,
                channel=item.channel,
                exclude_run_id=resolved_run_id,
            )
            ledger.record_snapshot(run_id=resolved_run_id, item=item, recorded_at=started_at)

            candidates = self._detect_item_anomalies(
                item=item,
                baseline=baseline,
                order=order,
                detected_at=started_at,
            )
            for alert in candidates:
                is_new, occurrence_count = ledger.record_alert(run_id=resolved_run_id, alert=alert)
                alert.is_new = is_new
                alert.occurrence_count = occurrence_count
                all_alerts.append(alert)

        all_alerts.sort(
            key=lambda a: (
                0 if a.is_new else 1,
                SEVERITY_ORDER.get(a.severity, 99),
                a.sku,
                a.alert_type,
            )
        )

        avg_margin = (
            round(sum(i.net_margin_pct for i in enriched_items) / len(enriched_items), 2)
            if enriched_items
            else 0.0
        )
        total_inventory_value = round(sum(i.inventory_value for i in enriched_items), 2)
        new_alerts = [a for a in all_alerts if a.is_new]

        summary = RunSummary(
            run_id=resolved_run_id,
            started_at=started_at,
            source_file=source_file,
            source_sha256=source_sha,
            items_ingested=len(enriched_items),
            alerts_detected=len(all_alerts),
            alerts_new=len(new_alerts),
            alerts_deduplicated=len(all_alerts) - len(new_alerts),
            critical_count=sum(1 for a in new_alerts if a.severity == "critical"),
            high_count=sum(1 for a in new_alerts if a.severity == "high"),
            medium_count=sum(1 for a in new_alerts if a.severity == "medium"),
            avg_net_margin_pct=avg_margin,
            total_inventory_value=total_inventory_value,
            alerts=all_alerts,
        )
        ledger.finalize_run(summary)
        return summary

    def _apply_order_telemetry(
        self,
        item: CatalogItem,
        order: OrderSnapshot | None,
    ) -> CatalogItem:
        if order is None:
            return item
        updated_cpa = order.effective_cpa if order.ad_spend > 0 and order.orders_count > 0 else item.ad_cpa
        updated_ship = order.avg_shipping_cost if order.avg_shipping_cost is not None else item.shipping_cost
        return replace(item, ad_cpa=updated_cpa, shipping_cost=updated_ship)

    def _detect_item_anomalies(
        self,
        item: CatalogItem,
        baseline: BaselineSnapshot | None,
        order: OrderSnapshot | None,
        detected_at: str,
    ) -> list[OpsAlert]:
        detected: list[OpsAlert] = []
        t = self.thresholds

        # 1. Net margin erosion
        if item.net_margin_pct < t.min_net_margin_pct:
            if item.net_margin_pct < 5.0:
                severity = "critical"
            elif item.net_margin_pct < 10.0:
                severity = "high"
            else:
                severity = "medium"

            baseline_margin = baseline.net_margin_pct if baseline else None
            detected.append(
                self._build_alert(
                    alert_type="margin_erosion",
                    severity=severity,
                    condition_key=f"margin_below_{t.min_net_margin_pct:.1f}|{severity}",
                    item=item,
                    baseline=baseline,
                    order=order,
                    metric_name="net_margin_pct",
                    current_value=item.net_margin_pct,
                    baseline_value=baseline_margin,
                    threshold_value=t.min_net_margin_pct,
                    summary=(
                        f"{item.sku} ({item.channel}) net margin dropped to {item.net_margin_pct:.1f}% "
                        f"({item.currency} {item.net_margin_amount:.2f}/unit), below {t.min_net_margin_pct:.1f}% floor."
                    ),
                    detected_at=detected_at,
                    metadata={
                        "list_price": item.list_price,
                        "cogs": item.cogs,
                        "shipping_cost": item.shipping_cost,
                        "platform_fee_amount": item.platform_fee_amount,
                        "ad_cpa": item.ad_cpa,
                        "net_margin_amount": item.net_margin_amount,
                    },
                )
            )

        # 2. Supplier cost spike vs SQLite historical baseline
        if baseline is not None and baseline.cogs > 0:
            cogs_change_pct = round(((item.cogs - baseline.cogs) / baseline.cogs) * 100.0, 2)
            if cogs_change_pct >= t.cogs_drift_pct:
                if cogs_change_pct >= 20.0:
                    severity = "critical"
                elif cogs_change_pct >= 12.0:
                    severity = "high"
                else:
                    severity = "medium"

                detected.append(
                    self._build_alert(
                        alert_type="supplier_cost_spike",
                        severity=severity,
                        condition_key=f"cogs_spike_{severity}",
                        item=item,
                        baseline=baseline,
                        order=order,
                        metric_name="cogs_change_pct",
                        current_value=cogs_change_pct,
                        baseline_value=baseline.cogs,
                        threshold_value=t.cogs_drift_pct,
                        summary=(
                            f"{item.sku} supplier COGS from {item.vendor} jumped +{cogs_change_pct:.1f}% "
                            f"({item.currency} {baseline.cogs:.2f} -> {item.currency} {item.cogs:.2f})."
                        ),
                        detected_at=detected_at,
                        metadata={
                            "previous_cogs": baseline.cogs,
                            "current_cogs": item.cogs,
                            "baseline_snapshot_date": baseline.snapshot_date,
                        },
                    )
                )

        # 3. List price drift vs SQLite historical baseline
        if baseline is not None and baseline.list_price > 0:
            price_change_pct = round(
                ((item.list_price - baseline.list_price) / baseline.list_price) * 100.0, 2
            )
            if abs(price_change_pct) >= t.price_drift_pct:
                direction = "drop" if price_change_pct < 0 else "hike"
                severity = "high" if price_change_pct <= -15.0 else "medium"
                detected.append(
                    self._build_alert(
                        alert_type="price_drift",
                        severity=severity,
                        condition_key=f"price_{direction}_{severity}",
                        item=item,
                        baseline=baseline,
                        order=order,
                        metric_name="price_change_pct",
                        current_value=price_change_pct,
                        baseline_value=baseline.list_price,
                        threshold_value=t.price_drift_pct,
                        summary=(
                            f"{item.sku} ({item.channel}) list price moved {price_change_pct:+.1f}% "
                            f"({item.currency} {baseline.list_price:.2f} -> {item.currency} {item.list_price:.2f})."
                        ),
                        detected_at=detected_at,
                        metadata={
                            "previous_list_price": baseline.list_price,
                            "current_list_price": item.list_price,
                            "baseline_snapshot_date": baseline.snapshot_date,
                        },
                    )
                )

        # 4. Days-of-inventory (DOI) stockout risk
        if item.daily_sales_velocity > 0:
            doi = item.days_of_inventory
            warning_threshold = round(item.lead_time_days + t.min_doi_buffer_days, 1)
            if doi <= warning_threshold:
                if doi <= max(5.0, item.lead_time_days * 0.5):
                    severity = "critical"
                elif doi <= item.lead_time_days:
                    severity = "high"
                else:
                    severity = "medium"

                baseline_doi = (
                    round(baseline.inventory_on_hand / baseline.daily_sales_velocity, 1)
                    if baseline and baseline.daily_sales_velocity > 0
                    else None
                )
                detected.append(
                    self._build_alert(
                        alert_type="stockout_risk",
                        severity=severity,
                        condition_key=f"stockout_{severity}",
                        item=item,
                        baseline=baseline,
                        order=order,
                        metric_name="days_of_inventory",
                        current_value=doi,
                        baseline_value=baseline_doi,
                        threshold_value=warning_threshold,
                        summary=(
                            f"{item.sku} ({item.channel}) has {doi:.1f} DOI ({item.inventory_on_hand} units) "
                            f"vs {item.lead_time_days}d lead time (+{t.min_doi_buffer_days:.0f}d buffer)."
                        ),
                        detected_at=detected_at,
                        metadata={
                            "inventory_on_hand": item.inventory_on_hand,
                            "daily_sales_velocity": item.daily_sales_velocity,
                            "lead_time_days": item.lead_time_days,
                        },
                    )
                )

        # 5. Refund spike (when order telemetry is supplied)
        if (
            order is not None
            and order.orders_count >= t.min_orders_for_refund_alert
            and order.refund_rate_pct >= t.max_refund_rate_pct
        ):
            severity = "critical" if order.refund_rate_pct >= 12.0 else "high"
            detected.append(
                self._build_alert(
                    alert_type="refund_spike",
                    severity=severity,
                    condition_key=f"refund_spike_{severity}",
                    item=item,
                    baseline=baseline,
                    order=order,
                    metric_name="refund_rate_pct",
                    current_value=order.refund_rate_pct,
                    baseline_value=None,
                    threshold_value=t.max_refund_rate_pct,
                    summary=(
                        f"{item.sku} ({item.channel}) refund rate hit {order.refund_rate_pct:.1f}% "
                        f"({order.refund_count}/{order.orders_count} orders)."
                    ),
                    detected_at=detected_at,
                    metadata={
                        "orders_count": order.orders_count,
                        "refund_count": order.refund_count,
                        "gross_revenue": order.gross_revenue,
                    },
                )
            )

        return detected

    def _build_alert(
        self,
        *,
        alert_type: str,
        severity: str,
        condition_key: str,
        item: CatalogItem,
        baseline: BaselineSnapshot | None,
        order: OrderSnapshot | None,
        metric_name: str,
        current_value: float,
        baseline_value: float | None,
        threshold_value: float,
        summary: str,
        detected_at: str,
        metadata: dict[str, Any],
    ) -> OpsAlert:
        context = AlertContext(
            alert_type=alert_type,
            severity=severity,
            item=item,
            baseline=baseline,
            order=order,
            metric_name=metric_name,
            current_value=current_value,
            baseline_value=baseline_value,
            threshold_value=threshold_value,
            thresholds=self.thresholds,
        )
        root_cause, recommended_action = self.recommender.classify(context)
        fingerprint = compute_alert_fingerprint(
            alert_type=alert_type,
            sku=item.sku,
            vendor=item.vendor,
            channel=item.channel,
            condition_key=condition_key,
        )
        return OpsAlert(
            alert_type=alert_type,
            severity=severity,
            sku=item.sku,
            vendor=item.vendor,
            channel=item.channel,
            title=item.title,
            metric_name=metric_name,
            current_value=current_value,
            baseline_value=baseline_value,
            threshold_value=threshold_value,
            summary=summary,
            root_cause=root_cause,
            recommended_action=recommended_action,
            fingerprint=fingerprint,
            detected_at=detected_at,
            metadata=metadata,
        )
