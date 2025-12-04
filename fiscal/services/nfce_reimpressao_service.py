from __future__ import annotations

import logging
from dataclasses import dataclass, asdict
from typing import Any, List, Optional

from django.core.exceptions import ValidationError

from fiscal.models.nfce_models import NfceDocumento
from fiscal.models.nfce_reimpressao_models import NfceReimpressao  # já tínhamos definido esse model

logger = logging.getLogger(__name__)


@dataclass
class ReimpressaoNfceResult:
    venda_id: str
    nfce_id: str
    numero: int
    serie: int
    chave_acesso: str
    danfe_url: Optional[str]
    danfe_pdf_base64: Optional[str]
    erros: List[str]

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


def _obter_nfce_da_venda(venda) -> NfceDocumento:
    """
    Busca a NFC-e relacionada à venda.

    Aqui estou usando um critério conservador baseado em filial/terminal.
    No mundo real, o ideal é refinar com série/número da venda
    (ex.: campos documento_fiscal_serie / documento_fiscal_numero da Venda).
    """
    qs = NfceDocumento.objects.filter(
        filial=venda.filial,
        terminal=venda.terminal,
    ).order_by("-created_at")

    nfce = qs.first()
    if not nfce:
        raise ValidationError("NFC-e não encontrada para esta venda.")

    return nfce


def reimprimir_nfce(
    *,
    venda,
    operador,
    request_id: Optional[str] = None,
    sefaz_client: Optional[Any] = None,
) -> ReimpressaoNfceResult:
    """
    Reimprime a DANFE NFC-e associada à venda.

    Regras:
      - Venda deve ter documento_fiscal_tipo = 'NFCE'.
      - Localizamos a NFC-e pelo contexto da venda (filial/terminal).
      - Preferimos usar url_danfe/danfe_pdf_base64 já armazenados.
      - Se não houver cache, podemos reconstruir via sefaz_client.
    """

    if getattr(venda, "documento_fiscal_tipo", None) != "NFCE":
        raise ValidationError("Venda não está associada a NFC-e para reimpressão.")

    nfce = _obter_nfce_da_venda(venda)

    erros: list[str] = []
    danfe_url = nfce.url_danfe
    danfe_pdf_base64 = nfce.danfe_pdf_base64

    # Se não tiver cache de DANFE, tenta regenerar via sefaz_client (se fornecido)
    if not danfe_url and sefaz_client is not None:
        try:
            logger.info(
                "Regerando DANFE NFC-e via sefaz_client. chave_acesso=%s request_id=%s",
                nfce.chave_acesso,
                request_id,
            )
            resp = sefaz_client.gerar_danfe(chave_acesso=nfce.chave_acesso)
            danfe_url = resp.get("danfe_url")
            danfe_pdf_base64 = resp.get("pdf_base64")
        except Exception as exc:
            logger.exception(
                "Falha ao regenerar DANFE NFC-e. chave_acesso=%s request_id=%s",
                nfce.chave_acesso,
                request_id,
            )
            erros.append(f"Falha ao regenerar DANFE NFC-e: {exc}")

    if not danfe_url and not danfe_pdf_base64 and not erros:
        # Nem cache, nem cliente SEFAZ → não tem como reimprimir
        raise ValidationError("Não foi possível obter DANFE para reimpressão.")

    # Audit trail da reimpressão
    NfceReimpressao.objects.create(
        nfce=nfce,
        operador=operador,
        request_id=str(request_id) if request_id else None,
    )

    result = ReimpressaoNfceResult(
        venda_id=str(venda.id),
        nfce_id=str(nfce.id),
        numero=nfce.numero,
        serie=nfce.serie,
        chave_acesso=nfce.chave_acesso,
        danfe_url=danfe_url,
        danfe_pdf_base64=danfe_pdf_base64,
        erros=erros,
    )

    logger.info(
        "ReimpressaoNfceResult gerado. venda_id=%s nfce_id=%s result=%s",
        venda.id,
        nfce.id,
        result.as_dict(),
    )

    return result
