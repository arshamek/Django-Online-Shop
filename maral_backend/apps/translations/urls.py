from django.urls import path

from .views import center as c
from .views import staff as v

urlpatterns = [
    path("staff/translations/summary", v.SummaryView.as_view(), name="staff-translation-summary"),
    path("staff/translations/items", c.TranslationItemsView.as_view(), name="staff-translation-items"),
    path("staff/translations/gaps", c.TranslationGapsView.as_view(), name="staff-translation-gaps"),
    path("staff/translations/languages", c.TranslationLanguagesView.as_view(), name="staff-translation-languages"),
    path("staff/translations/bulk-approve", c.TranslationBulkApproveView.as_view(), name="staff-translation-bulk-approve"),
    path(
        "staff/translations/items/<uuid:id>/<str:language>",
        c.TranslationDetailView.as_view(),
        name="staff-translation-detail",
    ),
    path(
        "staff/translations/items/<uuid:id>/<str:language>/reject",
        c.TranslationRejectView.as_view(),
        name="staff-translation-reject",
    ),
    path(
        "staff/translations/items/<uuid:id>/<str:language>/history",
        c.TranslationHistoryView.as_view(),
        name="staff-translation-history",
    ),
    path("staff/translations/jobs", v.JobListView.as_view(), name="staff-translation-jobs"),
    path("staff/translations/jobs/<int:pk>", v.JobDetailView.as_view(), name="staff-translation-job"),
    path("staff/translations/jobs/<int:pk>/retry", v.JobRetryView.as_view(), name="staff-translation-job-retry"),
    path("staff/translations/products/<uuid:id>", v.ProductStatusView.as_view(), name="staff-translation-product"),
    path(
        "staff/translations/products/<uuid:id>/<str:language>",
        v.CorrectionView.as_view(),
        name="staff-translation-correct",
    ),
    path(
        "staff/translations/products/<uuid:id>/<str:language>/approve",
        v.ApproveView.as_view(),
        name="staff-translation-approve",
    ),
]
