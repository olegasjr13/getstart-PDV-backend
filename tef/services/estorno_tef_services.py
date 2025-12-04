# tef/services/estorno_tef_services.py

from __future__ import annotations

import logging
from dataclasses import dataclass
from decimal import Decimal
from typing import Any, Callable, Dict, List, Optional, Union
from uuid import UUID

from django.apps import apps
from django.core.exceptions import ValidationError
from django.db import transaction


from tef.sanitizer import sanitize_tef_payload
from vendas.models.venda_pagamentos_models import StatusPagamento
from vendas.services.pagamentos.iniciar_pagamento_service import registrar_pagamento_service

logger = logging.getLogger(__name__)


@dataclass
class EstornoTEFPagamentoResumo:
    pagamento_id: Any
    status_antes: str
    status_depois: str
    acao: str  # "estornado" | "sem_nsu" | "erro_tef"
    sucesso: bool
    codigo_retorno: Optional[str] = None
    mensagem_retorno: Optional[str] = None


def _get(obj: Any, attr: str, default: Any = None) -> Any:
    """
    Helper para acessar atributos ou chaves de dicionário.
    """
    if hasattr(obj, attr):
        return getattr(obj, attr)
    if isinstance(obj, dict):
        return obj.get(attr, default)
    return default


def _estornar_pagamento_tef_individual(
    *,
    pagamento,
    tef_client: Any,
) -> EstornoTEFPagamentoResumo:
    """
    Realiza o estorno TEF de UM pagamento autorizado.

    Regras:
      - Localiza a última TefTransacao com NSU para esse pagamento.
      - Se não houver NSU → não tenta estorno, retorna 'sem_nsu'.
      - Chama tef_client.estornar_transacao(...)
      - Se sucesso → chama registrar_pagamento_service(autorizado=False, ...)
        para tirar o pagamento do status AUTORIZADO.
    """

    TefTransacao = apps.get_model("tef", "TefTransacao")

    status_anterior = pagamento.status

    transacao = (
        TefTransacao.objects.filter(pagamento=pagamento)
        .order_by("-created_at", "-id")
        .first()
    )

    if not transacao or not transacao.nsu_sitef:
        logger.warning(
            "estorno_tef_sem_nsu",
            extra={
                "event": "estorno_tef_sem_nsu",
                "pagamento_id": str(pagamento.id),
                "venda_id": str(pagamento.venda_id),
            },
        )
        return EstornoTEFPagamentoResumo(
            pagamento_id=pagamento.id,
            status_antes=status_anterior,
            status_depois=pagamento.status,
            acao="sem_nsu",
            sucesso=False,
            codigo_retorno=None,
            mensagem_retorno="Pagamento TEF não possui TefTransacao com NSU para estorno.",
        )

    venda = pagamento.venda
    terminal = getattr(venda, "terminal", None)

    logger.info(
        "estorno_tef_inicio",
        extra={
            "event": "estorno_tef_inicio",
            "pagamento_id": str(pagamento.id),
            "venda_id": str(venda.id),
            "nsu_sitef": transacao.nsu_sitef,
            "nsu_host": transacao.nsu_host,
            "terminal_id": str(getattr(terminal, "id", None)) if terminal else None,
        },
    )

    # Requisição de estorno para o cliente TEF
    req = {
        "pagamento": pagamento,
        "venda": venda,
        "valor": pagamento.valor_solicitado,
        "nsu_sitef": transacao.nsu_sitef,
        "nsu_host": transacao.nsu_host,
        "identificador_pdv": str(getattr(terminal, "identificador", "")) if terminal else "",
    }

    # Chamada ao client TEF
    resp = tef_client.estornar_transacao(req)

    estornado = bool(_get(resp, "estornado", False) or _get(resp, "sucesso", False))
    codigo_retorno = _get(resp, "codigo_retorno") or _get(resp, "codigo")
    mensagem_retorno = _get(resp, "mensagem_retorno") or _get(resp, "mensagem")

    raw_request_sanitized = sanitize_tef_payload(_get(resp, "raw_request", None))
    raw_response_sanitized = sanitize_tef_payload(_get(resp, "raw_response", resp))

    # Sempre registramos uma TefTransacao de estorno para trilha de auditoria.
    TefTransacao.objects.create(
        pagamento=pagamento,
        venda=venda,
        filial=venda.filial,
        terminal=terminal,
        nsu_sitef=transacao.nsu_sitef,
        nsu_host=transacao.nsu_host,
        codigo_retorno=codigo_retorno,
        mensagem_retorno=mensagem_retorno,
        # valor_transacao negativo para indicar estorno (convencional)
        valor_transacao=Decimal("0.00") - pagamento.valor_solicitado,
        raw_request=raw_request_sanitized,
        raw_response=raw_response_sanitized,
    )

    if not estornado:
        logger.error(
            "estorno_tef_falha",
            extra={
                "event": "estorno_tef_falha",
                "pagamento_id": str(pagamento.id),
                "venda_id": str(venda.id),
                "nsu_sitef": transacao.nsu_sitef,
                "codigo_retorno": codigo_retorno,
                "mensagem_retorno": mensagem_retorno,
            },
        )
        return EstornoTEFPagamentoResumo(
            pagamento_id=pagamento.id,
            status_antes=status_anterior,
            status_depois=pagamento.status,
            acao="erro_tef",
            sucesso=False,
            codigo_retorno=codigo_retorno,
            mensagem_retorno=mensagem_retorno,
        )

    # Se estorno OK → usamos o mesmo fluxo de registrar_pagamento_service
    # com autorizado=False para tirar o pagamento de AUTORIZADO e ajustar valores.
    registrar_pagamento_service(
        pagamento=pagamento,
        autorizado=False,
        nsu_sitef=transacao.nsu_sitef,
        nsu_host=transacao.nsu_host,
        codigo_autorizacao=_get(resp, "codigo_autorizacao"),
        codigo_retorno=codigo_retorno,
        mensagem_retorno=mensagem_retorno,
        # Para estorno, o valor confirmado financeiro é 0 (ou negativo, dependendo da
        # política; aqui usamos 0.00 pois o estorno "zera" o efeito do pagamento).
        valor_confirmado=Decimal("0.00"),
        raw_request=raw_request_sanitized,
        raw_response=raw_response_sanitized,
    )

    pagamento.refresh_from_db()

    logger.info(
        "estorno_tef_sucesso",
        extra={
            "event": "estorno_tef_sucesso",
            "pagamento_id": str(pagamento.id),
            "venda_id": str(venda.id),
            "nsu_sitef": transacao.nsu_sitef,
            "codigo_retorno": codigo_retorno,
            "mensagem_retorno": mensagem_retorno,
        },
    )

    return EstornoTEFPagamentoResumo(
        pagamento_id=pagamento.id,
        status_antes=status_anterior,
        status_depois=pagamento.status,
        acao="estornado",
        sucesso=True,
        codigo_retorno=codigo_retorno,
        mensagem_retorno=mensagem_retorno,
    )


