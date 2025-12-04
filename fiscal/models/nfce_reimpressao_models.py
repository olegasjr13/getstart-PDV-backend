import uuid
from django.db import models
from usuario.models.usuario_models import User
from fiscal.models.nfce_models import NfceDocumento


class NfceReimpressao(models.Model):
    """
    Histórico de reimpressões da DANFE NFC-e.
    Usado apenas para auditoria e rastreabilidade.
    """
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)

    nfce = models.ForeignKey(
        NfceDocumento,
        on_delete=models.CASCADE,
        related_name="reimpressoes",
    )

    operador = models.ForeignKey(
        User,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="nfce_reimpressoes"
    )

    request_id = models.CharField(max_length=64, null=True, blank=True)

    criado_em = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "nfce_reimpressao"
        ordering = ["-criado_em"]

    def __str__(self):
        return f"Reimpressão NFC-e {self.nfce_id} em {self.criado_em}"
