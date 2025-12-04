import uuid
import logging
from rest_framework.views import APIView
from rest_framework.response import Response
from rest_framework import status

from django.core.exceptions import ValidationError

from vendas.models.venda_models import Venda
from fiscal.services.reenviar_nfce_service import reenviar_nfce

logger = logging.getLogger(__name__)


class ReenviarNfceView(APIView):

    def post(self, request, venda_id: str):
        operador = request.user
        request_id = uuid.uuid4()

        destinatario_email = request.data.get("email")
        destinatario_whatsapp = request.data.get("whatsapp")

        try:
            venda = Venda.objects.get(id=venda_id)
        except Venda.DoesNotExist:
            return Response(
                {"detail": "Venda não encontrada."},
                status=status.HTTP_404_NOT_FOUND,
            )

        try:
            result = reenviar_nfce(
                venda=venda,
                operador=operador,
                request_id=request_id,
                destinatario_email=destinatario_email,
                destinatario_whatsapp=destinatario_whatsapp,
                sefaz_client=None,  # por enquanto
                whatsapp_client=None,  # será plugado depois
            )
        except ValidationError as exc:
            return Response(
                {"detail": exc.message, "code": "NFCE_REENVIO_INVALIDO"},
                status=status.HTTP_400_BAD_REQUEST,
            )
        except Exception as exc:
            logger.exception("Falha inesperada no reenvio NFC-e")
            return Response(
                {"detail": str(exc), "code": "NFCE_REENVIO_ERRO"},
                status=status.HTTP_500_INTERNAL_SERVER_ERROR,
            )

        return Response(result.as_dict(), status=status.HTTP_200_OK)
