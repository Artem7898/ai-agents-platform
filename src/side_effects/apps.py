from django.apps import AppConfig
from django.conf import settings


class SideEffectsConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "src.side_effects"
    verbose_name = "External operations"

    def ready(self):
        if getattr(settings, "SIDE_EFFECTS_ENABLED", False):
            from importlib import import_module

            import_module("src.side_effects.tools")
