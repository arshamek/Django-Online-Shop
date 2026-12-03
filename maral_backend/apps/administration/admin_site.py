"""
Registers the administration dashboard and report pages inside the default Django Admin site.

The admin site is not replaced or subclassed: two URL patterns and one app-list entry are added to the existing
`admin.site` (so existing admin pages, permissions and URLs are untouched). The pages are in `admin_views.py` and use the
same services as the API.
"""

from django.contrib import admin
from django.urls import path, reverse

from . import admin_views

DASHBOARD_PERMS = ("accounts.dashboard_view", "accounts.dashboard_finance_view")
REPORT_PERM = "accounts.reports_view"
MONITORING_PERM = "accounts.monitoring_view"


def _entries(request) -> list[dict]:
    user = request.user
    entries = []
    if any(user.has_perm(p) for p in DASHBOARD_PERMS):
        entries.append(("Dashboard", reverse("admin:administration_dashboard")))
    if user.has_perm(REPORT_PERM):
        entries += [
            (title, reverse("admin:administration_report", args=[name]))
            for name, title in admin_views.REPORT_TITLES.items()
        ]
    if user.has_perm(MONITORING_PERM):
        entries.append(("System monitoring", reverse("admin:administration_monitoring")))
    return [
        {
            "name": title,
            "object_name": title.replace(" ", ""),
            "perms": {"view": True},
            "admin_url": url,
            "add_url": None,
            "view_only": True,
        }
        for title, url in entries
    ]


def install() -> None:
    site = admin.site
    if getattr(site, "_administration_installed", False):
        return
    site._administration_installed = True
    original_urls, original_app_list = site.get_urls, site.get_app_list

    def get_urls():
        custom = [
            path(
                "administration/dashboard/",
                site.admin_view(admin_views.dashboard_page),
                name="administration_dashboard",
            ),
            path(
                "administration/monitoring/",
                site.admin_view(admin_views.monitoring_page),
                name="administration_monitoring",
            ),
            path(
                "administration/reports/<slug:name>/",
                site.admin_view(admin_views.report_page),
                name="administration_report",
            ),
        ]
        return custom + original_urls()

    def get_app_list(request, app_label=None):
        app_list = original_app_list(request, app_label)
        if app_label is None:
            entries = _entries(request)
            if entries:
                app_list.insert(
                    0,
                    {
                        "name": "Administration",
                        "app_label": "administration",
                        "app_url": reverse("admin:administration_dashboard"),
                        "has_module_perms": True,
                        "models": entries,
                    },
                )
        return app_list

    site.get_urls, site.get_app_list = get_urls, get_app_list
