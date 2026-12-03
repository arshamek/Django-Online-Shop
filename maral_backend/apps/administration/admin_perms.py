"""
Django Admin bases for money and order data. The admin enforces the SAME permissions as the staff API:

* looking needs the matching `accounts.*` permission (not Django's per-model view permission, which no role holds),
* nothing here can be added, changed or deleted: these records change only through the services (state machine,
  payment/refund services, pricing service), which validate, audit and keep history.
"""

from django.contrib import admin


class StaffViewOnlyAdmin(admin.ModelAdmin):
    """Read-only model admin gated by `view_permission` (an `accounts.<codename>` string)."""

    view_permission = ""

    def has_module_permission(self, request):
        return bool(request.user.is_active and request.user.is_staff and request.user.has_perm(self.view_permission))

    def has_view_permission(self, request, obj=None):
        return self.has_module_permission(request)

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


class StaffViewOnlyInline(admin.TabularInline):
    """Read-only inline gated by `view_permission`."""

    view_permission = ""
    extra = 0
    can_delete = False
    show_change_link = False

    def has_view_permission(self, request, obj=None):
        return bool(request.user.is_active and request.user.has_perm(self.view_permission))

    def has_add_permission(self, request, obj=None):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False
