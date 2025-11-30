# vendas/services/reconciliacao_nfce_service.py

from __future__ import annotations

import logging
from typing import Callable, List, Dict, Any, Optional

from django.apps import apps

from vendas.models.venda_models import VendaStatus
from usuario.models.usuario_models import User  # apenas para type hints

logger = logging.getLogger(__name__)


def reconciliar_vendas_pagas_sem_nfce(
    *,
    limite: int = 50,
    sefaz_client_factory: Optional[Callable[[Any], Any]] = None,
) -> List[Dict[str, Any]]:
    """
    Reprocessa vendas pagas que ainda não possuem documento NFC-e ligado.

    Objetivo:
      - Evitar o cenário "venda paga sem nota" em casos de falha/interrupção
        entre o pagamento e a emissão fiscal.
      - Pode ser executado em job periódico (cron/worker) ou manualmente.

    Estratégia:
      - Seleciona vendas com:
          * status = PAGAMENTO_CONFIRMADO
          * nfce_documento IS NULL
      - Para cada venda:
          * Obtém um client SEFAZ via sefaz_client_factory ou sefaz_factory.get_sefaz_client.
          * Chama finalizar_venda_e_emitir_nfce, que já:
              - Garante idempotência por status da venda.
              - Respeita regra de saldo_a_pagar == 0.
      - Retorna uma lista de dicionários com o resultado por venda.
    """

    VendaModel = apps.get_model("vendas", "Venda")

    # Import tardio para evitar ciclos
    from fiscal.sefaz_factory import get_sefaz_client_for_filial
    from vendas.services.finalizar_venda_nfce_service import (
        finalizar_venda_e_emitir_nfce,
    )

    qs = (
        VendaModel.objects.select_related("filial", "terminal", "operador")
        .filter(
            status=VendaStatus.PAGAMENTO_CONFIRMADO,
            nfce_documento__isnull=True,
        )
        .order_by("id")[:limite]
    )

    resultados: List[Dict[str, Any]] = []

    for venda in qs:
        filial = getattr(venda, "filial", None)
        operador = getattr(venda, "operador", None)

        if filial is None or operador is None:
            logger.error(
                "Venda paga sem filial ou operador associado. "
                "venda_id=%s status=%s",
                venda.id,
                venda.status,
            )
            resultados.append(
                {
                    "venda_id": venda.id,
                    "status": "erro",
                    "erro": "Venda sem filial ou operador associado.",
                }
            )
            continue

        # Resolve client SEFAZ
        if sefaz_client_factory is not None:
            sefaz_client = sefaz_client_factory(filial)
        else:
            sefaz_client = get_sefaz_client_for_filial(filial=filial)

        try:
            doc = finalizar_venda_e_emitir_nfce(
                venda=venda,
                operador=operador,
                request_id=f"RECONCILIACAO-{venda.id}",
                sefaz_client=sefaz_client,
            )

            resultados.append(
                {
                    "venda_id": venda.id,
                    "status": "emitida",
                    "nfce_documento_id": getattr(doc, "id", None) if doc is not None else None,
                }
            )

            logger.info(
                "reconciliar_vendas_pagas_sem_nfce_emitida",
                extra={
                    "event": "reconciliar_vendas_pagas_sem_nfce_emitida",
                    "venda_id": str(venda.id),
                    "tenant_id": getattr(venda, "tenant_id", None),
                    "nfce_documento_id": getattr(doc, "id", None) if doc is not None else None,
                },
            )

        except Exception as exc:
            logger.exception(
                "reconciliar_vendas_pagas_sem_nfce_erro",
                extra={
                    "event": "reconciliar_vendas_pagas_sem_nfce_erro",
                    "venda_id": str(venda.id),
                    "tenant_id": getattr(venda, "tenant_id", None),
                    "erro": str(exc),
                },
            )
            resultados.append(
                {
                    "venda_id": venda.id,
                    "status": "erro",
                    "erro": str(exc),
                }
            )

    return resultados
