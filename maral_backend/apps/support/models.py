import uuid

from django.conf import settings
from django.db import models
from django.utils import timezone


class AppendOnlyError(Exception):
    pass


class SupportNoteQuerySet(models.QuerySet):
    def update(self, **kwargs):
        raise AppendOnlyError("Support notes cannot be modified.")

    def delete(self):
        raise AppendOnlyError("Support notes cannot be deleted.")


class SupportNote(models.Model):
    """
    Internal note a support agent attaches to a customer (and optionally to one of that customer's orders).

    Staff-only and append-only: customers can never read it (no customer endpoint or serializer touches this model),
    and a note is corrected by adding a new one so the history stays trustworthy. Created through
    `apps.support.services.add_note` (permission check + audit), which is the only supported writer.
    """

    public_id = models.UUIDField(default=uuid.uuid4, unique=True, editable=False)
    customer = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")
    order = models.ForeignKey("orders.Order", null=True, blank=True, on_delete=models.PROTECT, related_name="+")
    author = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )
    author_public_id = models.UUIDField(null=True, blank=True)  # survives user deletion
    body = models.TextField()
    created_at = models.DateTimeField(default=timezone.now, db_index=True)

    objects = SupportNoteQuerySet.as_manager()

    class Meta:
        db_table = "support_note"
        ordering = ["-created_at", "-id"]
        indexes = [
            models.Index(fields=["customer", "-created_at"], name="supnote_customer_idx"),
            models.Index(fields=["order", "-created_at"], name="supnote_order_idx"),
        ]

    def __str__(self):
        return f"note {self.public_id}"

    def save(self, *args, **kwargs):
        if self.pk is not None:
            raise AppendOnlyError("Support notes cannot be modified.")
        super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise AppendOnlyError("Support notes cannot be deleted.")
