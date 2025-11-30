from __future__ import annotations

import json
import re
from typing import Any, Mapping, MutableMapping, Sequence

# Chaves que potencialmente carregam dados sensíveis de cartão
CARD_NUMBER_KEYS = {
    "card",
    "cardnumber",
    "card_number",
    "numero_cartao",
    "pan",
    "numcartao",
    "cardno",
    "cartao",
    "pan_masked",
}

CVV_KEYS = {
    "cvv",
    "cvc",
    "cvv2",
    "cod_seguranca",
    "codigo_seguranca",
}

TRACK_KEYS = {
    "track",
    "track1",
    "track2",
    "trilha",
    "trilha1",
    "trilha2",
}

EXPIRY_KEYS = {"exp", "expiry", "dt_validade", "data_validade"}

# Regex para sequências numéricas tipo PAN (13–19 dígitos)
CARD_NUMBER_REGEX = re.compile(r"(?<!\d)(\d{13,19})(?!\d)")
# Regex aproximada para faixa magnética
TRACK_REGEX = re.compile(r"%B[^?]+\?")
NON_DIGITS = re.compile(r"\D+")
CVV_TEXT_REGEX = re.compile(r"(CVV\s*[:=]\s*)(\d{3,4})", re.IGNORECASE)


def _mask_card_number(number: str) -> str:
    """
    Mascarar número de cartão, deixando apenas os 4 últimos dígitos.

    Exemplo:
      4111111111111111 -> ************1111
    """
    digits = NON_DIGITS.sub("", number or "")
    if len(digits) < 13 or len(digits) > 19:
        return number
    return f"{'*' * (len(digits) - 4)}{digits[-4:]}"


def _sanitize_value(key: str | None, value: Any) -> Any:
    """
    Sanitiza um valor escalar com base no nome da chave e em regex genéricas.
    Nunca persiste CVV nem trilhas; PAN é sempre mascarado.
    """
    key_lower = (key or "").lower()

    # Campos de cartão
    if key_lower in CARD_NUMBER_KEYS and isinstance(value, (str, int)):
        return _mask_card_number(str(value))

    # CVV nunca deve ser persistido
    if key_lower in CVV_KEYS:
        return None

    # Trilhas magnéticas nunca devem ser persistidas
    if key_lower in TRACK_KEYS and isinstance(value, (str, bytes, bytearray)):
        return None

    # Data de validade pode ser mantida (não é tão sensível sozinha)
    if key_lower in EXPIRY_KEYS and isinstance(value, (str, int)):
        return str(value)

    # Se não temos contexto de chave, aplicar regex genérica para bloquear PAN/track
    if isinstance(value, str):
        v = value

        # Remove/mascara trilhas magnéticas em texto
        v = TRACK_REGEX.sub("[TRACK_REMOVED]", v)

        # Remover/máscara de CVV em texto solto: "CVV=123" -> "CVV=***"
        v = CVV_TEXT_REGEX.sub(r"\1***", v)

        # Mascarar qualquer sequência longa de dígitos que pareça PAN
        def _repl(m: re.Match) -> str:
            return _mask_card_number(m.group(1))

        v = CARD_NUMBER_REGEX.sub(_repl, v)
        return v
    return value


def _sanitize_mapping(data: MutableMapping[str, Any]) -> MutableMapping[str, Any]:
    """
    Sanitiza recursivamente um dict (mapeamento).
    """
    for k, v in list(data.items()):
        if isinstance(v, Mapping):
            data[k] = _sanitize_mapping(dict(v))
        elif isinstance(v, Sequence) and not isinstance(v, (str, bytes, bytearray)):
            data[k] = [_sanitize_sequence_item(k, item) for item in v]
        else:
            data[k] = _sanitize_value(k, v)
    return data


def _sanitize_sequence_item(parent_key: str | None, item: Any) -> Any:
    if isinstance(item, Mapping):
        return _sanitize_mapping(dict(item))
    if isinstance(item, Sequence) and not isinstance(item, (str, bytes, bytearray)):
        return [_sanitize_sequence_item(parent_key, child) for child in item]
    return _sanitize_value(parent_key, item)


def sanitize_tef_payload(raw: Any) -> str | None:
    """
    Remove/mascara dados sensíveis de um payload TEF antes de persistir.

    Regras:
    - Nunca persiste CVV/trilhas.
    - PAN é sempre mascarado (mantém apenas 4 últimos dígitos).
    - Se o payload não for JSON/dict, aplica regex genérica sobre a string.
    - Retorna sempre uma string segura (JSON) ou None.
    """
    if raw is None:
        return None

    # Já vem como dict/lista
    if isinstance(raw, Mapping):
        safe = _sanitize_mapping(dict(raw))
        return json.dumps(safe, ensure_ascii=False)

    if isinstance(raw, Sequence) and not isinstance(raw, (str, bytes, bytearray)):
        safe_list = [_sanitize_sequence_item(None, item) for item in raw]
        return json.dumps(safe_list, ensure_ascii=False)

    # Tentar interpretar str/bytes como JSON
    if isinstance(raw, (str, bytes, bytearray)):
        text = raw.decode() if isinstance(raw, (bytes, bytearray)) else raw
        try:
            loaded = json.loads(text)
        except Exception:
            # Não é JSON → sanitizar string "crua"
            return _sanitize_value(None, text)
        else:
            if isinstance(loaded, Mapping):
                safe = _sanitize_mapping(dict(loaded))
            elif isinstance(loaded, Sequence):
                safe = [_sanitize_sequence_item(None, item) for item in loaded]
            else:
                safe = _sanitize_value(None, loaded)
            return json.dumps(safe, ensure_ascii=False)

    # Fallback: transforma em string e aplica sanitização genérica
    return _sanitize_value(None, str(raw))
