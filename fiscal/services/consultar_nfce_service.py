# fiscal/services/consultar_nfce_service.py

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Any, Optional

logger = logging.getLogger(__name__)


@dataclass
class ConsultaNfceResultado:
    """
    Resultado normalizado da consulta NFC-e.

    Campos:
      - autorizada: True se a SEFAZ (via parceiro) indicar que a NFC-e está autorizada.
      - protocolo: número de protocolo de autorização (quando existir).
      - raw: payload bruto retornado pelo parceiro (dict ou estrutura similar).
    """
    autorizada: bool
    protocolo: Optional[str] = None
    raw: Optional[dict] = None


def consultar_nfce_na_sefaz(
    *,
    chave_acesso: str,
    sefaz_client: Any,
    tenant_id: Optional[str] = None,
) -> ConsultaNfceResultado:
    """
    Abstração de consulta NFC-e via parceiro fiscal (NDD, Tecnospeed, PlugNotas, etc.).

    Espera que `sefaz_client` implemente um método compatível, por exemplo:
        resp = sefaz_client.consultar_nfce(chave_acesso=chave_acesso)

    E que esse `resp` tenha, pelo menos:
        - attr/field "autorizada" (bool) OU chave "autorizada"
        - attr/field "protocolo" (str)     OU chave "protocolo"
        - attr/field "raw" (dict)          OU seja ele próprio um dict bruto

    Isso te permite:
      - No teste: usar um FakeSefazClient simples.
      - Na produção: adaptar para cada parceiro fiscal sem mudar o watcher.
    """
    if sefaz_client is None:
        raise ValueError("sefaz_client não pode ser None em consultar_nfce_na_sefaz")

    logger.info(
        "consultar_nfce_na_sefaz_inicio",
        extra={
            "event": "consultar_nfce_na_sefaz_inicio",
            "chave_acesso": chave_acesso,
            "tenant_id": tenant_id,
        },
    )

    # Chama o client do parceiro. A implementação concreta fica no client.
    resp = sefaz_client.consultar_nfce(chave_acesso=chave_acesso)

    # Tenta extrair de forma flexível (atributos ou dict)
    def _get(obj: Any, attr: str, default: Any = None) -> Any:
        if hasattr(obj, attr):
            return getattr(obj, attr)
        if isinstance(obj, dict):
            return obj.get(attr, default)
        return default

    autorizada = bool(_get(resp, "autorizada", False))
    protocolo = _get(resp, "protocolo", None)

    raw = None
    if isinstance(resp, dict):
        raw = resp
    else:
        # se o client já devolver um "raw" pronto
        raw = _get(resp, "raw", None)

    resultado = ConsultaNfceResultado(
        autorizada=autorizada,
        protocolo=protocolo,
        raw=raw,
    )

    logger.info(
        "consultar_nfce_na_sefaz_fim",
        extra={
            "event": "consultar_nfce_na_sefaz_fim",
            "chave_acesso": chave_acesso,
            "tenant_id": tenant_id,
            "autorizada": resultado.autorizada,
            "protocolo": resultado.protocolo,
        },
    )

    return resultado
