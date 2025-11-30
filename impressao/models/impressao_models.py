# impressao/models/impressao_models.py
from __future__ import annotations

import uuid
import hashlib
from typing import Optional

from django.db import models

from commons.models.base_models import BaseModel


class TipoDocumentoImpressao(models.TextChoices):
    CUPOM_FISCAL = "CUPOM_FISCAL", "Cupom fiscal (NFC-e)"
    COMPROVANTE_TEF = "COMPROVANTE_TEF", "Comprovante TEF"
    RESUMO_NFCE = "RESUMO_NFCE", "Resumo NFC-e (não fiscal)"


class StatusImpressao(models.TextChoices):
    PENDENTE = "PENDENTE", "Pendente de envio ao spooler"
    ENVIADO = "ENVIADO", "Enviado ao spooler (aguardando retorno)"
    SUCESSO = "SUCESSO", "Impressão concluída com sucesso"
    ERRO = "ERRO", "Erro na impressão (falha spooler/impressora)"


class ImpressaoRegistro(BaseModel):
    """
    Representa um pedido de impressão de documento (cupom fiscal, comprovante TEF, etc),
    de forma idempotente.

    A ideia é:
    - Uma linha por combinação (tipo_documento, venda, nfce, via, reimpressao);
    - idempotency_key garante que chamar o service várias vezes não cria duplicados;
    - payload guarda o conteúdo estruturado (que o spooler vai usar).
    """

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)

    tipo_documento = models.CharField(
        max_length=32,
        choices=TipoDocumentoImpressao.choices,
        help_text="Tipo de documento a ser impresso.",
    )

    # Contexto de venda / pagamento / NFC-e
    venda = models.ForeignKey(
        "vendas.Venda",
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name="impressoes",
        help_text="Venda associada ao documento a ser impresso, se aplicável.",
    )

    pagamento = models.ForeignKey(
        "vendas.VendaPagamento",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="impressoes",
        help_text="Pagamento associado (para comprovante TEF), se aplicável.",
    )

    nfce_documento = models.ForeignKey(
        "fiscal.NfceDocumento",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="impressoes",
        help_text="Documento NFC-e relacionado, se aplicável.",
    )

    # Via do documento (1a via, 2a via, etc.)
    via = models.PositiveSmallIntegerField(
        default=1,
        help_text="Número da via (1 = primeira via, 2 = segunda via, etc.).",
    )

    # True = reimpressão (2a via, etc.)
    reimpressao = models.BooleanField(
        default=False,
        help_text="Indica se é uma reimpressão (2a via) ou a impressão original.",
    )

    # Payload estruturado para o spooler
    payload = models.JSONField(
        blank=True,
        null=True,
        help_text="Payload estruturado com os dados do documento (cupom, TEF, etc.).",
    )

    status = models.CharField(
        max_length=16,
        choices=StatusImpressao.choices,
        default=StatusImpressao.PENDENTE,
        help_text="Status atual da solicitação de impressão.",
    )

    tentativas = models.PositiveIntegerField(
        default=0,
        help_text="Número de tentativas de envio ao spooler.",
    )

    mensagem_erro = models.TextField(
        blank=True,
        null=True,
        help_text="Mensagem de erro resumida, se houver falha na impressão.",
    )

    spooler_response = models.JSONField(
        blank=True,
        null=True,
        help_text="Resposta bruta do spooler de impressão (para auditoria/debug).",
    )

    # Idempotência forte: uma chave única por combinação de contexto
    idempotency_key = models.CharField(
        max_length=64,
        unique=True,
        help_text="Chave idempotente (hash) da combinação de contexto da impressão.",
    )

    request_id = models.UUIDField(
        blank=True,
        null=True,
        help_text="Request_id do fluxo que originou este pedido de impressão, se houver.",
    )

    class Meta:
        db_table = "impressao_registro"
        indexes = [
            models.Index(fields=["tipo_documento", "venda", "via", "reimpressao"]),
            models.Index(fields=["status"]),
        ]

    def __str__(self) -> str:
        return (
            f"ImpressaoRegistro(id={self.id}, tipo={self.tipo_documento}, "
            f"venda_id={getattr(self.venda, 'id', None)}, via={self.via}, "
            f"reimpressao={self.reimpressao}, status={self.status})"
        )

    @staticmethod
    def build_idempotency_key(
        *,
        tipo_documento: str,
        venda_id: Optional[str],
        nfce_id: Optional[str],
        via: int,
        reimpressao: bool,
    ) -> str:
        """
        Gera uma chave idempotente forte com base no contexto da impressão.
        """
        base = f"{tipo_documento}|{venda_id or '-'}|{nfce_id or '-'}|{via}|{int(reimpressao)}"
        return hashlib.sha256(base.encode("utf-8")).hexdigest()
