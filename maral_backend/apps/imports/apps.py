from django.apps import AppConfig


class ImportsConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "apps.imports"
    label = "imports"

    def ready(self):
        from . import checks  # noqa: F401  (registers the system check)
