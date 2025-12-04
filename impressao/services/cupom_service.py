# impressao/services/cupom_service.py
from __future__ import annotations

from decimal import Decimal, ROUND_HALF_UP
from typing import Any, Dict, List, Optional
import logging

from django.db import transaction
from django.core.exceptions import ValidationError

from impressao.models.impressao_models import (
    ImpressaoRegistro,
    TipoDocumentoImpressao,
    StatusImpressao,
)
from vendas.models.venda_models import Venda, VendaStatus
from fiscal.models.nfce_models import NfceDocumento

logger = logging.getLogger(__name__)


def _decimal_to_str(valor: Optional[Decimal]) -> str:
    if valor is None:
        return "0.00"
    return str(valor.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))


def build_cupom_venda_payload(
    *,
    venda: Venda,
    nfce: Optional[NfceDocumento] = None,
) -> Dict[str, Any]:
    """
    Monta um payload estruturado de cupom de venda a partir da Venda e, opcionalmente,
    do NfceDocumento.

    Esse payload será consumido pelo spooler (desktop/mobile) para gerar o layout
    do cupom (papel ou PDF).
    """

    filial = venda.filial
    terminal = venda.terminal

    # Itens
    itens_payload: List[Dict[str, Any]] = []
    for item in venda.itens.all().order_by("created_at"):
        itens_payload.append(
            {
                "descricao": item.descricao,
                "quantidade": str(item.quantidade),
                "unidade": getattr(
                    getattr(item, "unidade_comercial", None),
                    "sigla",
                    "UN",
                ),
                "preco_unitario": _decimal_to_str(item.preco_unitario),
                "total_bruto": _decimal_to_str(item.total_bruto),
                "total_liquido": _decimal_to_str(item.total_liquido),
                "percentual_desconto": _decimal_to_str(
                    item.percentual_desconto or Decimal("0.00")
                ),
                "valor_desconto": _decimal_to_str(
                    item.valor_desconto or Decimal("0.00")
                ),
            }
        )

    # Pagamentos
    pagamentos_payload: List[Dict[str, Any]] = []
    for pag in venda.pagamentos.all().order_by("created_at"):
        metodo = pag.metodo_pagamento
        pagamentos_payload.append(
            {
                "metodo_codigo": getattr(metodo, "codigo", None),
                "metodo_descricao": getattr(metodo, "descricao", None),
                "valor_solicitado": _decimal_to_str(pag.valor_solicitado),
                "valor_autorizado": _decimal_to_str(pag.valor_autorizado),
                "valor_troco": _decimal_to_str(pag.valor_troco),
                "status": pag.status,
                "codigo_retorno": pag.codigo_retorno,
                "mensagem_retorno": pag.mensagem_retorno,
                "nsu_sitef": pag.nsu_sitef,
                "autorizacao": pag.codigo_autorizacao,
            }
        )

    # Dados fiscais NFC-e (se houver)
    nfce_payload: Dict[str, Any] = {}
    if nfce is not None:
        nfce_payload = {
            "serie": nfce.serie,
            "numero": nfce.numero,
            "chave_acesso": nfce.chave_acesso,
            # tenta url_qrcode, se não existir, tenta outros nomes comuns, senão None
            "url_qrcode": (
                getattr(nfce, "url_qrcode", None)
                or getattr(nfce, "url_consulta_qrcode", None)
                or getattr(nfce, "url_qr_code", None)
            ),
            "protocolo_autorizacao": getattr(
                nfce,
                "protocolo_autorizacao",
                None,
            ),
            "data_autorizacao": (
                nfce.data_autorizacao.isoformat()
                if getattr(nfce, "data_autorizacao", None)
                else None
            ),
        }

    payload: Dict[str, Any] = {
        "contexto": {
            "filial_id": str(filial.id),
            "filial_nome": getattr(filial, "nome_fantasia", None),
            "terminal_id": str(terminal.id),
            "terminal_identificador": getattr(terminal, "identificador", None),
            "venda_id": str(venda.id),
            "tipo_venda": venda.tipo_venda,
            "documento_fiscal_tipo": venda.documento_fiscal_tipo,
        },
        "cliente": {
            "cpf_na_nota": getattr(venda, "cpf_na_nota", None),
            "identificacao_cliente": getattr(venda, "identificacao_cliente", None),
        },
        "totais": {
            "total_bruto": _decimal_to_str(venda.total_bruto),
            "total_desconto": _decimal_to_str(venda.total_desconto),
            "total_liquido": _decimal_to_str(venda.total_liquido),
            "percentual_desconto_global": _decimal_to_str(
                getattr(venda, "percentual_desconto_global", Decimal("0.00"))
            ),
        },
        "itens": itens_payload,
        "pagamentos": pagamentos_payload,
        "nfce": nfce_payload,
    }

    return payload


