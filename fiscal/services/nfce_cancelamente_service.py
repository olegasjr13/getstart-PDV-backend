# fiscal/services/nfce_cancelamento_service.py

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Any, Dict, Optional, Union
from uuid import UUID

from django.apps import apps
from django.core.exceptions import ValidationError
from django.db import transaction

logger = logging.getLogger(__name__)


@dataclass
class NfceCancelamentoResult:
    """
    Resultado estruturado do cancelamento de NFC-e.

    - sucesso: operação de cancelamento foi concluída com sucesso (idempotente ou efetiva)
    - ja_cancelada: nota já estava cancelada antes desta chamada
    - codigo_retorno / mensagem_retorno: dados retornados pela API fiscal / SEFAZ
    - protocolo_cancelamento: protocolo gerado pela SEFAZ, se houver
    - raw_request / raw_response: dados crus para trilha de auditoria (opcional)
    """
    sucesso: bool
    ja_cancelada: bool
    codigo_retorno: Optional[str]
    mensagem_retorno: Optional[str]
    protocolo_cancelamento: Optional[str]
    raw_request: Optional[Any] = None
    raw_response: Optional[Any] = None


def _get(obj: Any, attr: str, default: Any = None) -> Any:
    """
    Helper genérico para acessar atributo ou chave de dicionário.
    """
    if hasattr(obj, attr):
        return getattr(obj, attr)
    if isinstance(obj, dict):
        return obj.get(attr, default)
    return default


def _obter_nfce_documento_para_cancelamento(*, venda) -> Any:
    """
    Localiza o NfceDocumento associado à venda, de forma defensiva.

    Regras:
      - Se o modelo tiver FK 'venda' -> filtra por venda.
      - Senão, se tiver campo 'venda_id' simples -> filtra por venda.id.
      - Caso não exista vínculo -> levanta ValidationError explicando que
        para cancelamento fiscal é OBRIGATÓRIO vincular a NFC-e à venda.

    Em todos os casos, se múltiplos documentos forem encontrados, escolhe o
    mais recente (created_at desc, id desc).
    """
    NfceDocumento = apps.get_model("fiscal", "NfceDocumento")
    meta = NfceDocumento._meta
    field_names = {f.name for f in meta.get_fields()}

    qs = NfceDocumento.objects.all()

    if "venda" in field_names:
        qs = qs.filter(venda=venda)
    elif "venda_id" in field_names:
        qs = qs.filter(venda_id=venda.id)
    else:
        # Aqui não dá para “adivinhar” o documento fiscal correto.
        # Em ambiente de produção, isso seria um risco gravíssimo
        # (“cancelar venda sem cancelar NFC-e”).
        raise ValidationError(
            "Modelo NfceDocumento não possui vínculo com Venda. "
            "Para permitir cancelamento fiscal seguro, crie um campo "
            "venda (FK) ou venda_id e associe a NFC-e à venda."
        )

    nfce_doc = (
        qs.order_by("-created_at", "-id").first()
        if hasattr(NfceDocumento, "created_at")
        else qs.order_by("-id").first()
    )

    if nfce_doc is None:
        raise ValidationError(
            "Nenhum NfceDocumento encontrado para esta venda. "
            "Não é permitido cancelar venda NFCE sem localizar o documento fiscal."
        )

    return nfce_doc