def estornar_pagamentos_tef_da_venda(
    *,
    venda,
    operador,
    tef_client_factory: Callable[[Any], Any],
    request_id: Optional[Union[str, UUID]] = None,
) -> Dict[str, Any]:
    """
    Estorna TODOS os pagamentos TEF AUTORIZADOS de uma venda.

    Regras:
      - Busca pagamentos TEF com status AUTORIZADO.
      - Para cada pagamento:
          * Obtém client TEF via tef_client_factory(terminal).
          * Tenta estornar via _estornar_pagamento_tef_individual.
      - Retorna um resumo com sucesso_global e detalhamento por pagamento.

    Retorno (exemplo):

    {
      "venda_id": "...",
      "total_pagamentos_tef_autorizados": 2,
      "total_sucesso": 2,
      "total_falha": 0,
      "detalhes": [
        {
          "pagamento_id": "...",
          "status_antes": "AUT",
          "status_depois": "NEG",
          "acao": "estornado",
          "sucesso": true,
          "codigo_retorno": "0",
          "mensagem_retorno": "Estorno OK"
        },
        ...
      ],
      "sucesso_global": true
    }
    """

    if tef_client_factory is None:
        raise ValidationError("tef_client_factory é obrigatório para estornar pagamentos TEF.")

    VendaPagamento = apps.get_model("vendas", "VendaPagamento")

    pagamentos_qs = VendaPagamento.objects.filter(
        venda=venda,
        utiliza_tef=True,
        status=StatusPagamento.AUTORIZADO,
    ).select_related("venda", "venda__terminal", "venda__filial")

    pagamentos = list(pagamentos_qs)

    if not pagamentos:
        logger.info(
            "estorno_tef_sem_pagamentos_autorizados",
            extra={
                "event": "estorno_tef_sem_pagamentos_autorizados",
                "venda_id": str(venda.id),
                "operador_id": str(operador.id),
                "request_id": str(request_id) if request_id else None,
            },
        )
        return {
            "venda_id": str(venda.id),
            "total_pagamentos_tef_autorizados": 0,
            "total_sucesso": 0,
            "total_falha": 0,
            "detalhes": [],
            "sucesso_global": True,
        }

    logger.info(
        "estorno_tef_venda_inicio",
        extra={
            "event": "estorno_tef_venda_inicio",
            "venda_id": str(venda.id),
            "operador_id": str(operador.id),
            "qtde_pagamentos": len(pagamentos),
            "request_id": str(request_id) if request_id else None,
        },
    )

    detalhes: List[EstornoTEFPagamentoResumo] = []

    for pagamento in pagamentos:
        venda_pg = pagamento.venda
        terminal = getattr(venda_pg, "terminal", None)

        try:
            tef_client = tef_client_factory(terminal)
        except Exception as e:
            logger.exception(
                "estorno_tef_erro_client_factory",
                extra={
                    "event": "estorno_tef_erro_client_factory",
                    "pagamento_id": str(pagamento.id),
                    "venda_id": str(venda_pg.id),
                    "erro": str(e),
                },
            )
            detalhes.append(
                EstornoTEFPagamentoResumo(
                    pagamento_id=pagamento.id,
                    status_antes=pagamento.status,
                    status_depois=pagamento.status,
                    acao="erro_tef",
                    sucesso=False,
                    codigo_retorno=None,
                    mensagem_retorno=f"Falha ao obter tef_client: {e}",
                )
            )
            continue

        try:
            with transaction.atomic():
                resumo = _estornar_pagamento_tef_individual(
                    pagamento=pagamento,
                    tef_client=tef_client,
                )
            detalhes.append(resumo)
        except Exception as e:
            logger.exception(
                "estorno_tef_erro_processamento",
                extra={
                    "event": "estorno_tef_erro_processamento",
                    "pagamento_id": str(pagamento.id),
                    "venda_id": str(venda_pg.id),
                    "erro": str(e),
                },
            )
            detalhes.append(
                EstornoTEFPagamentoResumo(
                    pagamento_id=pagamento.id,
                    status_antes=pagamento.status,
                    status_depois=pagamento.status,
                    acao="erro_tef",
                    sucesso=False,
                    codigo_retorno=None,
                    mensagem_retorno=f"Exceção ao estornar pagamento TEF: {e}",
                )
            )

    total = len(detalhes)
    total_sucesso = sum(1 for d in detalhes if d.sucesso and d.acao == "estornado")
    total_falha = total - total_sucesso
    sucesso_global = total_falha == 0

    logger.info(
        "estorno_tef_venda_fim",
        extra={
            "event": "estorno_tef_venda_fim",
            "venda_id": str(venda.id),
            "operador_id": str(operador.id),
            "qtde_pagamentos": total,
            "total_sucesso": total_sucesso,
            "total_falha": total_falha,
            "sucesso_global": sucesso_global,
            "request_id": str(request_id) if request_id else None,
        },
    )

    return {
        "venda_id": str(venda.id),
        "total_pagamentos_tef_autorizados": total,
        "total_sucesso": total_sucesso,
        "total_falha": total_falha,
        "detalhes": [d.__dict__ for d in detalhes],
        "sucesso_global": sucesso_global,
    }
