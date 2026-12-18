"""Executive Markdown brief and structured JSON/webhook payload renderers."""

from __future__ import annotations

import json
from typing import Any

from .models import OpsAlert, RunSummary


SEVERITY_BADGE = {
    "critical": "CRITICAL",
    "high": "HIGH",
    "medium": "MEDIUM",
}

ALERT_TYPE_LABEL = {
    "margin_erosion": "Margin Erosion",
    "supplier_cost_spike": "Supplier Cost Spike",
    "price_drift": "Price Drift",
    "stockout_risk": "Stockout Risk",
    "refund_spike": "Refund Spike",
}


def _format_metric(alert: OpsAlert) -> str:
    if alert.metric_name in {"net_margin_pct", "refund_rate_pct"}:
        return f"{alert.current_value:.1f}%"
    if alert.metric_name in {"cogs_change_pct", "price_change_pct"}:
        return f"{alert.current_value:+.1f}%"
    if alert.metric_name == "days_of_inventory":
        return f"{alert.current_value:.1f} days"
    return f"{alert.current_value:.2f}"


def render_markdown_brief(summary: RunSummary, include_deduplicated: bool = False) -> str:
    """Render an actionable Markdown executive operations brief."""
    new_alerts = summary.new_alerts
    dedup_alerts = summary.deduplicated_alerts

    lines: list[str] = [
        "# Commerce Operations Executive Brief",
        "",
        f"- **Run ID:** `{summary.run_id}`",
        f"- **Timestamp (UTC):** `{summary.started_at}`",
        f"- **Source Feed:** `{summary.source_file}` (`sha256:{summary.source_sha256[:12]}`)",
        "",
        "## Portfolio Snapshot",
        "",
        "| KPI | Value |",
        "| --- | ---: |",
        f"| SKUs Scanned | {summary.items_ingested} |",
        f"| Average Net Margin | {summary.avg_net_margin_pct:.2f}% |",
        f"| Total Inventory Cost Value | ${summary.total_inventory_value:,.2f} |",
        f"| Total Anomalies Detected | {summary.alerts_detected} |",
        f"| New Actionable Alerts | {summary.alerts_new} |",
        f"| Deduplicated (Already Open) | {summary.alerts_deduplicated} |",
        f"| New Severity Breakdown | {summary.critical_count} Critical / {summary.high_count} High / {summary.medium_count} Medium |",
        "",
        "## New Actionable Alerts",
        "",
    ]

    if not new_alerts:
        lines.append("No new unresolved anomalies detected in this run.")
        lines.append("")
    else:
        lines.extend(
            [
                "| Severity | Type | SKU | Channel | Vendor | Signal | Fingerprint |",
                "| --- | --- | --- | --- | --- | ---: | --- |",
            ]
        )
        for alert in new_alerts:
            badge = SEVERITY_BADGE.get(alert.severity, alert.severity.upper())
            label = ALERT_TYPE_LABEL.get(alert.alert_type, alert.alert_type)
            lines.append(
                f"| **{badge}** | {label} | `{alert.sku}` | {alert.channel} | {alert.vendor} "
                f"| {_format_metric(alert)} | `{alert.fingerprint[:10]}` |"
            )

        lines.extend(["", "### Root-Cause Triage & Recommended Actions", ""])
        for alert in new_alerts:
            badge = SEVERITY_BADGE.get(alert.severity, alert.severity.upper())
            label = ALERT_TYPE_LABEL.get(alert.alert_type, alert.alert_type)
            lines.extend(
                [
                    f"#### [{badge}] {label} — `{alert.sku}` ({alert.title})",
                    f"- **Channel / Vendor:** {alert.channel} / {alert.vendor}",
                    f"- **Signal:** {alert.summary}",
                    f"- **Root Cause:** {alert.root_cause}",
                    f"- **Recommended Action:** {alert.recommended_action}",
                    f"- **Ledger Fingerprint:** `{alert.fingerprint}`",
                    "",
                ]
            )

    if dedup_alerts:
        lines.extend(
            [
                "## Deduplicated Ongoing Anomalies",
                "",
                f"_{len(dedup_alerts)} already-open anomaly(ies) matched existing SHA-256 ledger fingerprints and were suppressed from repeat escalation._",
                "",
            ]
        )
        if include_deduplicated:
            lines.extend(
                [
                    "| Severity | Type | SKU | Channel | Signal | Seen Count | Fingerprint |",
                    "| --- | --- | --- | --- | ---: | ---: | --- |",
                ]
            )
            for alert in dedup_alerts:
                badge = SEVERITY_BADGE.get(alert.severity, alert.severity.upper())
                label = ALERT_TYPE_LABEL.get(alert.alert_type, alert.alert_type)
                lines.append(
                    f"| {badge} | {label} | `{alert.sku}` | {alert.channel} "
                    f"| {_format_metric(alert)} | {alert.occurrence_count}x | `{alert.fingerprint[:10]}` |"
                )
            lines.append("")

    return "\n".join(lines).rstrip() + "\n"


def render_json_payload(summary: RunSummary) -> dict[str, Any]:
    """Build a structured JSON payload ready for Slack, email, or webhook dispatch."""
    new_alerts = summary.new_alerts
    dedup_alerts = summary.deduplicated_alerts

    webhook_blocks: list[dict[str, Any]] = [
        {
            "type": "header",
            "text": {
                "type": "plain_text",
                "text": (
                    f"Commerce Ops Brief | {summary.alerts_new} New Alerts "
                    f"({summary.critical_count} Critical, {summary.high_count} High)"
                ),
            },
        },
        {
            "type": "section",
            "text": {
                "type": "mrkdwn",
                "text": (
                    f"*Run:* `{summary.run_id}` | *SKUs:* {summary.items_ingested} | "
                    f"*Avg Net Margin:* {summary.avg_net_margin_pct:.2f}% | "
                    f"*Suppressed Duplicates:* {summary.alerts_deduplicated}"
                ),
            },
        },
    ]

    for alert in new_alerts[:10]:
        badge = SEVERITY_BADGE.get(alert.severity, alert.severity.upper())
        label = ALERT_TYPE_LABEL.get(alert.alert_type, alert.alert_type)
        webhook_blocks.append(
            {
                "type": "section",
                "text": {
                    "type": "mrkdwn",
                    "text": (
                        f"*[{badge}] {label} — `{alert.sku}` ({alert.channel})*\n"
                        f"{alert.summary}\n"
                        f"_Action:_ {alert.recommended_action}"
                    ),
                },
            }
        )

    return {
        "schema_version": "1.0",
        "run": {
            "run_id": summary.run_id,
            "started_at": summary.started_at,
            "source_file": summary.source_file,
            "source_sha256": summary.source_sha256,
        },
        "kpis": {
            "items_ingested": summary.items_ingested,
            "avg_net_margin_pct": summary.avg_net_margin_pct,
            "total_inventory_value": summary.total_inventory_value,
            "alerts_detected": summary.alerts_detected,
            "alerts_new": summary.alerts_new,
            "alerts_deduplicated": summary.alerts_deduplicated,
            "severity_counts": {
                "critical": summary.critical_count,
                "high": summary.high_count,
                "medium": summary.medium_count,
            },
        },
        "new_alerts": [alert.to_dict() for alert in new_alerts],
        "deduplicated_alerts": [alert.to_dict() for alert in dedup_alerts],
        "webhook_blocks": webhook_blocks,
    }


def render_json_string(summary: RunSummary) -> str:
    """Serialize the structured executive report payload as pretty-printed JSON."""
    return json.dumps(render_json_payload(summary), indent=2, sort_keys=False) + "\n"
