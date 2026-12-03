"""Django Admin pages for the dashboard and reports. They call the SAME services as the API (no second calculation)."""

import json
from datetime import date, datetime

from django.contrib import admin
from django.core.exceptions import PermissionDenied
from django.core.paginator import Paginator
from django.http import Http404
from django.template.response import TemplateResponse

from apps.common.exceptions import DomainError

from .periods import parse_range
from .services import dashboard, finance, monitoring, reports

PAGE_SIZE = 50
REPORT_TITLES = {
    "revenue": "Revenue report",
    "orders": "Order report",
    "product-profitability": "Product profitability",
    "currency-exposure": "Currency exposure",
    "payments": "Payment report",
    "refunds": "Refund report",
    "shipping-costs": "Shipping cost report",
}


# --------------------------------------------------------------------------------------- rendering helpers
def _cell(value) -> str:
    if value is None:
        return "—"
    if isinstance(value, (datetime, date)):
        return value.isoformat(sep=" ", timespec="seconds") if isinstance(value, datetime) else value.isoformat()
    if isinstance(value, (dict, list)):
        return json.dumps(value, ensure_ascii=False, default=str)
    return str(value)


def _flatten(prefix: str, value: dict):
    for key, item in value.items():
        path = f"{prefix} › {key}" if prefix else str(key)
        if isinstance(item, dict):
            yield from _flatten(path, item)
        elif isinstance(item, list):
            yield path, _cell(item)
        else:
            yield path, _cell(item)


def to_sections(payload: dict) -> list[dict]:
    """Turn a nested payload into admin tables: scalars -> key/value table, list of dicts -> table."""
    scalars = {k: v for k, v in payload.items() if not isinstance(v, (dict, list))}
    sections = (
        [{"title": "Overview", "kind": "kv", "rows": [(k, _cell(v)) for k, v in scalars.items()]}] if scalars else []
    )
    for key, value in payload.items():
        if isinstance(value, dict):
            sections.append({"title": str(key), "kind": "kv", "rows": list(_flatten("", value))})
        elif isinstance(value, list) and value and all(isinstance(r, dict) for r in value):
            columns = list(dict.fromkeys(c for r in value for c in r))
            sections.append(
                {
                    "title": str(key),
                    "kind": "table",
                    "columns": columns,
                    "rows": [[_cell(r.get(c)) for c in columns] for r in value],
                }
            )
        elif isinstance(value, list):
            sections.append(
                {"title": str(key), "kind": "kv", "rows": [("(none)" if not value else "values", _cell(value))]}
            )
    return sections


def _render(
    request,
    title: str,
    sections: list[dict],
    rng=None,
    error: str = "",
    pager=None,
    report: str = "",
    monitoring_page=False,
):
    context = {
        **admin.site.each_context(request),
        "title": title,
        "sections": sections,
        "error": error,
        "date_from": request.GET.get("date_from") or (rng.date_from.isoformat() if rng else ""),
        "date_to": request.GET.get("date_to") or (rng.date_to.isoformat() if rng else ""),
        "pager": pager,
        "report": report,
        "monitoring_page": monitoring_page,
        "extra_query": "&".join(f"{k}={v}" for k, v in request.GET.items() if k != "page"),
    }
    return TemplateResponse(request, "administration/page.html", context)


def _range_or_error(request):
    try:
        return parse_range(request.GET), ""
    except DomainError as exc:
        return None, str(exc.detail)


# ------------------------------------------------------------------------------------------------- pages
def dashboard_page(request):
    user = request.user
    operational, financial = user.has_perm("accounts.dashboard_view"), user.has_perm("accounts.dashboard_finance_view")
    if not (operational or financial):
        raise PermissionDenied
    rng, error = _range_or_error(request)
    if rng is None:
        return _render(request, "Dashboard", [], error=error)
    sections: list[dict] = []
    if operational:
        sections += to_sections(dashboard.operational(rng))
    if financial:  # a separate permission: general dashboard access never reveals money
        sections += [{**s, "title": f"Financial › {s['title']}"} for s in to_sections(dashboard.financial(rng))]
    return _render(request, "Dashboard", sections, rng)


def monitoring_page(request):
    """System monitoring: the same service as the API. Worker ping only on request (?probe_workers=true)."""
    if not request.user.has_perm("accounts.monitoring_view"):
        raise PermissionDenied
    probe = str(request.GET.get("probe_workers", "")).lower() in {"1", "true", "yes"}
    payload = monitoring.overview(probe_workers=probe)
    sections = []
    for name in monitoring.SECTIONS:
        sections += [{**s, "title": f"{name} › {s['title']}"} for s in to_sections(payload[name])]
    return _render(request, "System monitoring", sections, monitoring_page=True)


def _paginated(request, queryset, rows, summary):
    paginator = Paginator(queryset, PAGE_SIZE)
    page = paginator.get_page(request.GET.get("page"))
    return {"summary": summary, "results": rows(page.object_list)}, {
        "number": page.number,
        "pages": paginator.num_pages,
        "total": paginator.count,
    }


def report_page(request, name):
    if name not in REPORT_TITLES:
        raise Http404
    if not request.user.has_perm("accounts.reports_view"):
        raise PermissionDenied
    rng, error = _range_or_error(request)
    title = REPORT_TITLES[name]
    if rng is None:
        return _render(request, title, [], error=error, report=name)
    params, pager = request.GET, None
    try:
        if name == "revenue":
            payload = reports.revenue_report(rng, params)
        elif name == "orders":
            qs = reports.orders_queryset(rng, params)
            payload, pager = _paginated(
                request,
                reports.orders_page_queryset(qs),
                lambda p: [reports.order_row(o) for o in p],
                reports.orders_summary(qs),
            )
        elif name == "product-profitability":
            payload, pager = _paginated(
                request,
                reports.profitability_queryset(rng, params),
                lambda p: reports.profitability_rows(list(p), rng),
                {"profit": finance.profit_summary(rng, params.get("order_type") or None)},
            )
        elif name == "currency-exposure":
            payload = reports.currency_exposure_report(rng)
        elif name == "payments":
            payload = reports.payments_report(rng)
        elif name == "refunds":
            qs = reports.refunds_queryset(rng, params)
            payload, pager = _paginated(
                request, qs, lambda p: [reports.refund_row(r) for r in p], reports.refunds_summary(rng, qs)
            )
        else:
            payload = reports.shipping_report(rng)
    except DomainError as exc:
        return _render(request, title, [], rng, error=str(exc.detail), report=name)
    payload.pop("report", None)
    return _render(request, title, to_sections(payload), rng, pager=pager, report=name)
