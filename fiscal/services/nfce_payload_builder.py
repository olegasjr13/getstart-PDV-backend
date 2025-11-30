# fiscal/services/nfce_payload_builder.py

from __future__ import annotations

import hashlib
import json
from decimal import Decimal
from typing import Any, Dict, Iterable, List, Optional


class NfcePayloadBuilder:
    """
    Responsável por montar o payload NFC-e interno, que será enviado ao
    parceiro fiscal (NDD, Tecnospeed, PlugNotas, etc.).

    Pontos importantes:
    - Determinístico: mesmo input → mesmo JSON → mesmo hash.
    - Não assina, não envia para SEFAZ: apenas monta a estrutura.
    - Não depende diretamente de models do Django (duck-typing).
    """

    def __init__(self, venda: Any):
        self.venda = venda

    # ------------------------------------------------------------------
    # Helpers de collections (funciona com Manager/QuerySet ou lista)
    # ------------------------------------------------------------------
    def _iter_itens(self) -> Iterable[Any]:
        itens = getattr(self.venda, "itens", [])
        if hasattr(itens, "all"):
            qs = itens.all()
            if hasattr(qs, "order_by"):
                return qs.order_by("id")
            return list(qs)
        return list(itens)

    def _iter_pagamentos(self) -> Iterable[Any]:
        pagamentos = getattr(self.venda, "pagamentos", [])
        if hasattr(pagamentos, "all"):
            qs = pagamentos.all()
            if hasattr(qs, "order_by"):
                return qs.order_by("id")
            return list(qs)
        return list(pagamentos)

    # ------------------------------------------------------------------
    # Blocos principais do payload
    # ------------------------------------------------------------------
    def _build_identificacao(self) -> Dict[str, Any]:
        filial = getattr(self.venda, "filial", None)
        endereco = getattr(filial, "endereco", None) if filial else None
        municipio = getattr(endereco, "municipio", None) if endereco else None
        uf = getattr(municipio, "uf", None) if municipio else None

        # Ambiente: se filial tiver campo/flag de ambiente, usa; senão assume produção
        ambiente = getattr(filial, "ambiente", "producao")
        tp_amb = "2" if str(ambiente).lower().startswith("homolog") else "1"

        return {
            "modelo": "65",  # NFC-e
            "serie": getattr(self.venda, "serie", None),
            "numero": getattr(self.venda, "numero", None),
            "tpAmb": tp_amb,
            "cUF": getattr(uf, "codigo_ibge", None),
            "UF": getattr(uf, "sigla", None),
            "cMunFG": getattr(municipio, "codigo_ibge", None),
            "xMunFG": getattr(municipio, "nome", None),
        }

    def _build_emitente(self) -> Dict[str, Any]:
        filial = getattr(self.venda, "filial", None)
        endereco = getattr(filial, "endereco", None) if filial else None

        # Endereco pode ter helpers como uf/cPais/xPais; usamos se existirem
        return {
            "CNPJ": getattr(filial, "cnpj", None),
            "xNome": getattr(filial, "razao_social", None),
            "xFant": getattr(filial, "nome_fantasia", None),
            "IE": getattr(filial, "inscricao_estadual", None),
            "enderEmit": {
                "UF": getattr(endereco, "uf", None),
                "cMun": getattr(getattr(endereco, "municipio", None), "codigo_ibge", None)
                if endereco
                else None,
                "xMun": getattr(getattr(endereco, "municipio", None), "nome", None)
                if endereco
                else None,
                "CEP": getattr(endereco, "cep", None),
            }
            if endereco
            else None,
        }

    def _build_destinatario(self) -> Dict[str, Any]:
        """
        Usa cpf_na_nota (modelo atual da Venda). Se não houver, retorna indIEDest=9.
        """
        cpf_raw = getattr(self.venda, "cpf_na_nota", None)
        if not cpf_raw:
            return {"indIEDest": "9"}

        cpf = "".join(ch for ch in str(cpf_raw) if ch.isdigit())
        dest: Dict[str, Any] = {"indIEDest": "9"}

        if len(cpf) == 11:
            dest["CPF"] = cpf
        elif len(cpf) == 14:
            dest["CNPJ"] = cpf

        return dest

    def _build_tributos_item(self, item: Any) -> Dict[str, Any]:
        """
        Monta um bloco simples de tributos baseado em campos típicos de Produto.
        Todos os campos são opcionais (usamos getattr defensivo).
        """
        produto = getattr(item, "produto", None)

        def dec(val: Any) -> str:
            if val is None:
                return "0.00"
            if isinstance(val, Decimal):
                return str(val)
            return str(Decimal(str(val)))

        return {
            "icms": {
                "orig": getattr(produto, "origem_mercadoria", None),
                "cst": getattr(produto, "cst_icms", None) or getattr(produto, "csosn", None),
                "pICMS": dec(getattr(produto, "aliquota_icms", None)),
            },
            "pis": {
                "cst": getattr(produto, "cst_pis", None),
                "pPIS": dec(getattr(produto, "aliquota_pis", None)),
            },
            "cofins": {
                "cst": getattr(produto, "cst_cofins", None),
                "pCOFINS": dec(getattr(produto, "aliquota_cofins", None)),
            },
        }

    def _build_itens(self) -> List[Dict[str, Any]]:
        itens_payload: List[Dict[str, Any]] = []

        for item in self._iter_itens():
            produto = getattr(item, "produto", None)
            ncm = getattr(produto, "ncm", None) if produto else None
            unidade = getattr(produto, "unidade_comercial", None) if produto else None

            def to_str_decimal(val: Any) -> str:
                if isinstance(val, Decimal):
                    return str(val)
                return str(Decimal(str(val)))

            itens_payload.append(
                {
                    "codigo": getattr(produto, "codigo_interno", None),
                    "descricao": getattr(produto, "descricao", None),
                    "ncm": getattr(ncm, "codigo", None),
                    "cfop": getattr(produto, "cfop_venda_dentro_estado", None),
                    "unidade": getattr(unidade, "sigla", None),
                    "quantidade": to_str_decimal(getattr(item, "quantidade", Decimal("0"))),
                    "valor_unitario": to_str_decimal(getattr(item, "valor_unitario", Decimal("0"))),
                    "valor_total": to_str_decimal(getattr(item, "valor_total", Decimal("0"))),
                    "tributos": self._build_tributos_item(item),
                }
            )

        return itens_payload

    def _build_pagamentos(self) -> List[Dict[str, Any]]:
        pagamentos_payload: List[Dict[str, Any]] = []

        for pg in self._iter_pagamentos():
            metodo = getattr(pg, "metodo_pagamento", None)

            def to_str_decimal(val: Any) -> str:
                if val is None:
                    return "0.00"
                if isinstance(val, Decimal):
                    return str(val)
                return str(Decimal(str(val)))

            valor = getattr(pg, "valor_confirmado", None)
            if valor is None:
                valor = getattr(pg, "valor_solicitado", None)

            pagamentos_payload.append(
                {
                    "codigo_fiscal": getattr(metodo, "codigo_fiscal", None),
                    "descricao_metodo": getattr(metodo, "descricao", None),
                    "valor": to_str_decimal(valor),
                }
            )

        return pagamentos_payload

    # ------------------------------------------------------------------
    # Interface pública
    # ------------------------------------------------------------------
    def build(self) -> Dict[str, Any]:
        """
        Constrói o payload NFC-e em dicionário pronto para serializar em JSON.
        Não assina, não gera XML, apenas o "corpo" lógico da nota.
        """
        return {
            "identificacao": self._build_identificacao(),
            "emitente": self._build_emitente(),
            "destinatario": self._build_destinatario(),
            "itens": self._build_itens(),
            "pagamentos": self._build_pagamentos(),
        }

    @staticmethod
    def gerar_hash(payload: Dict[str, Any]) -> str:
        """
        Gera hash SHA-256 determinístico baseado no JSON ordenado.
        """
        payload_str = json.dumps(payload, sort_keys=True, ensure_ascii=False)
        return hashlib.sha256(payload_str.encode("utf-8")).hexdigest()
