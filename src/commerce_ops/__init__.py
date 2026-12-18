"""Commerce Ops Autopilot — cross-border e-commerce operations intelligence engine."""

from .analyzer import (
    AnalysisThresholds,
    CommerceOpsAnalyzer,
    OpenAICompatibleRecommendationEngine,
    RecommendationEngine,
    RuleBasedRecommendationEngine,
    build_recommendation_engine,
)
from .ingest import load_catalog_csv, load_orders_csv
from .ledger import OpsLedger
from .models import CatalogItem, OpsAlert, OrderSnapshot, RunSummary
from .reporter import render_json_payload, render_json_string, render_markdown_brief

__all__ = [
    "AnalysisThresholds",
    "CatalogItem",
    "CommerceOpsAnalyzer",
    "OpenAICompatibleRecommendationEngine",
    "OpsAlert",
    "OpsLedger",
    "OrderSnapshot",
    "RecommendationEngine",
    "RuleBasedRecommendationEngine",
    "RunSummary",
    "build_recommendation_engine",
    "load_catalog_csv",
    "load_orders_csv",
    "render_json_payload",
    "render_json_string",
    "render_markdown_brief",
]

__version__ = "0.1.0"
