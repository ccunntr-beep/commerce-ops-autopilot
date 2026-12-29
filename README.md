# Commerce Ops Autopilot

> **Live Demo (Zero Setup · Runs in Browser):** https://ccunntr-beep.github.io/commerce-ops-autopilot/
> Upload or paste your own CSV (or pick the built-in e-commerce / SMB procurement samples) to run margin-erosion checks, supplier price-drift alerts, SHA-256 deduplication, and executive action briefs directly in your browser.

![Commerce Ops Autopilot Live Demo](docs/preview.png)

---

An automated cross-border e-commerce operations intelligence engine built with zero external runtime dependencies (Python 3 standard library + SQLite).

It ingests multi-vendor catalog and order feeds, detects net margin erosion, supplier cost spikes, channel price drift, and days-of-inventory (DOI) stockout risks against historical baselines, deduplicates anomalies in an immutable SQLite ledger using SHA-256 fingerprints, and outputs executive Markdown action briefs alongside structured JSON webhook payloads.

## Pipeline Architecture

```mermaid
flowchart LR
    A["Vendor Catalog CSV + Optional Orders CSV"] --> B["Typed Feed Ingestion & Validation"]
    B --> C["Deterministic Anomaly Engine"]
    D[("Immutable SQLite Ledger<br/>runs / sku_snapshots / alerts / alert_events")] -->|Historical Baseline| C
    C -->|Append Snapshot| D
    C --> E["Pluggable RecommendationEngine<br/>Rule-Based Default / Optional LLM Hook"]
    E --> F["SHA-256 Fingerprint Deduplication"]
    F -->|Create or Deduplicate Event| D
    F --> G["Markdown Executive Brief"]
    F --> H["Structured JSON & Slack Webhook Payload"]
```

## Core Capabilities

- **True Unit-Economics Margin Erosion Detection:** Evaluates net contribution margin after COGS, shipping, marketplace fee %, and paid acquisition CPA (optionally enriched with live order telemetry).
- **Day-over-Day Supplier Cost & Price Drift:** Compares every incoming SKU/channel snapshot against its previous immutable baseline stored in SQLite to surface vendor invoice hikes and unintended channel repricer drops.
- **Lead-Time-Aware Stockout Risk (DOI):** Computes Days of Inventory against vendor lead time plus configurable safety buffers, recommending exact replenishment PO quantities and ad-pacing throttles.
- **Immutable SQLite Ledger & SHA-256 Deduplication:** Enforces append-only snapshot/audit tables via SQLite triggers and prevents alert fatigue using a partial unique index (`WHERE status = 'open'`) on deterministic SHA-256 fingerprints.
- **Pluggable Root-Cause Classification:** Ships with an auditable deterministic `RuleBasedRecommendationEngine` (exact break-even price and max CPA math) and an optional OpenAI-compatible HTTP LLM hook (`--use-llm`) with automatic fallback.
- **Executive Briefs & Webhook Payloads:** Emits scannable Markdown briefs and schema-versioned JSON payloads with pre-formatted Slack/webhook blocks.

## Quickstart

Requires Python 3.10+. No third-party packages required.

```bash
# Day 1: establish historical baselines and detect initial anomalies
PYTHONPATH=src python3 -m commerce_ops.cli ingest \
  --input examples/sample_catalog.csv \
  --db data/ops.db \
  --out brief.md

# Day 2: detect day-over-day COGS spikes, price drops, and stockout surges
# while deduplicating ongoing unresolved Day 1 alerts
PYTHONPATH=src python3 -m commerce_ops.cli ingest \
  --input examples/sample_catalog_day2.csv \
  --db data/ops.db \
  --out brief.md \
  --json-out brief.json \
  --include-deduplicated

# Inspect run history and open ledger alerts
PYTHONPATH=src python3 -m commerce_ops.cli status --db data/ops.db

# Resolve an alert by fingerprint prefix once remediated
PYTHONPATH=src python3 -m commerce_ops.cli resolve --db data/ops.db --fingerprint <prefix>
```

Or install in editable mode to expose the `commerce-ops` console entrypoint:

```bash
pip install -e .
commerce-ops ingest --input examples/sample_catalog.csv --db data/ops.db --out brief.md
```

## Sample Generated Executive Brief (Day 2)

