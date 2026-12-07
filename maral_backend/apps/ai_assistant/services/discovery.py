"""
Unified product discovery. One entry point, separate source adapters:

  maral              -> sources.internal   (Maral's own catalogue, live DB)
  trendyol / namshi  -> sources.snapshots  (previously imported listings)
  trendyol / namshi  -> sources.web_index  (Brave-indexed public links; no direct site crawling)

A source failure never aborts the search: other sources still answer and the failure is disclosed in
`provider_status`. Web-index results contain links/snippets only; they do not verify price, stock or variants.
"""

import logging
from dataclasses import dataclass, field

from ..constants import ALL_SOURCES, EXTERNAL_SOURCES, SOURCE_MARAL, ProviderStatus
from . import pricing_estimate
from .recommend import rank
from .sources import internal, snapshots
from .sources.base import Candidate, SearchSpec, SourceReport
from .sources.web_index import search as search_web_index

logger = logging.getLogger(__name__)


@dataclass
class DiscoveryResult:
    candidates: list = field(default_factory=list)
    reports: list = field(default_factory=list)
    relaxed: list = field(default_factory=list)
    spec: SearchSpec | None = None

    @property
    def products(self) -> list:
        return [c.data for c in self.candidates]


def _dedupe(internal_found: list, external_found: list) -> list:
    """Only snapshots explicitly matched to an internal product are folded into that product."""
    by_pk = {c.pk: c for c in internal_found}
    kept = []
    for cand in external_found:
        target = by_pk.get(cand.canonical_product_id) if cand.canonical_product_id else None
        if target is not None:
            target.data.setdefault("also_listed_at", []).append(
                {
                    "source": cand.source,
                    "ref": cand.data["ref"],
                    "kind": cand.data["kind"],
                    "estimated_maral_price": cand.data["prices"]["estimated_maral"],
                }
            )
            continue
        kept.append(cand)
    return kept


def _merge_external_reports(snapshot_report: SourceReport, index_report: SourceReport) -> SourceReport:
    """Keep one visible status row per marketplace while reporting both discovery methods."""
    if index_report.searched:
        details = []
        if snapshot_report.snapshot_status == ProviderStatus.AVAILABLE:
            details.append("Previously imported marketplace snapshots were also searched.")
        details.append(index_report.detail)
        return SourceReport(
            source=index_report.source,
            status=ProviderStatus.AVAILABLE,
            detail=" ".join(part for part in details if part),
            mode="web_search_index",
            searched=True,
            result_count=0,
            live_search="search_index",
            live_search_status=ProviderStatus.AVAILABLE,
            snapshot_status=snapshot_report.snapshot_status,
            relaxed=sorted(set(snapshot_report.relaxed) | set(index_report.relaxed)),
            excluded_no_price=snapshot_report.excluded_no_price,
        )

    # Do not replace an existing source authorisation/capability diagnosis just because
    # the optional web-index API key is absent. A real provider failure takes precedence.
    if index_report.status != ProviderStatus.NOT_CONFIGURED:
        snapshot_report.live_search_status = index_report.status
        if index_report.status in (
            ProviderStatus.AUTHORIZATION_REQUIRED,
            ProviderStatus.TEMPORARILY_UNAVAILABLE,
            ProviderStatus.RATE_LIMITED,
            ProviderStatus.ERROR,
        ):
            snapshot_report.status = index_report.status
    if index_report.detail:
        snapshot_report.detail = " ".join(
            part for part in (snapshot_report.detail, index_report.detail) if part
        )
    return snapshot_report


def discover(spec: SearchSpec, ctx, config) -> DiscoveryResult:
    result = DiscoveryResult(spec=spec)
    limit = config.max_results
    requested = [s for s in (spec.sources or ALL_SOURCES) if s in ALL_SOURCES]
    internal_found: list[Candidate] = []
    external_found: list[Candidate] = []
    rule_set = None
    if any(s in EXTERNAL_SOURCES for s in requested):
        try:
            rule_set = pricing_estimate.active_rule_set()
        except Exception:  # noqa: BLE001 - pricing problems must not break discovery
            logger.exception("ai: could not load the pricing rule set")

    for code in requested:
        if code not in config.enabled_sources:
            result.reports.append(
                SourceReport(
                    source=code, status=ProviderStatus.NOT_CONFIGURED, detail="This source is disabled by staff."
                )
            )
            continue
        if code == SOURCE_MARAL:
            try:
                found, relaxed = internal.search(spec, ctx, limit)
                internal_found = found
                report = SourceReport(
                    source=code,
                    status=ProviderStatus.AVAILABLE,
                    mode="internal_catalog",
                    searched=True,
                    result_count=len(found),
                    live_search="n/a",
                    relaxed=relaxed,
                )
                result.relaxed = sorted(set(result.relaxed) | set(relaxed))
            except Exception:  # noqa: BLE001
                logger.exception("ai: internal catalogue search failed")
                report = SourceReport(
                    source=code,
                    status=ProviderStatus.ERROR,
                    detail="The internal catalogue search failed.",
                    mode="internal_catalog",
                )
            result.reports.append(report)
            continue

        try:
            snapshot_found, snapshot_report = snapshots.search(
                spec, code=code, config=config, rule_set=rule_set, limit=limit
            )
            external_found.extend(snapshot_found)
            result.relaxed = sorted(set(result.relaxed) | set(snapshot_report.relaxed))
        except Exception:  # noqa: BLE001
            logger.exception("ai: snapshot search failed for %s", code)
            snapshot_report = SourceReport(
                source=code,
                status=ProviderStatus.ERROR,
                detail="Searching stored marketplace snapshots failed.",
                mode="imported_snapshot",
            )

        try:
            web_found, index_report = search_web_index(spec, code=code, limit=limit)
            external_found.extend(web_found)
        except Exception:  # noqa: BLE001
            logger.exception("ai: web-index search failed for %s", code)
            index_report = SourceReport(
                source=code,
                status=ProviderStatus.ERROR,
                detail="Searching the web index failed.",
                mode="web_search_index",
                live_search_status=ProviderStatus.ERROR,
            )

        report = _merge_external_reports(snapshot_report, index_report)
        result.relaxed = sorted(set(result.relaxed) | set(report.relaxed))
        result.reports.append(report)

    kept_external = _dedupe(internal_found, external_found)
    ranked = rank(internal_found + kept_external, spec)[:limit]
    result.candidates = ranked

    counts: dict[str, int] = {}
    for cand in ranked:
        counts[cand.source] = counts.get(cand.source, 0) + 1
    for report in result.reports:
        report.result_count = counts.get(report.source, 0) if report.searched else 0
    return result
