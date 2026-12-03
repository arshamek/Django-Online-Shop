from django.conf import settings
from django.core.checks import Error, Tags, register


@register(Tags.security)
def auto_publish_needs_an_authorised_actor(app_configs, **kwargs):
    """Auto-publishing without a named, authorised account would publish with nobody accountable: refuse to start."""
    if settings.IMPORTS_AUTO_PUBLISH and not (settings.IMPORTS_AUTO_PUBLISH_ACTOR_EMAIL or "").strip():
        return [
            Error(
                "IMPORTS_AUTO_PUBLISH is on but IMPORTS_AUTO_PUBLISH_ACTOR_EMAIL is empty.",
                hint="Name the staff account (holding products_publish) that auto-publishing acts as, or turn it off.",
                id="imports.E001",
            )
        ]
    return []