```markdown
# Commerce Operations Executive Brief

## Portfolio Snapshot

| KPI | Value |
| --- | ---: |
| SKUs Scanned | 8 |
| Average Net Margin | 24.36% |
| Total Inventory Cost Value | $46,998.20 |
| Total Anomalies Detected | 8 |
| New Actionable Alerts | 6 |
| Deduplicated (Already Open) | 2 |
| New Severity Breakdown | 3 Critical / 2 High / 1 Medium |

## New Actionable Alerts

| Severity | Type | SKU | Channel | Vendor | Signal | Fingerprint |
| --- | --- | --- | --- | --- | ---: | --- |
| **CRITICAL** | Supplier Cost Spike | `AC-101` | Amazon-US | Dongguan VoltCraft | +23.6% | `81d73eef71` |
| **CRITICAL** | Margin Erosion | `AC-204` | Amazon-US | Shenzhen Apex Acoustics | 4.6% | `1ee0aaa92e` |
| **CRITICAL** | Stockout Risk | `KT-615` | Amazon-US | Shenzhen BrewSense | 6.6 days | `e2c7b67d7f` |
| **HIGH** | Price Drift | `AC-204` | Amazon-US | Shenzhen Apex Acoustics | -19.1% | `1f43d83ea2` |
| **HIGH** | Supplier Cost Spike | `LT-809` | Shopify-US | Guangzhou LumaTech | +12.9% | `89edbf90aa` |
| **MEDIUM** | Margin Erosion | `AC-101` | Amazon-US | Dongguan VoltCraft | 13.3% | `a5a49c7214` |

### Root-Cause Triage & Recommended Actions

#### [CRITICAL] Margin Erosion — `AC-204` (ANC Fold-Flat Wireless Headphones)
- **Channel / Vendor:** Amazon-US / Shenzhen Apex Acoustics
- **Signal:** AC-204 (Amazon-US) net margin dropped to 4.6% (USD 3.30/unit), below 15.0% floor.
- **Root Cause:** Net margin compressed to 4.6% (USD 3.30/unit): list price fell -USD 17.00 (USD 89.00 -> USD 72.00); ad CPA rose +USD 8.00 (USD 16.50 -> USD 24.50).
- **Recommended Action:** Raise Amazon-US list price toward USD 82.71 or cap paid ad CPA at USD 17.00 to restore a 15% net margin.

#### [CRITICAL] Stockout Risk — `KT-615` (Precision Digital Coffee Scale)
- **Channel / Vendor:** Amazon-US / Shenzhen BrewSense
- **Signal:** KT-615 (Amazon-US) has 6.6 DOI (210 units) vs 18d lead time (+7d buffer).
- **Root Cause:** Only 210 units on hand (6.6 DOI at 32.0 units/day) against a 18-day vendor lead time from Shenzhen BrewSense.
- **Recommended Action:** Issue expedited PO for 1,326 units to Shenzhen BrewSense today and throttle Amazon-US ad spend by 30-50% to avoid an estimated 11-day stockout gap.

## Deduplicated Ongoing Anomalies

_2 already-open anomaly(ies) matched existing SHA-256 ledger fingerprints and were suppressed from repeat escalation._

| Severity | Type | SKU | Channel | Signal | Seen Count | Fingerprint |
| --- | --- | --- | --- | ---: | ---: | --- |
| HIGH | Stockout Risk | `TR-512` | Shopify-UK | 12.0 days | 2x | `0e7bdc9cb7` |
| MEDIUM | Margin Erosion | `DK-310` | Shopify-US | 13.4% | 2x | `33fe10565f` |
```

## CLI Configuration & Optional LLM Hook

### Threshold Flags (`ingest`)

| Flag | Default | Description |
| --- | --- | --- |
| `--input` | required | Multi-vendor catalog CSV snapshot path |
| `--orders` | none | Optional order/refund telemetry CSV path |
| `--db` | `data/ops.db` | SQLite ledger database path |
| `--out` | `brief.md` | Markdown output path (`-` for stdout) |
| `--json-out` | none | Optional structured JSON webhook output path |
| `--min-margin` | `15.0` | Minimum acceptable net margin percentage |
| `--cogs-drift` | `8.0` | Supplier COGS spike % vs baseline |
| `--price-drift` | `10.0` | Channel list price drift % vs baseline |
| `--doi-buffer` | `7.0` | Safety buffer days added to vendor lead time |
| `--use-llm` | `false` | Enable optional LLM root-cause classification |
| `--include-deduplicated` | `false` | Render compact table of suppressed duplicates |

### Optional LLM Hook Environment Variables

When `--use-llm` is passed, the engine uses an OpenAI-compatible Chat Completions endpoint over Python's stdlib `urllib.request`. If credentials are unset or a network/parsing failure occurs, it automatically falls back to `RuleBasedRecommendationEngine` so daily pipelines never block.

```bash
export COMMERCE_OPS_LLM_API_KEY="sk-..."
export COMMERCE_OPS_LLM_API_URL="https://api.openai.com/v1/chat/completions"
export COMMERCE_OPS_LLM_MODEL="gpt-4o-mini"
```

## Architecture Decisions

1. **Deterministic Detection, Pluggable Narrative:** Financial math (unit contribution margin, supplier cost deltas, DOI coverage) is strictly deterministic and unit-tested. LLMs are isolated behind the `RecommendationEngine` interface strictly for optional natural-language triage enrichment.
2. **Database-Enforced Immutability:** `sku_snapshots` and `alert_events` carry SQLite `BEFORE UPDATE` and `BEFORE DELETE` triggers (`RAISE(ABORT, ...)`), ensuring historical cost baselines and alert lifecycles cannot be silently overwritten.
3. **Partial Unique Index for Alert Deduplication:** `CREATE UNIQUE INDEX idx_alerts_open_fingerprint ON alerts (fingerprint) WHERE status = 'open'` guarantees at most one open alert per anomaly condition, while allowing resolved anomalies to open a fresh record if the issue recurs later.
4. **Zero-Dependency Portability:** Relying solely on Python's standard library makes the pipeline trivial to drop into cron jobs, GitHub Actions, or air-gapped containers without dependency drift.

## Project Layout

```text
commerce-ops-autopilot/
├── .github/workflows/ci.yml
├── examples/
│   ├── sample_catalog.csv
│   └── sample_catalog_day2.csv
├── src/commerce_ops/
│   ├── __init__.py
│   ├── analyzer.py      # Deterministic detectors + pluggable RecommendationEngine
│   ├── cli.py           # ingest / status / resolve CLI commands
│   ├── ingest.py        # Validated CSV loaders for catalog & order feeds
│   ├── ledger.py        # Immutable SQLite ledger + SHA-256 deduplication
│   ├── models.py        # Typed domain dataclasses & unit-economics math
│   └── reporter.py      # Markdown executive brief & JSON webhook renderers
├── tests/
│   ├── test_analyzer_and_ledger.py
│   ├── test_models_and_ingest.py
│   └── test_reporter_and_cli.py
├── LICENSE
└── pyproject.toml
```

## Running Tests

```bash
PYTHONPATH=src python3 -m unittest discover -s tests -v
```

## License

MIT License — see [LICENSE](LICENSE).
