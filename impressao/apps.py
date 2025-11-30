# impressao/apps.py
from django.apps import AppConfig


class ImpressaoConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "impressao"
    verbose_name = "Impressão de documentos fiscais / cupons"
