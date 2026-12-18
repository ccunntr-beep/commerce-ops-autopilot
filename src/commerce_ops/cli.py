"""Command-line interface for running ingestion, checking ledger status, and resolving alerts."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path
from typing import Sequence

from .analyzer import AnalysisThresholds, CommerceOpsAnalyzer, build_recommendation_engine
from .ingest import load_catalog_csv, load_orders_csv
from .ledger import OpsLedger
from .reporter import render_json_string, render_markdown_brief


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="commerce-ops",
        description="Automated cross-border e-commerce operations intelligence & ledger CLI.",
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    ingest_cmd = subparsers.add_parser(
        "ingest",
        help="Ingest a catalog CSV snapshot, run anomaly detection, update SQLite ledger, and render briefs.",
    )
    ingest_cmd.add_argument("--input", required=True, help="Path to multi-vendor catalog CSV file.")
    ingest_cmd.add_argument(
        "--orders",
        default=None,
        help="Optional path to order/refund telemetry CSV file.",
    )
    ingest_cmd.add_argument("--db", default="data/ops.db", help="Path to SQLite ledger database.")
    ingest_cmd.add_argument(
        "--out",
        default="brief.md",
        help="Path to write Markdown executive brief (use '-' for stdout).",
    )
    ingest_cmd.add_argument(
        "--json-out",
        default=None,
        help="Optional path to write structured JSON webhook payload.",
    )
    ingest_cmd.add_argument(
        "--min-margin",
        type=float,
        default=15.0,
        help="Minimum acceptable net margin %% before alerting (default: 15.0).",
    )
    ingest_cmd.add_argument(
        "--cogs-drift",
        type=float,
        default=8.0,
        help="Supplier COGS increase %% vs baseline to trigger cost spike alert (default: 8.0).",
    )
    ingest_cmd.add_argument(
        "--price-drift",
        type=float,
        default=10.0,
        help="List price change %% vs baseline to trigger price drift alert (default: 10.0).",
    )
    ingest_cmd.add_argument(
        "--doi-buffer",
        type=float,
        default=7.0,
        help="Safety buffer days added on top of vendor lead time for DOI alert (default: 7.0).",
    )
    ingest_cmd.add_argument(
        "--use-llm",
        action="store_true",
        help="Enable optional OpenAI-compatible LLM root-cause hook via COMMERCE_OPS_LLM_* env vars.",
    )
    ingest_cmd.add_argument(
        "--include-deduplicated",
        action="store_true",
        help="Include a compact table of deduplicated ongoing alerts in the Markdown brief.",
    )

    status_cmd = subparsers.add_parser(
        "status",
        help="Display recent runs and open alerts stored in the SQLite ledger.",
    )
    status_cmd.add_argument("--db", default="data/ops.db", help="Path to SQLite ledger database.")
    status_cmd.add_argument("--limit", type=int, default=5, help="Number of recent runs to display.")

    resolve_cmd = subparsers.add_parser(
        "resolve",
        help="Mark an open alert fingerprint as resolved in the ledger.",
    )
    resolve_cmd.add_argument("--db", default="data/ops.db", help="Path to SQLite ledger database.")
    resolve_cmd.add_argument(
        "--fingerprint",
        required=True,
        help="Full SHA-256 fingerprint (or unique prefix) of the open alert to resolve.",
    )

    return parser


def _write_output(path_str: str, content: str) -> None:
    if path_str == "-":
        sys.stdout.write(content)
        return
    target = Path(path_str)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(content, encoding="utf-8")


def _handle_ingest(args: argparse.Namespace) -> int:
    items = load_catalog_csv(args.input)
    orders = load_orders_csv(args.orders) if args.orders else None

    thresholds = AnalysisThresholds(
        min_net_margin_pct=args.min_margin,
        cogs_drift_pct=args.cogs_drift,
        price_drift_pct=args.price_drift,
        min_doi_buffer_days=args.doi_buffer,
    )
    recommender = build_recommendation_engine(use_llm=args.use_llm)
    analyzer = CommerceOpsAnalyzer(thresholds=thresholds, recommender=recommender)

    with OpsLedger(args.db) as ledger:
        summary = analyzer.analyze_catalog(
            items=items,
            ledger=ledger,
            source_file=args.input,
            orders=orders,
        )

    md_brief = render_markdown_brief(
        summary,
        include_deduplicated=args.include_deduplicated,
    )
    _write_output(args.out, md_brief)

    if args.json_out:
        _write_output(args.json_out, render_json_string(summary))

    print(
        f"[{summary.run_id}] Ingested {summary.items_ingested} SKUs | "
        f"Avg Margin: {summary.avg_net_margin_pct:.2f}% | "
        f"Alerts: {summary.alerts_new} new, {summary.alerts_deduplicated} deduplicated "
        f"({summary.critical_count} critical, {summary.high_count} high, {summary.medium_count} medium)"
    )
    if args.out != "-":
        print(f"Markdown brief written to: {args.out}")
    if args.json_out:
        print(f"JSON payload written to: {args.json_out}")
    return 0


def _handle_status(args: argparse.Namespace) -> int:
    with OpsLedger(args.db) as ledger:
        runs = ledger.get_run_history(limit=args.limit)
        open_alerts = ledger.list_open_alerts()

    print(f"Ledger: {args.db}")
    print(f"Recent runs ({len(runs)}):")
    for run in runs:
        print(
            f"  - {run['run_id']} | {run['started_at']} | {run['source_file']} | "
            f"SKUs={run['items_ingested']} | new={run['alerts_new']} dedup={run['alerts_deduplicated']} | "
            f"avg_margin={run['avg_net_margin_pct']:.2f}%"
        )

    print(f"\nOpen alerts ({len(open_alerts)}):")
    for alert in open_alerts:
        print(
            f"  - [{alert['severity'].upper()}] {alert['alert_type']} | {alert['sku']} ({alert['channel']}) | "
            f"seen={alert['occurrence_count']}x | fp={alert['fingerprint'][:12]}"
        )
    return 0


def _handle_resolve(args: argparse.Namespace) -> int:
    with OpsLedger(args.db) as ledger:
        open_alerts = ledger.list_open_alerts()
        matches = [
            alert["fingerprint"]
            for alert in open_alerts
            if alert["fingerprint"].startswith(args.fingerprint)
        ]
        if not matches:
            print(f"No open alert matched fingerprint prefix '{args.fingerprint}'.", file=sys.stderr)
            return 1
        if len(matches) > 1:
            print(
                f"Ambiguous fingerprint prefix '{args.fingerprint}' matched {len(matches)} alerts; provide more characters.",
                file=sys.stderr,
            )
            return 1

        resolved = ledger.resolve_alert(matches[0])
        if resolved:
            print(f"Resolved alert {matches[0]}")
            return 0
        print(f"Failed to resolve alert {matches[0]}", file=sys.stderr)
        return 1


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    if args.command == "ingest":
        return _handle_ingest(args)
    if args.command == "status":
        return _handle_status(args)
    if args.command == "resolve":
        return _handle_resolve(args)
    parser.error(f"Unknown command: {args.command}")
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
