"""SQLite-backed immutable ledger for run history, SKU baselines, and deduplicated alerts."""

from __future__ import annotations

import hashlib
import json
import sqlite3
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .models import CatalogItem, OpsAlert, RunSummary


SCHEMA_SQL = """
PRAGMA foreign_keys = ON;
PRAGMA journal_mode = WAL;

CREATE TABLE IF NOT EXISTS runs (
    run_id TEXT PRIMARY KEY,
    started_at TEXT NOT NULL,
    source_file TEXT NOT NULL,
    source_sha256 TEXT NOT NULL,
    items_ingested INTEGER NOT NULL DEFAULT 0,
    alerts_detected INTEGER NOT NULL DEFAULT 0,
    alerts_new INTEGER NOT NULL DEFAULT 0,
    alerts_deduplicated INTEGER NOT NULL DEFAULT 0,
    avg_net_margin_pct REAL NOT NULL DEFAULT 0.0,
    total_inventory_value REAL NOT NULL DEFAULT 0.0
);

CREATE TABLE IF NOT EXISTS sku_snapshots (
    snapshot_id INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id TEXT NOT NULL REFERENCES runs(run_id),
    snapshot_date TEXT NOT NULL,
    sku TEXT NOT NULL,
    title TEXT NOT NULL,
    vendor TEXT NOT NULL,
    channel TEXT NOT NULL,
    currency TEXT NOT NULL,
    list_price REAL NOT NULL,
    cogs REAL NOT NULL,
    shipping_cost REAL NOT NULL,
    platform_fee_pct REAL NOT NULL,
    ad_cpa REAL NOT NULL,
    net_margin_pct REAL NOT NULL,
    inventory_on_hand INTEGER NOT NULL,
    daily_sales_velocity REAL NOT NULL,
    lead_time_days INTEGER NOT NULL,
    recorded_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_sku_snapshots_lookup
    ON sku_snapshots (sku, channel, snapshot_id DESC);

CREATE TABLE IF NOT EXISTS alerts (
    alert_id INTEGER PRIMARY KEY AUTOINCREMENT,
    fingerprint TEXT NOT NULL,
    first_run_id TEXT NOT NULL REFERENCES runs(run_id),
    last_seen_run_id TEXT NOT NULL REFERENCES runs(run_id),
    first_seen_at TEXT NOT NULL,
    last_seen_at TEXT NOT NULL,
    resolved_at TEXT,
    occurrence_count INTEGER NOT NULL DEFAULT 1,
    status TEXT NOT NULL CHECK (status IN ('open', 'resolved')),
    alert_type TEXT NOT NULL,
    severity TEXT NOT NULL,
    sku TEXT NOT NULL,
    vendor TEXT NOT NULL,
    channel TEXT NOT NULL,
    title TEXT NOT NULL,
    metric_name TEXT NOT NULL,
    current_value REAL NOT NULL,
    baseline_value REAL,
    threshold_value REAL NOT NULL,
    summary TEXT NOT NULL,
    root_cause TEXT NOT NULL,
    recommended_action TEXT NOT NULL,
    metadata_json TEXT NOT NULL
);

CREATE UNIQUE INDEX IF NOT EXISTS idx_alerts_open_fingerprint
    ON alerts (fingerprint)
    WHERE status = 'open';

CREATE TABLE IF NOT EXISTS alert_events (
    event_id INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id TEXT REFERENCES runs(run_id),
    fingerprint TEXT NOT NULL,
    event_type TEXT NOT NULL CHECK (event_type IN ('created', 'deduplicated', 'resolved')),
    metric_value REAL,
    recorded_at TEXT NOT NULL
);

CREATE TRIGGER IF NOT EXISTS prevent_sku_snapshots_update
BEFORE UPDATE ON sku_snapshots
BEGIN
    SELECT RAISE(ABORT, 'sku_snapshots ledger is immutable');
END;

CREATE TRIGGER IF NOT EXISTS prevent_sku_snapshots_delete
BEFORE DELETE ON sku_snapshots
BEGIN
    SELECT RAISE(ABORT, 'sku_snapshots ledger is immutable');
END;

CREATE TRIGGER IF NOT EXISTS prevent_alert_events_update
BEFORE UPDATE ON alert_events
BEGIN
    SELECT RAISE(ABORT, 'alert_events ledger is immutable');
END;

CREATE TRIGGER IF NOT EXISTS prevent_alert_events_delete
BEFORE DELETE ON alert_events
BEGIN
    SELECT RAISE(ABORT, 'alert_events ledger is immutable');
END;
"""


@dataclass(frozen=True)
class BaselineSnapshot:
    """Historical SKU snapshot retrieved from the ledger for drift comparison."""

    run_id: str
    snapshot_date: str
    sku: str
    channel: str
    vendor: str
    list_price: float
    cogs: float
    shipping_cost: float
    platform_fee_pct: float
    ad_cpa: float
    net_margin_pct: float
    inventory_on_hand: int
    daily_sales_velocity: float


