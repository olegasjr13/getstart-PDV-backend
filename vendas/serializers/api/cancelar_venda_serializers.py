# vendas/api/serializers/cancelar_venda_serializers.py

from __future__ import annotations

from uuid import UUID
from typing import Any, Dict, List

from rest_framework import serializers


class CancelarVendaRequestSerializer(serializers.Serializer):
    """
    Dados opcionais enviados pelo PDV ao solicitar o cancelamento da venda.

    Por enquanto, só tratamos 'motivo' de forma informativa. A decisão
    de cancelar em si é tomada pelo serviço cancelar_venda_completo,
    que valida status e executa TEF/NFC-e.
    """

    motivo = serializers.CharField(
        required=False,
        allow_blank=True,
        allow_null=True,
        max_length=255,
        help_text="Motivo textual do cancelamento informado pelo operador/PDV.",
    )


class CancelarVendaResultSerializer(serializers.Serializer):
    """
    Espelha o CancelarVendaResult (dataclass) usado na camada de serviço,
    para ser retornado como JSON na API.
    """

    venda_id = serializers.UUIDField()
    status_anterior = serializers.CharField()
    status_final = serializers.CharField()
    tef_result = serializers.JSONField()
    nfce_result = serializers.JSONField()
    erros = serializers.ListField(
        child=serializers.CharField(),
        help_text="Lista de erros ocorridos no fluxo de cancelamento (se houver).",
    )

    def to_representation(self, instance: Any) -> Dict[str, Any]:
        """
        Aceita tanto a dataclass CancelarVendaResult quanto um dict já pronto.
        """
        from dataclasses import asdict, is_dataclass

        if is_dataclass(instance):
            data = asdict(instance)
        else:
            data = dict(instance)

        # Normaliza UUID -> str
        venda_id = data.get("venda_id")
        if isinstance(venda_id, UUID):
            data["venda_id"] = str(venda_id)

        # Normaliza enums/choices para string
        status_anterior = data.get("status_anterior")
        if not isinstance(status_anterior, str):
            data["status_anterior"] = str(status_anterior)

        status_final = data.get("status_final")
        if not isinstance(status_final, str):
            data["status_final"] = str(status_final)

        return super().to_representation(data)
