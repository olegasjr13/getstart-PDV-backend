# vendas/services/vendas/estorno_parcial_service.py

from __future__ import annotations

import logging
from dataclasses import dataclass, asdict
from decimal import Decimal
from typing import Any, Callable, Dict, List, Optional
from uuid import UUID

from django.core.exceptions import ValidationError
from django.db import transaction

from usuario.models.usuario_models import User
from terminal.models.terminal_models import Terminal
from vendas.models.venda_models import Venda, VendaStatus
from vendas.models.venda_pagamentos_models import (
    VendaPagamento,
    StatusPagamento,
)

logger = logging.getLogger(__name__)


@dataclass
class EstornoParcialResult:
    """
    Resultado consolidado do estorno parcial de pagamento de uma venda.

    - Permite saber:
      * status da venda antes/depois (na V1 mantemos FINALIZADA).
      * quanto foi solicitado para estorno.
      * quanto efetivamente foi estornado.
      * como o valor foi distribuído entre os pagamentos.
      * se houve erros.
    """

    venda_id: UUID
    status_venda_antes: str
    status_venda_depois: str
    valor_solicitado_estorno: Decimal
    valor_estornado_total: Decimal
    detalhes_por_pagamento: List[Dict[str, Any]]
    erros: List[str]

    def as_dict(self) -> Dict[str, Any]:
        return asdict(self)


def _validar_status_venda_para_estorno_parcial(venda: Venda) -> None:
    """
    Valida se a venda está em status elegível para estorno parcial.

    Premissas da V1:
      - Permitido:
        * FINALIZADA
        * ERRO_FISCAL  (pagamento existe, mas houve problema na NFC-e)
      - NÃO permitido:
        * ABERTA, EM_ANDAMENTO, etc.
        * CANCELADA (já houve cancelamento completo).
    """
    estados_permitidos = {
        VendaStatus.FINALIZADA,
        VendaStatus.ERRO_FISCAL,
    }

    if venda.status not in estados_permitidos:
        raise ValidationError(
            f"Venda não está em status elegível para estorno parcial. "
            f"status_atual={venda.status}"
        )


def _calcular_base_valor_pagamento(pagamento: VendaPagamento) -> Decimal:
    """
    Valor base de um pagamento para fins de cálculo de saldo de estorno.

    Regra:
      - Se valor_autorizado estiver preenchido, usar ele.
      - Caso contrário, usar valor_solicitado.
    """
    if pagamento.valor_autorizado is not None:
        return pagamento.valor_autorizado
    return pagamento.valor_solicitado


