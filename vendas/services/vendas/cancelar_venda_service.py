# vendas/services/cancelar_venda_service.py

from __future__ import annotations

import logging
from dataclasses import dataclass, asdict
from typing import Any, Callable, Dict, List, Optional, Union
from uuid import UUID

from django.core.exceptions import ValidationError
from django.db import transaction

from fiscal.services.nfce_cancelamente_service import cancelar_nfce_da_venda
from usuario.models.usuario_models import User
from vendas.models.venda_models import Venda, VendaStatus
from vendas.models.venda_pagamentos_models import StatusPagamento
from vendas.services.venda_state_machine import VendaStateMachine
from terminal.models.terminal_models import Terminal

from tef.services.estorno_tef_services import estornar_pagamentos_tef_da_venda


logger = logging.getLogger(__name__)


@dataclass
class CancelarVendaResult:
    """
    Resultado consolidado do cancelamento de venda.

    Este objeto deve permitir reconstruir o que aconteceu no fluxo:
    - Se TEF foi estornado ou não.
    - Se NFC-e foi cancelada ou não.
    - Qual era o status antes e qual ficou depois.
    - Lista de erros (se houver).
    """

    venda_id: UUID
    status_anterior: str
    status_final: str
    tef_result: Dict[str, Any]
    nfce_result: Dict[str, Any]
    erros: List[str]

    def as_dict(self) -> Dict[str, Any]:
        return asdict(self)


def _validar_status_para_cancelamento(venda: Venda) -> None:
    """
    Regras de elegibilidade de cancelamento.

    Premissas:
      - Se já estiver CANCELADA: idempotência será tratada no nível superior.
      - Somente vendas em estados finais podem ser canceladas neste fluxo:
        * FINALIZADA
        * ERRO_FISCAL
      - Qualquer outro status deve levantar ValidationError.
    """
    if venda.status == VendaStatus.CANCELADA:
        # Idempotência será tratada em nível superior.
        return

    # Estados realmente elegíveis para cancelamento neste orquestrador
    estados_permitidos = {
        VendaStatus.FINALIZADA,
        VendaStatus.ERRO_FISCAL,
    }

    if venda.status not in estados_permitidos:
        raise ValidationError(
            f"Venda não está em status elegível para cancelamento. "
            f"status_atual={venda.status}"
        )


