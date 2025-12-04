# vendas/api/views/cancelar_venda_view.py

from __future__ import annotations

import logging
import uuid
from typing import Optional, Union
from uuid import UUID as UUIDType

from django.core.exceptions import ValidationError
from django.shortcuts import get_object_or_404

from rest_framework import status
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from usuario.models.usuario_models import User
from vendas.models.venda_models import Venda
from vendas.serializers.api.cancelar_venda_serializers import CancelarVendaRequestSerializer, CancelarVendaResultSerializer
from vendas.services.vendas.cancelar_venda_service import (
    cancelar_venda_completo,
    CancelarVendaResult,
)


logger = logging.getLogger(__name__)


class CancelarVendaView(APIView):
    """
    Endpoint REST para orquestrar o cancelamento COMPLETO da venda.

    Rota sugerida:
      POST /api/v1/vendas/<venda_id>/cancelar/

    Comportamento:
      - Valida autenticação (operador/logado).
      - Recarrega a venda do banco.
      - Chama cancelar_venda_completo(...)
      - Retorna CancelarVendaResult como JSON.
      - Mapeia erros de validação de status para HTTP 400.
      - Se o fluxo completar com erros (TEF ou NFC-e), retorna 409.
    """

    permission_classes = [IsAuthenticated]

    def post(self, request, venda_id: str, *args, **kwargs) -> Response:
        # 1) Validação básica de payload
        req_serializer = CancelarVendaRequestSerializer(data=request.data)
        req_serializer.is_valid(raise_exception=True)

        motivo = req_serializer.validated_data.get("motivo")

        # 2) Determina request_id (header X-Request-ID ou gera um novo)
        raw_request_id: Optional[str] = (
            request.headers.get("X-Request-ID") or request.META.get("HTTP_X_REQUEST_ID")
        )
        request_id: Union[str, UUIDType] = raw_request_id or uuid.uuid4()

        # 3) Carrega venda (dentro do schema já configurado pelo middleware)
        venda: Venda = get_object_or_404(Venda, pk=venda_id)

        operador: User = request.user  # operador logado no PDV

        logger.info(
            "API cancelar venda chamada. venda_id=%s operador_id=%s request_id=%s motivo=%s",
            venda.id,
            getattr(operador, "id", None),
            request_id,
            motivo,
        )

        # 4) Chama o orquestrador de domínio
        try:
            result: CancelarVendaResult = cancelar_venda_completo(
                venda=venda,
                operador=operador,
                request_id=request_id,
                # Aqui NÃO injetamos tef_client_factory / sefaz_client
                # diretamente na API. Essa decisão é de infraestrutura
                # (camada de services já trata ausência dessas dependências).
            )
        except ValidationError as exc:
            # Erros de elegibilidade de status → 400
            logger.warning(
                "Cancelamento de venda rejeitado por status inválido. venda_id=%s erro=%s",
                venda.id,
                exc,
            )
            return Response(
                {
                    "detail": str(exc),
                    "code": "VENDA_CANC_STATUS_INVALIDO",
                },
                status=status.HTTP_400_BAD_REQUEST,
            )
        except Exception as exc:
            # Qualquer erro inesperado → 500
            logger.exception(
                "Erro inesperado ao cancelar venda via API. venda_id=%s request_id=%s",
                venda.id,
                request_id,
            )
            return Response(
                {
                    "detail": "Erro inesperado ao cancelar a venda.",
                    "code": "VENDA_CANC_ERRO_INTERNO",
                },
                status=status.HTTP_500_INTERNAL_SERVER_ERROR,
            )

        # 5) Serializa o resultado de domínio
        resp_serializer = CancelarVendaResultSerializer(instance=result)
        data = resp_serializer.data

        # 6) Decide o status HTTP conforme houve erros no fluxo ou não
        if result.erros:
            # Fluxo executou, mas com falhas (TEF e/ou NFC-e)
            http_status = status.HTTP_409_CONFLICT
        else:
            http_status = status.HTTP_200_OK

        return Response(data, status=http_status)
