from django.urls import path

from . import views

urlpatterns = [
    path("staff/customers/<uuid:customer_id>/notes", views.CustomerNotesView.as_view(), name="staff-customer-notes"),
    path("staff/orders/<uuid:order_id>/notes", views.OrderNotesView.as_view(), name="staff-order-notes"),
]
