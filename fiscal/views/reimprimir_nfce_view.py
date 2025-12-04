from rest_framework.views import APIView
from rest_framework.response import Response
from rest_framework import status
from django.core.exceptions import ValidationError

from fiscal.services.nfce_reimpressao_service import reimprimir_nfce


class ReimprimirNfceView(APIView):

    def post(self, request, venda_id):
        operador = request.user
        motivo = request.data.get("motivo")
        request_id = request.headers.get("X-Request-ID")

        venda = self._get_venda_or_404(venda_id)

        try:
            result = reimprimir_nfce(
                venda=venda,
                operador=operador,
                request_id=request_id,
                sefaz_client=None,  # opcional
            )
        except ValidationError as exc:
            return Response(
                {
                    "code": "NFCE_REIMPRESSAO_INVALIDA",
                    "detail": exc.message,
                },
                status=status.HTTP_400_BAD_REQUEST,
            )

        return Response(result.as_dict(), status=200)

    def _get_venda_or_404(self, venda_id):
        from vendas.models import Venda
        return Venda.objects.get(pk=venda_id)