def cancelar_venda_completo(
    *,
    venda: Venda,
    operador: Optional[User] = None,
    request_id: Optional[Union[str, UUID]] = None,
    tef_client_factory: Optional[Callable[[Terminal], Any]] = None,
    sefaz_client: Optional[Any] = None,
) -> CancelarVendaResult:
    """
    Orquestra o cancelamento COMPLETO da venda.

    Fluxo:

      1. Recarrega a venda do banco (sempre trabalhar com estado fresco).
      2. Se já estiver CANCELADA → fluxo idempotente (não repete TEF/Fiscal).
      3. Valida se a venda está em estado elegível para cancelamento.
      4. Tenta estornar todos os pagamentos TEF autorizados da venda.
         - Usa estornar_pagamentos_tef_da_venda(...)
      5. Tenta cancelar a NFC-e associada à venda (se houver).
         - Usa cancelar_nfce_da_venda(...)
      6. Se não houver erros críticos, marca a venda como CANCELADA usando
         VendaStateMachine.para_cancelada(...)
      7. Retorna CancelarVendaResult com os detalhes de TEF, Fiscal e erros.

    Regras importantes:

      - TEF e Fiscal são independentes:
        * Exceções são logadas e adicionadas em `erros`.
      - Venda só é marcada como CANCELADA se não houver erros críticos.
      - O método é idempotente: chamadas subsequentes em venda já CANCELADA
        apenas retornam o estado atual, sem reprocessar TEF/NFC-e.
    """
    print("DEBUG: cancelar_venda_completo()")
    venda_db = (
        Venda.objects.select_related("filial", "terminal")
        .get(pk=venda.pk)
    )

    status_original = venda_db.status
    venda_id = venda_db.id

    # Só faz sentido tentar estornar TEF se houver pagamentos TEF AUTORIZADOS.
    ha_tef_autorizado = venda_db.pagamentos.filter(
        utiliza_tef=True,
        status=StatusPagamento.AUTORIZADO,
    ).exists()


    # Idempotência: se já está CANCELADA, não faz nada de TEF/Fiscal.
    if venda_db.status == VendaStatus.CANCELADA:
        logger.info(
            "Cancelamento tratado como idempotente: venda já está CANCELADA. "
            "venda_id=%s request_id=%s",
            venda_id,
            request_id,
        )
        return CancelarVendaResult(
            venda_id=venda_id,
            status_anterior=status_original,
            status_final=venda_db.status,
            tef_result={},
            nfce_result={},
            erros=[],
        )

    # 1) Validação de elegibilidade
    _validar_status_para_cancelamento(venda_db)

    erros: List[str] = []
    tef_result: Dict[str, Any] = {}
    nfce_result: Dict[str, Any] = {}

    

    # 2) Estorno TEF (somente se houver pagamentos TEF na venda)
   
    if tef_client_factory is not None and ha_tef_autorizado:
        try:
            logger.info(
                "Iniciando estorno TEF para venda. venda_id=%s request_id=%s",
                venda_id,
                request_id,
            )
            tef_result = estornar_pagamentos_tef_da_venda(
                venda=venda_db,
                operador=operador,
                request_id=str(request_id) if request_id is not None else None,
                tef_client_factory=tef_client_factory,
            )
            logger.info(
                "Estorno TEF concluído para venda. venda_id=%s tef_result=%s",
                venda_id,
                tef_result,
            )
        except Exception as exc:
            logger.exception(
                "Falha ao estornar pagamentos TEF da venda. venda_id=%s request_id=%s",
                venda_id,
                request_id,
            )
            erros.append(f"Falha ao estornar pagamentos TEF: {exc}")
            tef_result = {"erro": str(exc)}

    elif tef_client_factory is not None and not ha_tef_autorizado:
        # Factory informado, mas não há pagamentos TEF para aquela venda.
        logger.info(
            "Venda não possui pagamentos TEF; estorno TEF não será executado. "
            "venda_id=%s request_id=%s",
            venda_id,
            request_id,
        )
        tef_result = {"info": "nenhum pagamento TEF para estornar."}

    else:
        # Nenhum client TEF foi passado
        logger.info(
            "Nenhum tef_client_factory informado. Estorno TEF não será executado. "
            "venda_id=%s request_id=%s",
            venda_id,
            request_id,
        )
        tef_result = {"info": "estorno TEF não executado (tef_client_factory ausente)."}
    # 3) Cancelamento NFC-e (se aplica para a venda)
    try:
        logger.info(
            "Iniciando cancelamento fiscal (NFC-e) da venda. venda_id=%s request_id=%s",
            venda_id,
            request_id,
        )
        nfce_result = cancelar_nfce_da_venda(
            venda=venda_db,
            operador=operador,
            request_id=str(request_id) if request_id is not None else None,
            sefaz_client=sefaz_client,
        )
        logger.info(
            "Cancelamento fiscal (NFC-e) concluído. venda_id=%s nfce_result=%s",
            venda_id,
            nfce_result,
        )
    except Exception as exc:
        logger.exception(
            "Falha ao cancelar NFC-e da venda. venda_id=%s request_id=%s",
            venda_id,
            request_id,
        )
        erros.append(f"Falha ao cancelar NFC-e: {exc}")
        nfce_result = {"erro": str(exc)}

    # 4) Atualiza status da venda para CANCELADA se não houver erros críticos
    status_final = status_original

    if not erros:
        # Nenhum erro crítico em TEF/NFC-e → pode marcar como CANCELADA
        with transaction.atomic():
            venda_lock = Venda.objects.select_for_update().get(pk=venda_id)

            # Se outra thread já tiver marcado como CANCELADA, mantemos idempotência.
            if venda_lock.status != VendaStatus.CANCELADA:
                VendaStateMachine.para_cancelada(
                    venda_lock,
                    motivo="Cancelamento completo concluído (TEF/NFC-e processados).",
                    save=True,
                )
                logger.info(
                    "Venda marcada como CANCELADA após cancelamento completo. "
                    "venda_id=%s status_anterior=%s",
                    venda_id,
                    status_original,
                )

            status_final = venda_lock.status
    else:
        # Com erros, NÃO marcamos CANCELADA para evitar inconsistência
        venda_db.refresh_from_db()
        status_final = venda_db.status
        logger.warning(
            "Cancelamento de venda concluído com erros; venda NÃO foi marcada como "
            "CANCELADA. venda_id=%s status_atual=%s erros=%s",
            venda_id,
            status_final,
            erros,
        )

    result = CancelarVendaResult(
        venda_id=venda_id,
        status_anterior=status_original,
        status_final=status_final,
        tef_result=tef_result,
        nfce_result=nfce_result,
        erros=erros,
    )

    logger.info(
        "CancelarVendaResult gerado. venda_id=%s result=%s",
        venda_id,
        result.as_dict(),
    )

    return result