@transaction.atomic
def solicitar_impressao_cupom_venda(
    *,
    venda: Venda,
    nfce: Optional[NfceDocumento],
    tipo_documento: str = TipoDocumentoImpressao.CUPOM_FISCAL,
    via: int = 1,
    reimpressao: bool = False,
    request_id: Optional[str] = None,
) -> ImpressaoRegistro:
    """
    Registra (de forma idempotente) um pedido de impressão de cupom de venda.

    - Não cria duplicados para mesma combinação (tipo_documento, venda, nfce, via, reimpressao).
    - Gera um payload estruturado para o spooler de impressão.
    """

    if venda.status != VendaStatus.FINALIZADA:
        raise ValidationError(
            f"Venda {venda.id} não está FINALIZADA, status atual={venda.status}. "
            "Somente vendas finalizadas podem gerar cupom de venda."
        )

    if venda.documento_fiscal_tipo != "NFCE":
        logger.info(
            "Ignorando solicitação de impressão para venda sem NFC-e. "
            "venda_id=%s documento_fiscal_tipo=%s",
            venda.id,
            venda.documento_fiscal_tipo,
        )
        raise ValidationError(
            "Somente vendas com documento fiscal NFC-e podem gerar cupom fiscal."
        )

    nfce_id = getattr(nfce, "id", None)
    idem_key = ImpressaoRegistro.build_idempotency_key(
        tipo_documento=tipo_documento,
        venda_id=str(venda.id),
        nfce_id=str(nfce_id) if nfce_id else None,
        via=via,
        reimpressao=reimpressao,
    )

    registro, created = ImpressaoRegistro.objects.select_for_update().get_or_create(
        idempotency_key=idem_key,
        defaults={
            "tipo_documento": tipo_documento,
            "venda": venda,
            "nfce_documento": nfce,
            "via": via,
            "reimpressao": reimpressao,
            "status": StatusImpressao.PENDENTE,
            "payload": build_cupom_venda_payload(venda=venda, nfce=nfce),
            "request_id": request_id,
        },
    )

    if created:
        logger.info(
            "ImpressaoRegistro criado (cupom venda). impressao_id=%s venda_id=%s "
            "tipo_documento=%s via=%s reimpressao=%s idem_key=%s",
            registro.id,
            venda.id,
            tipo_documento,
            via,
            reimpressao,
            idem_key,
        )
        return registro

    # Se já existe e está com SUCESSO e não é reimpressão -> apenas retornar
    if registro.status == StatusImpressao.SUCESSO and not reimpressao:
        logger.info(
            "Pedido de impressão já concluído com sucesso, retornando registro existente. "
            "impressao_id=%s venda_id=%s tipo_documento=%s via=%s reimpressao=%s",
            registro.id,
            venda.id,
            tipo_documento,
            via,
            reimpressao,
        )
        return registro

    # Atualiza payload e volta para PENDENTE (ex.: reprocessar)
    registro.venda = venda
    registro.nfce_documento = nfce
    registro.via = via
    registro.reimpressao = reimpressao
    registro.payload = build_cupom_venda_payload(venda=venda, nfce=nfce)
    registro.status = StatusImpressao.PENDENTE
    registro.mensagem_erro = ""
    registro.spooler_response = None
    registro.tentativas = 0
    if request_id:
        registro.request_id = request_id

    registro.save(
        update_fields=[
            "venda",
            "nfce_documento",
            "via",
            "reimpressao",
            "payload",
            "status",
            "mensagem_erro",
            "spooler_response",
            "tentativas",
            "request_id",
        ]
    )

    logger.info(
        "ImpressaoRegistro reutilizado/atualizado (cupom venda). impressao_id=%s "
        "venda_id=%s tipo_documento=%s via=%s reimpressao=%s",
        registro.id,
        venda.id,
        tipo_documento,
        via,
        reimpressao,
    )

    return registro