@transaction.atomic
def cancelar_nfce_da_venda(
    *,
    venda,
    operador,
    sefaz_client,
    motivo: str = "Cancelamento de venda no PDV.",
    request_id: Optional[Union[str, UUID]] = None,
) -> NfceCancelamentoResult:
    """
    Cancela a NFC-e associada à venda usando o cliente fiscal (sefaz_client) injetado.

    Responsabilidades:
      - Verificar se a venda está configurada para documento_fiscal_tipo='NFCE'.
      - Localizar o NfceDocumento associado à venda (forma defensiva).
      - Tratar idempotência: se a NFC-e já estiver CANCELADA, apenas loga e retorna sucesso.
      - Chamar sefaz_client.cancelar_nfce(...) com os parâmetros corretos.
      - Atualizar o NfceDocumento com status de cancelamento, protocolo e mensagens.
      - Não mexer no status da venda (isso é responsabilidade do orquestrador
        cancelar_venda_completo / state machine da venda).

    Esperado do sefaz_client.cancelar_nfce:
      resp = sefaz_client.cancelar_nfce(
          chave_acesso=nfce_doc.chave_acesso,
          protocolo_autorizacao=nfce_doc.protocolo_autorizacao,
          motivo=motivo,
          request_id=str(request_id) if request_id else None,
      )

    E que `resp` possua (como attr ou dict):
      - sucesso: bool
      - codigo_retorno ou codigo
      - mensagem_retorno ou mensagem
      - protocolo_cancelamento (opcional)
      - raw_request / raw_response (opcional) para trilha de auditoria
    """

    if sefaz_client is None:
        raise ValidationError("sefaz_client é obrigatório para cancelar NFC-e.")

    doc_tipo = getattr(venda, "documento_fiscal_tipo", None)
    if doc_tipo != "NFCE":
        raise ValidationError(
            "cancelar_nfce_da_venda só deve ser usado para vendas com documento_fiscal_tipo = 'NFCE'."
        )

    # Localiza o documento fiscal associado (ou falha de forma explícita).
    nfce_doc = _obter_nfce_documento_para_cancelamento(venda=venda)

    status_atual = (getattr(nfce_doc, "status", "") or "").upper()

    logger.info(
        "nfce_cancelamento_inicio",
        extra={
            "event": "nfce_cancelamento_inicio",
            "venda_id": str(venda.id),
            "nfce_id": str(getattr(nfce_doc, "id", None)),
            "chave_acesso": getattr(nfce_doc, "chave_acesso", None),
            "status_atual": status_atual,
            "operador_id": str(getattr(operador, "id", None)),
            "request_id": str(request_id) if request_id else None,
        },
    )

    # Idempotência: se já estiver CANCELADA, não chama SEFAZ novamente.
    if status_atual in {"CANCELADA", "CANC", "CANCELADO"}:
        logger.info(
            "nfce_cancelamento_idempotente_ja_cancelada",
            extra={
                "event": "nfce_cancelamento_idempotente_ja_cancelada",
                "venda_id": str(venda.id),
                "nfce_id": str(getattr(nfce_doc, "id", None)),
                "status_atual": status_atual,
                "request_id": str(request_id) if request_id else None,
            },
        )
        return NfceCancelamentoResult(
            sucesso=True,
            ja_cancelada=True,
            codigo_retorno=None,
            mensagem_retorno="NFC-e já se encontra cancelada. Operação idempotente.",
            protocolo_cancelamento=getattr(nfce_doc, "protocolo_cancelamento", None),
        )

    # Se a nota não está AUTORIZADA, é perigoso tentar cancelar direto na SEFAZ.
    # Em muitos cenários, só notas AUTORIZADAS podem ser canceladas.
    if status_atual not in {"AUTORIZADA", "AUT"}:
        raise ValidationError(
            f"NFC-e associada à venda não está em status elegível para cancelamento. "
            f"Status atual: {status_atual}"
        )

    chave_acesso = getattr(nfce_doc, "chave_acesso", None)
    protocolo_autorizacao = getattr(nfce_doc, "protocolo_autorizacao", None)

    if not chave_acesso or not protocolo_autorizacao:
        raise ValidationError(
            "NfceDocumento não possui chave_acesso e/ou protocolo_autorizacao "
            "preenchidos. Não é seguro tentar cancelar sem esses dados."
        )

    # Chamada ao client fiscal / SEFAZ
    resp = sefaz_client.cancelar_nfce(
        chave_acesso=chave_acesso,
        protocolo_autorizacao=protocolo_autorizacao,
        motivo=motivo,
        request_id=str(request_id) if request_id else None,
    )

    sucesso = bool(_get(resp, "sucesso", False))
    codigo_retorno = _get(resp, "codigo_retorno") or _get(resp, "codigo")
    mensagem_retorno = _get(resp, "mensagem_retorno") or _get(resp, "mensagem")
    protocolo_cancelamento = _get(resp, "protocolo_cancelamento") or _get(
        resp, "protocolo"
    )

    raw_request = _get(resp, "raw_request", None)
    raw_response = _get(resp, "raw_response", resp)

    if not sucesso:
        logger.error(
            "nfce_cancelamento_falha",
            extra={
                "event": "nfce_cancelamento_falha",
                "venda_id": str(venda.id),
                "nfce_id": str(getattr(nfce_doc, "id", None)),
                "chave_acesso": chave_acesso,
                "codigo_retorno": codigo_retorno,
                "mensagem_retorno": mensagem_retorno,
                "request_id": str(request_id) if request_id else None,
            },
        )
        # Não alteramos status/local, apenas registramos retorno.
        # Quem chamou decide se tenta reprocessar depois.
        return NfceCancelamentoResult(
            sucesso=False,
            ja_cancelada=False,
            codigo_retorno=codigo_retorno,
            mensagem_retorno=mensagem_retorno,
            protocolo_cancelamento=protocolo_cancelamento,
            raw_request=raw_request,
            raw_response=raw_response,
        )

    # Sucesso → atualiza o documento NFC-e para CANCELADA + protocolo
    if hasattr(nfce_doc, "status"):
        nfce_doc.status = "CANCELADA"
    if hasattr(nfce_doc, "protocolo_cancelamento"):
        nfce_doc.protocolo_cancelamento = protocolo_cancelamento
    if hasattr(nfce_doc, "mensagem_cancelamento"):
        nfce_doc.mensagem_cancelamento = mensagem_retorno

    campos_update = []
    if hasattr(nfce_doc, "status"):
        campos_update.append("status")
    if hasattr(nfce_doc, "protocolo_cancelamento"):
        campos_update.append("protocolo_cancelamento")
    if hasattr(nfce_doc, "mensagem_cancelamento"):
        campos_update.append("mensagem_cancelamento")

    if campos_update:
        nfce_doc.save(update_fields=campos_update)
    else:
        # fallback: salva tudo se não conseguimos montar update_fields
        nfce_doc.save()

    logger.info(
        "nfce_cancelamento_sucesso",
        extra={
            "event": "nfce_cancelamento_sucesso",
            "venda_id": str(venda.id),
            "nfce_id": str(getattr(nfce_doc, "id", None)),
            "chave_acesso": chave_acesso,
            "protocolo_cancelamento": protocolo_cancelamento,
            "codigo_retorno": codigo_retorno,
            "mensagem_retorno": mensagem_retorno,
            "request_id": str(request_id) if request_id else None,
        },
    )

    return NfceCancelamentoResult(
        sucesso=True,
        ja_cancelada=False,
        codigo_retorno=codigo_retorno,
        mensagem_retorno=mensagem_retorno,
        protocolo_cancelamento=protocolo_cancelamento,
        raw_request=raw_request,
        raw_response=raw_response,
    )
