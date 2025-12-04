# vendas/services/pagamentos/watcher_tef_pendentes_service.py

from __future__ import annotations

import logging
from typing import Any, Callable, Dict, List

from django.apps import apps
from django.db import transaction

from vendas.models.venda_pagamentos_models import StatusPagamento
from vendas.services.pagamentos.iniciar_pagamento_service import (
    registrar_pagamento_service,
)

logger = logging.getLogger(__name__)


def reconciliar_pagamentos_tef_pendentes(
    *,
    limite: int = 50,
    tef_client_factory: Callable[[Any], Any],
) -> List[Dict[str, Any]]:
    """
    Reconciliador de pagamentos TEF pendentes.

    Responsável por:
      - Encontrar pagamentos TEF com status PENDENTE.
      - Consultar o provedor TEF usando NSU (via TefTransacao).
      - Atualizar o pagamento (AUTORIZADO/NEGADO) via registrar_pagamento_service.
      - Não mexer em pagamentos NÃO TEF.

    Parâmetros:
      - limite: máximo de pagamentos processados por execução.
      - tef_client_factory: função que recebe o terminal (ou filial) e retorna um client TEF.

    Retorno:
      Lista de dicts com o resumo por pagamento:
        {
          "pagamento_id": ...,
          "venda_id": ...,
          "status_antes": "PEN",
          "status_depois": "AUT" | "NEG" | "PEN",
          "acao": "atualizado" | "mantido" | "ignorado" | "erro" | "sem_nsu",
          "motivo": "...",
        }
    """
    if tef_client_factory is None:
        raise ValueError("tef_client_factory é obrigatório em reconciliar_pagamentos_tef_pendentes")

    VendaPagamento = apps.get_model("vendas", "VendaPagamento")
    TefTransacao = apps.get_model("tef", "TefTransacao")

    qs = (
        VendaPagamento.objects.select_related("venda", "venda__terminal", "venda__filial")
        .filter(utiliza_tef=True, status=StatusPagamento.PENDENTE)
        .order_by("id")[:limite]
    )

    resultados: List[Dict[str, Any]] = []

    for pagamento in qs:
        venda = pagamento.venda
        terminal = getattr(venda, "terminal", None)

        base_result = {
            "pagamento_id": pagamento.id,
            "venda_id": venda.id,
            "status_antes": pagamento.status,
        }

        # Busca a última transação TEF associada (por NSU)
        transacao = (
            TefTransacao.objects.filter(pagamento=pagamento)
            .order_by("-created_at", "-id")
            .first()
        )

        if not transacao or not transacao.nsu_sitef:
            logger.warning(
                "reconciliar_tef_sem_nsu",
                extra={
                    "event": "reconciliar_tef_sem_nsu",
                    "pagamento_id": str(pagamento.id),
                    "venda_id": str(venda.id),
                },
            )
            resultados.append(
                {
                    **base_result,
                    "status_depois": pagamento.status,
                    "acao": "sem_nsu",
                    "motivo": "Pagamento TEF pendente sem TefTransacao com NSU.",
                }
            )
            continue

        try:
            tef_client = tef_client_factory(terminal)
        except Exception as e:
            logger.exception(
                "reconciliar_tef_erro_client_factory",
                extra={
                    "event": "reconciliar_tef_erro_client_factory",
                    "pagamento_id": str(pagamento.id),
                    "venda_id": str(venda.id),
                    "erro": str(e),
                },
            )
            resultados.append(
                {
                    **base_result,
                    "status_depois": pagamento.status,
                    "acao": "erro",
                    "motivo": f"Falha ao obter tef_client: {e}",
                }
            )
            continue

        try:
            with transaction.atomic():
                _resultado = _processar_pagamento_tef_pendente(
                    pagamento=pagamento,
                    tef_client=tef_client,
                    nsu_sitef=transacao.nsu_sitef,
                    nsu_host=transacao.nsu_host,
                )
            resultados.append({**base_result, **_resultado})
        except Exception as e:
            logger.exception(
                "reconciliar_tef_erro_processamento",
                extra={
                    "event": "reconciliar_tef_erro_processamento",
                    "pagamento_id": str(pagamento.id),
                    "venda_id": str(venda.id),
                    "erro": str(e),
                },
            )
            resultados.append(
                {
                    **base_result,
                    "status_depois": pagamento.status,
                    "acao": "erro",
                    "motivo": f"Exceção ao reconciliar pagamento TEF: {e}",
                }
            )

    return resultados


