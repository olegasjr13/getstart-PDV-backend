import uuid
from django.db import models
from django.utils import timezone


class NfceEnvio(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)

    nfce = models.ForeignKey(
        "fiscal.NfceDocumento",
        on_delete=models.CASCADE,
        related_name="envios",
    )

    operador = models.ForeignKey(
        "usuario.User",
        on_delete=models.PROTECT,
        related_name="nfce_envios",
    )

    request_id = models.UUIDField(null=True, blank=True)

    canal_email = models.BooleanField(default=False)
    canal_whatsapp = models.BooleanField(default=False)

    destino_email = models.EmailField(null=True, blank=True)
    destino_telefone = models.CharField(max_length=32, null=True, blank=True)

    falhas = models.JSONField(default=list, blank=True)

    enviado_em = models.DateTimeField(default=timezone.now)

    class Meta:
        db_table = "nfce_envio"
        ordering = ["-enviado_em"]