def estornar_pagamento_parcial_da_venda(
    *,
    venda: Venda,
    operador: Optional[User],
    valor_estorno: Decimal,
    request_id: Optional[UUID] = None,
    tef_client_factory: Optional[Callable[[Terminal], Any]] = None,
) -> EstornoParcialResult:
    """
    Aplica estorno PARCIAL sobre os pagamentos AUTORIZADOS da venda.

    Fluxo (V1):

      1. Recarrega a venda do banco (estado fresco) com lock pessimista.
      2. Valida se a venda está em status elegível (FINALIZADA / ERRO_FISCAL).
      3. Busca pagamentos AUTORIZADOS e ESTORNADOS da venda.
      4. Calcula:
         - total_autorizado = soma dos autorizados.
         - total_estornado_previo = soma dos estornos já existentes.
         - saldo_disponivel = total_autorizado - total_estornado_previo.
      5. Valida:
         - valor_estorno > 0
         - saldo_disponivel > 0
         - valor_estorno <= saldo_disponivel
      6. Distribui o valor de estorno entre os pagamentos autorizados
         (ordem por created_at, id), respeitando o saldo por método de pagamento.
         Para cada fatia:
           - (V1) Apenas registra um novo VendaPagamento com status=ESTORNADO
             e mesmo metodo_pagamento.
           - Para pagamentos TEF (utiliza_tef=True), apenas registramos o fato
             por enquanto (integração TEF real entra em outra etapa).
      7. Não altera o status da venda (permanece FINALIZADA / ERRO_FISCAL).
      8. Retorna EstornoParcialResult com o detalhamento.

    Observações:

      - O estorno parcial V1 é um ajuste financeiro/fiscal interno.
        Fluxos de devolução de mercadoria + NFC-e de devolução serão tratados
        em épico próprio.
      - Integração TEF real (chamando adquirente) será plugada depois;
        aqui apenas preparamos o contrato (tef_client_factory).
    """
    if not isinstance(valor_estorno, Decimal):
        valor_estorno = Decimal(str(valor_estorno))

    if valor_estorno <= Decimal("0.00"):
        raise ValidationError("Valor de estorno deve ser maior que zero.")

    logger.info(
        "Iniciando estorno parcial de venda. venda_id=%s valor_estorno=%s request_id=%s",
        venda.id,
        valor_estorno,
        request_id,
    )

    with transaction.atomic():
        # Sempre trabalhar com snapshot fresco + lock pessimista.
        venda_db = (
            Venda.objects.select_for_update()
            .select_related("filial", "terminal")
            .get(pk=venda.pk)
        )

        status_antes = venda_db.status
        venda_id = venda_db.id

        _validar_status_venda_para_estorno_parcial(venda_db)

        # Pagamentos já existentes
        pagamentos_autorizados = list(
            venda_db.pagamentos.filter(status=StatusPagamento.AUTORIZADO)
            .select_related("metodo_pagamento")
            .order_by("created_at", "id")
        )
        pagamentos_estornados = list(
            venda_db.pagamentos.filter(status=StatusPagamento.ESTORNADO)
            .select_related("metodo_pagamento")
        )

        if not pagamentos_autorizados:
            raise ValidationError(
                "Venda não possui pagamentos autorizados para estorno parcial."
            )

        # Calcula total autorizado e estornado (por venda)
        total_autorizado = sum(
            _calcular_base_valor_pagamento(p) for p in pagamentos_autorizados
        )
        total_estornado_previo = sum(
            _calcular_base_valor_pagamento(p) for p in pagamentos_estornados
        )

        saldo_disponivel = total_autorizado - total_estornado_previo

        logger.info(
            "Resumo de saldos para estorno parcial. venda_id=%s "
            "total_autorizado=%s total_estornado_previo=%s saldo_disponivel=%s",
            venda_id,
            total_autorizado,
            total_estornado_previo,
            saldo_disponivel,
        )

        if saldo_disponivel <= Decimal("0.00"):
            raise ValidationError(
                "Venda não possui saldo disponível para estorno parcial."
            )

        if valor_estorno > saldo_disponivel:
            raise ValidationError(
                "Valor de estorno excede o saldo disponível para estorno. "
                f"valor_solicitado={valor_estorno} saldo_disponivel={saldo_disponivel}"
            )

        # Controle de quanto já foi estornado por método de pagamento
        # (para não extrapolar o total daquele método).
        from collections import defaultdict

        estornado_por_metodo = defaultdict(Decimal)

        for pg in pagamentos_estornados:
            base_e = _calcular_base_valor_pagamento(pg)
            estornado_por_metodo[pg.metodo_pagamento_id] += base_e

        valor_restante = valor_estorno
        detalhes: List[Dict[str, Any]] = []
        erros: List[str] = []

        terminal = venda_db.terminal

        # Distribui o valor de estorno entre os pagamentos autorizados
        for pagamento in pagamentos_autorizados:
            if valor_restante <= Decimal("0.00"):
                break

            metodo_id = pagamento.metodo_pagamento_id
            base_valor = _calcular_base_valor_pagamento(pagamento)
            ja_estornado_nesse_metodo = estornado_por_metodo.get(
                metodo_id, Decimal("0.00")
            )

            # Saldo ainda estornável para esse método de pagamento
            saldo_metodo = base_valor - ja_estornado_nesse_metodo
            if saldo_metodo <= Decimal("0.00"):
                continue

            valor_para_este_pagamento = min(saldo_metodo, valor_restante)

            logger.info(
                "Aplicando estorno parcial em pagamento. venda_id=%s pagamento_id=%s "
                "metodo_id=%s valor_base_pagamento=%s saldo_metodo=%s "
                "valor_para_este_pagamento=%s",
                venda_id,
                pagamento.id,
                metodo_id,
                base_valor,
                saldo_metodo,
                valor_para_este_pagamento,
            )

            tef_result: Dict[str, Any] = {}

            # V1: TEF ainda não está plugado nesse fluxo; só preparamos o contrato.
            if pagamento.utiliza_tef:
                logger.info(
                    "Pagamento utiliza TEF; integração real será tratada em "
                    "épico específico. venda_id=%s pagamento_id=%s valor_estorno_parcial=%s",
                    venda_id,
                    pagamento.id,
                    valor_para_este_pagamento,
                )
                # Aqui, no futuro, chamaremos o client TEF:
                # if tef_client_factory is None: raise ValidationError(...)
                # tef_client = tef_client_factory(terminal)
                # tef_result = tef_client.estornar_pagamento_parcial(...)
                tef_result = {
                    "info": "estorno parcial TEF ainda não implementado (V1 - apenas registro interno)."
                }

            # Cria registro de pagamento de estorno (negócio: ajuste financeiro interno)
            estorno_pagamento = VendaPagamento.objects.create(
                venda=venda_db,
                metodo_pagamento=pagamento.metodo_pagamento,
                valor_solicitado=valor_para_este_pagamento,
                valor_autorizado=valor_para_este_pagamento,
                valor_troco=Decimal("0.00"),
                status=StatusPagamento.ESTORNADO,
                utiliza_tef=pagamento.utiliza_tef,
                mensagem_retorno="Estorno parcial registrado internamente (V1).",
                codigo_retorno=None,
                nsu_host=None,
                nsu_sitef=None,
                codigo_autorizacao=None,
            )

            detalhes.append(
                {
                    "pagamento_original_id": str(pagamento.id),
                    "pagamento_estorno_id": str(estorno_pagamento.id),
                    "metodo_pagamento_id": metodo_id,
                    "valor_estornado": str(valor_para_este_pagamento),
                    "utiliza_tef": pagamento.utiliza_tef,
                    "tef_result": tef_result,
                }
            )

            estornado_por_metodo[metodo_id] += valor_para_este_pagamento
            valor_restante -= valor_para_este_pagamento

        valor_estornado_total = valor_estorno - valor_restante

        if valor_estornado_total <= Decimal("0.00"):
            # Se chegou aqui sem estornar nada, algo está incoerente.
            raise ValidationError(
                "Não foi possível aplicar o estorno parcial em nenhum pagamento autorizado."
            )

        # V1: não alteramos o status da venda (permanece FINALIZADA / ERRO_FISCAL).
        status_depois = venda_db.status

        result = EstornoParcialResult(
            venda_id=venda_id,
            status_venda_antes=status_antes,
            status_venda_depois=status_depois,
            valor_solicitado_estorno=valor_estorno,
            valor_estornado_total=valor_estornado_total,
            detalhes_por_pagamento=detalhes,
            erros=erros,
        )

        logger.info(
            "EstornoParcialResult gerado. venda_id=%s result=%s",
            venda_id,
            result.as_dict(),
        )

        return result