def _processar_pagamento_tef_pendente(
    *,
    pagamento,
    tef_client,
    nsu_sitef: str,
    nsu_host: str | None = None,
) -> Dict[str, Any]:
    """
    Consulta a adquirente sobre o status da transação TEF e atualiza o pagamento.

    Espera que o client TEF implemente algo como:

        resp = tef_client.consultar_transacao(
            nsu_sitef=nsu_sitef,
            nsu_host=nsu_host,
            valor=pagamento.valor_solicitado,
        )

    E que `resp` possua (como attr ou dict):
      - autorizada: bool (ou status textual equivalente)
      - negada: bool   (opcional; se ausente, derivado do status textual)
      - finalizada: bool (ou inferido como True se não existir)
      - codigo_retorno: str (opcional)
      - mensagem_retorno: str (opcional)
      - valor_confirmado: Decimal | str | None
    """
    from decimal import Decimal
    from vendas.services.pagamentos.iniciar_pagamento_service import registrar_pagamento_service
   

    def _get(obj: Any, attr: str, default: Any = None) -> Any:
        if hasattr(obj, attr):
            return getattr(obj, attr)
        if isinstance(obj, dict):
            return obj.get(attr, default)
        return default

    logger.info(
        "reconciliar_tef_consulta_inicio",
        extra={
            "event": "reconciliar_tef_consulta_inicio",
            "pagamento_id": str(pagamento.id),
            "venda_id": str(pagamento.venda_id),
            "nsu_sitef": nsu_sitef,
            "nsu_host": nsu_host,
        },
    )

    resp = tef_client.consultar_transacao(
        nsu_sitef=nsu_sitef,
        nsu_host=nsu_host,
        valor=pagamento.valor_solicitado,
    )

    status_raw = str(_get(resp, "status", "") or "").upper()

    autorizada_flag = _get(resp, "autorizada", None)
    negada_flag = _get(resp, "negada", None)

    if autorizada_flag is None:
        autorizada = status_raw in {"AUTORIZADA", "APROVADA", "APROVADO", "OK"}
    else:
        autorizada = bool(autorizada_flag)

    if negada_flag is None:
        negada = status_raw in {"NEGADA", "NEGADO", "RECUSADO", "CANCELADO"}
    else:
        negada = bool(negada_flag)

    finalizada = bool(_get(resp, "finalizada", True))
    codigo_retorno = _get(resp, "codigo_retorno") or _get(resp, "codigo")
    mensagem_retorno = _get(resp, "mensagem_retorno") or _get(resp, "mensagem")
    valor_confirmado_raw = _get(resp, "valor_confirmado", None)

    valor_confirmado = None
    if valor_confirmado_raw is not None:
        valor_confirmado = Decimal(str(valor_confirmado_raw))

    if not finalizada:
        logger.info(
            "reconciliar_tef_ainda_pendente",
            extra={
                "event": "reconciliar_tef_ainda_pendente",
                "pagamento_id": str(pagamento.id),
                "venda_id": str(pagamento.venda_id),
                "nsu_sitef": nsu_sitef,
                "codigo_retorno": codigo_retorno,
                "mensagem_retorno": mensagem_retorno,
            },
        )
        return {
            "status_depois": pagamento.status,
            "acao": "mantido",
            "motivo": "Transação ainda pendente na adquirente.",
        }

    # Finalizada + autorizada
    if autorizada and not negada:
        registrar_pagamento_service(
            pagamento=pagamento,
            operador=getattr(pagamento, "operador", None),
            valor=valor_confirmado or pagamento.valor_solicitado,
            autorizado=True,
            nsu_sitef=nsu_sitef,
            nsu_host=nsu_host,
            codigo_autorizacao=_get(resp, "codigo_autorizacao"),
            codigo_retorno=codigo_retorno,
            mensagem_retorno=mensagem_retorno,
            valor_confirmado=valor_confirmado,
            raw_request=None,
            raw_response=getattr(resp, "raw", None) if not isinstance(resp, dict) else resp,
        )

        pagamento.refresh_from_db()

        logger.info(
            "reconciliar_tef_autorizado",
            extra={
                "event": "reconciliar_tef_autorizado",
                "pagamento_id": str(pagamento.id),
                "venda_id": str(pagamento.venda_id),
                "nsu_sitef": nsu_sitef,
                "codigo_retorno": codigo_retorno,
                "mensagem_retorno": mensagem_retorno,
            },
        )

        return {
            "status_depois": pagamento.status,
            "acao": "atualizado",
            "motivo": "Transação autorizada pela adquirente.",
        }

    # Finalizada e NÃO autorizada → NEGADA
    registrar_pagamento_service(
        pagamento=pagamento,
        operador=getattr(pagamento, "operador", None),
        valor=pagamento.valor_solicitado,
        autorizado=False,
        nsu_sitef=nsu_sitef,
        nsu_host=nsu_host,
        codigo_autorizacao=None,
        codigo_retorno=codigo_retorno,
        mensagem_retorno=mensagem_retorno,
        valor_confirmado=None,
        raw_request=None,
        raw_response=getattr(resp, "raw", None) if not isinstance(resp, dict) else resp,
    )

    pagamento.refresh_from_db()

    logger.info(
        "reconciliar_tef_negada",
        extra={
            "event": "reconciliar_tef_negada",
            "pagamento_id": str(pagamento.id),
            "venda_id": str(pagamento.venda_id),
            "nsu_sitef": nsu_sitef,
            "codigo_retorno": codigo_retorno,
            "mensagem_retorno": mensagem_retorno,
        },
    )

    return {
        "status_depois": pagamento.status,
        "acao": "atualizado",
        "motivo": "Transação não autorizada pela adquirente.",
    }
