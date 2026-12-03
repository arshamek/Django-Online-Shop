from django import forms
from django.contrib import admin

from apps.audit import services as audit

from . import services
from .models import SupportNote


class SupportNoteForm(forms.ModelForm):
    class Meta:
        model = SupportNote
        fields = ("customer", "order", "body")

    def clean_body(self):
        from apps.common.exceptions import BusinessRuleViolation

        try:
            return services.clean_body(self.cleaned_data.get("body"))
        except BusinessRuleViolation as exc:
            raise forms.ValidationError(str(exc.detail if hasattr(exc, "detail") else exc)) from None

    def clean(self):
        from apps.common.exceptions import BusinessRuleViolation

        cleaned = super().clean()
        customer, order = cleaned.get("customer"), cleaned.get("order")
        if customer is not None:
            try:
                services.validate_target(customer, order)
            except BusinessRuleViolation as exc:
                raise forms.ValidationError(str(exc.detail if hasattr(exc, "detail") else exc)) from None
        return cleaned


@admin.register(SupportNote)
class SupportNoteAdmin(admin.ModelAdmin):
    """Internal, append-only. Staff with `support_notes_view` read, `support_notes_manage` add; nobody edits or deletes."""

    form = SupportNoteForm
    list_display = ("created_at", "customer", "order", "author")
    list_select_related = ("customer", "order", "author")
    raw_id_fields = ("customer", "order")
    search_fields = ("customer__email", "customer__phone", "order__code")
    date_hierarchy = "created_at"

    def has_module_permission(self, request):
        return request.user.is_active and request.user.has_perm(services.VIEW_PERMISSION)

    def has_view_permission(self, request, obj=None):
        return request.user.is_active and request.user.has_perm(services.VIEW_PERMISSION)

    def has_add_permission(self, request):
        return request.user.is_active and request.user.has_perm(services.MANAGE_PERMISSION)

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False

    def save_model(self, request, obj, form, change):  # runs inside the admin's atomic change view
        obj.author = request.user
        obj.author_public_id = getattr(request.user, "public_id", None)
        super().save_model(request, obj, form, change)
        audit.record(
            "support.note.created",
            request=request,
            actor=request.user,
            target=obj,
            customer=str(obj.customer.public_id),
            order=obj.order.code if obj.order else "",
            length=len(obj.body),
            via="django_admin",
        )