def compute_alert_fingerprint(
    alert_type: str,
    sku: str,
    vendor: str,
    channel: str,
    condition_key: str,
) -> str:
    """Return a deterministic SHA-256 fingerprint for alert deduplication."""
    canonical = "|".join(
        part.strip().lower() for part in (alert_type, sku, vendor, channel, condition_key)
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


class OpsLedger:
    """Append-only SQLite ledger managing runs, SKU baselines, and deduplicated alerts."""

    def __init__(self, db_path: str | Path) -> None:
        self.db_path = str(db_path)
        if self.db_path != ":memory:":
            Path(self.db_path).parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(self.db_path)
        self._conn.row_factory = sqlite3.Row
        self._init_schema()

    def _init_schema(self) -> None:
        self._conn.executescript(SCHEMA_SQL)
        self._conn.commit()

    def close(self) -> None:
        self._conn.close()

    def __enter__(self) -> OpsLedger:
        return self

    def __exit__(self, *_: object) -> None:
        self.close()

    def start_run(
        self,
        run_id: str,
        started_at: str,
        source_file: str,
        source_sha256: str,
    ) -> None:
        self._conn.execute(
            """
            INSERT INTO runs (run_id, started_at, source_file, source_sha256)
            VALUES (?, ?, ?, ?)
            """,
            (run_id, started_at, source_file, source_sha256),
        )
        self._conn.commit()

    def finalize_run(self, summary: RunSummary) -> None:
        self._conn.execute(
            """
            UPDATE runs
            SET items_ingested = ?,
                alerts_detected = ?,
                alerts_new = ?,
                alerts_deduplicated = ?,
                avg_net_margin_pct = ?,
                total_inventory_value = ?
            WHERE run_id = ?
            """,
            (
                summary.items_ingested,
                summary.alerts_detected,
                summary.alerts_new,
                summary.alerts_deduplicated,
                summary.avg_net_margin_pct,
                summary.total_inventory_value,
                summary.run_id,
            ),
        )
        self._conn.commit()

    def get_latest_baseline(
        self,
        sku: str,
        channel: str,
        exclude_run_id: str | None = None,
    ) -> BaselineSnapshot | None:
        """Fetch the most recent historical snapshot for a SKU/channel prior to the current run."""
        if exclude_run_id:
            row = self._conn.execute(
                """
                SELECT run_id, snapshot_date, sku, channel, vendor, list_price, cogs,
                       shipping_cost, platform_fee_pct, ad_cpa, net_margin_pct,
                       inventory_on_hand, daily_sales_velocity
                FROM sku_snapshots
                WHERE sku = ? AND channel = ? AND run_id != ?
                ORDER BY snapshot_id DESC
                LIMIT 1
                """,
                (sku, channel, exclude_run_id),
            ).fetchone()
        else:
            row = self._conn.execute(
                """
                SELECT run_id, snapshot_date, sku, channel, vendor, list_price, cogs,
                       shipping_cost, platform_fee_pct, ad_cpa, net_margin_pct,
                       inventory_on_hand, daily_sales_velocity
                FROM sku_snapshots
                WHERE sku = ? AND channel = ?
                ORDER BY snapshot_id DESC
                LIMIT 1
                """,
                (sku, channel),
            ).fetchone()

        if row is None:
            return None

        return BaselineSnapshot(
            run_id=row["run_id"],
            snapshot_date=row["snapshot_date"],
            sku=row["sku"],
            channel=row["channel"],
            vendor=row["vendor"],
            list_price=float(row["list_price"]),
            cogs=float(row["cogs"]),
            shipping_cost=float(row["shipping_cost"]),
            platform_fee_pct=float(row["platform_fee_pct"]),
            ad_cpa=float(row["ad_cpa"]),
            net_margin_pct=float(row["net_margin_pct"]),
            inventory_on_hand=int(row["inventory_on_hand"]),
            daily_sales_velocity=float(row["daily_sales_velocity"]),
        )

    def record_snapshot(self, run_id: str, item: CatalogItem, recorded_at: str | None = None) -> None:
        """Append an immutable SKU snapshot row."""
        ts = recorded_at or _utc_now_iso()
        self._conn.execute(
            """
            INSERT INTO sku_snapshots (
                run_id, snapshot_date, sku, title, vendor, channel, currency,
                list_price, cogs, shipping_cost, platform_fee_pct, ad_cpa,
                net_margin_pct, inventory_on_hand, daily_sales_velocity,
                lead_time_days, recorded_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                run_id,
                item.snapshot_date,
                item.sku,
                item.title,
                item.vendor,
                item.channel,
                item.currency,
                item.list_price,
                item.cogs,
                item.shipping_cost,
                item.platform_fee_pct,
                item.ad_cpa,
                item.net_margin_pct,
                item.inventory_on_hand,
                item.daily_sales_velocity,
                item.lead_time_days,
                ts,
            ),
        )
        self._conn.commit()

    def record_alert(self, run_id: str, alert: OpsAlert) -> tuple[bool, int]:
        """Insert a new alert or deduplicate against an existing open alert fingerprint.

        Returns:
            (is_new, occurrence_count)
        """
        existing = self._conn.execute(
            """
            SELECT alert_id, occurrence_count
            FROM alerts
            WHERE fingerprint = ? AND status = 'open'
            """,
            (alert.fingerprint,),
        ).fetchone()

        if existing is not None:
            new_count = int(existing["occurrence_count"]) + 1
            self._conn.execute(
                """
                UPDATE alerts
                SET last_seen_run_id = ?,
                    last_seen_at = ?,
                    occurrence_count = ?,
                    current_value = ?,
                    summary = ?,
                    root_cause = ?,
                    recommended_action = ?,
                    metadata_json = ?
                WHERE alert_id = ?
                """,
                (
                    run_id,
                    alert.detected_at,
                    new_count,
                    alert.current_value,
                    alert.summary,
                    alert.root_cause,
                    alert.recommended_action,
                    json.dumps(alert.metadata, sort_keys=True),
                    existing["alert_id"],
                ),
            )
            self._conn.execute(
                """
                INSERT INTO alert_events (run_id, fingerprint, event_type, metric_value, recorded_at)
                VALUES (?, ?, 'deduplicated', ?, ?)
                """,
                (run_id, alert.fingerprint, alert.current_value, alert.detected_at),
            )
            self._conn.commit()
            return False, new_count

        self._conn.execute(
            """
            INSERT INTO alerts (
                fingerprint, first_run_id, last_seen_run_id, first_seen_at, last_seen_at,
                occurrence_count, status, alert_type, severity, sku, vendor, channel,
                title, metric_name, current_value, baseline_value, threshold_value,
                summary, root_cause, recommended_action, metadata_json
            ) VALUES (?, ?, ?, ?, ?, 1, 'open', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                alert.fingerprint,
                run_id,
                run_id,
                alert.detected_at,
                alert.detected_at,
                alert.alert_type,
                alert.severity,
                alert.sku,
                alert.vendor,
                alert.channel,
                alert.title,
                alert.metric_name,
                alert.current_value,
                alert.baseline_value,
                alert.threshold_value,
                alert.summary,
                alert.root_cause,
                alert.recommended_action,
                json.dumps(alert.metadata, sort_keys=True),
            ),
        )
        self._conn.execute(
            """
            INSERT INTO alert_events (run_id, fingerprint, event_type, metric_value, recorded_at)
            VALUES (?, ?, 'created', ?, ?)
            """,
            (run_id, alert.fingerprint, alert.current_value, alert.detected_at),
        )
        self._conn.commit()
        return True, 1

    def resolve_alert(self, fingerprint: str, run_id: str | None = None) -> bool:
        """Mark an open alert as resolved and record an immutable resolution event."""
        ts = _utc_now_iso()
        cursor = self._conn.execute(
            """
            UPDATE alerts
            SET status = 'resolved',
                resolved_at = ?
            WHERE fingerprint = ? AND status = 'open'
            """,
            (ts, fingerprint),
        )
        if cursor.rowcount == 0:
            return False

        self._conn.execute(
            """
            INSERT INTO alert_events (run_id, fingerprint, event_type, metric_value, recorded_at)
            VALUES (?, ?, 'resolved', NULL, ?)
            """,
            (run_id, fingerprint, ts),
        )
        self._conn.commit()
        return True

    def list_open_alerts(self) -> list[dict[str, Any]]:
        rows = self._conn.execute(
            """
            SELECT fingerprint, alert_type, severity, sku, vendor, channel, title,
                   metric_name, current_value, baseline_value, threshold_value,
                   occurrence_count, first_seen_at, last_seen_at, root_cause, recommended_action
            FROM alerts
            WHERE status = 'open'
            ORDER BY
                CASE severity WHEN 'critical' THEN 0 WHEN 'high' THEN 1 ELSE 2 END,
                last_seen_at DESC
            """
        ).fetchall()
        return [dict(row) for row in rows]

    def get_run_history(self, limit: int = 10) -> list[dict[str, Any]]:
        rows = self._conn.execute(
            """
            SELECT run_id, started_at, source_file, items_ingested,
                   alerts_detected, alerts_new, alerts_deduplicated,
                   avg_net_margin_pct, total_inventory_value
            FROM runs
            ORDER BY started_at DESC, rowid DESC
            LIMIT ?
            """,
            (limit,),
        ).fetchall()
        return [dict(row) for row in rows]

    def get_alert_events(self, fingerprint: str | None = None) -> list[dict[str, Any]]:
        if fingerprint:
            rows = self._conn.execute(
                """
                SELECT event_id, run_id, fingerprint, event_type, metric_value, recorded_at
                FROM alert_events
                WHERE fingerprint = ?
                ORDER BY event_id ASC
                """,
                (fingerprint,),
            ).fetchall()
        else:
            rows = self._conn.execute(
                """
                SELECT event_id, run_id, fingerprint, event_type, metric_value, recorded_at
                FROM alert_events
                ORDER BY event_id ASC
                """
            ).fetchall()
        return [dict(row) for row in rows]
