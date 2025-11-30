import json

from tef.sanitizer import sanitize_tef_payload


def test_sanitize_tef_payload_remove_cvv_e_pan_completo():
    raw = {
        "card_number": "4111111111111111",
        "cvv": "123",
        "track2": ";4111111111111111=2501123?",
        "outro_campo": "OK",
    }

    safe_str = sanitize_tef_payload(raw)
    assert safe_str is not None

    data = json.loads(safe_str)

    # CVV nunca deve ser persistido
    assert "cvv" in data
    assert data["cvv"] is None

    # Track removida
    assert "track2" in data
    assert data["track2"] is None

    # PAN mascarado
    assert "card_number" in data
    masked = data["card_number"]
    assert masked.endswith("1111")
    assert "4111111111111111" not in masked

    # Garantir que nenhum PAN completo escapou na string
    assert "4111111111111111" not in safe_str


def test_sanitize_tef_payload_string_crua():
    raw = "PAN=4111111111111111; CVV=123; OUTRO=OK"
    safe = sanitize_tef_payload(raw)

    assert "4111111111111111" not in safe
    assert "CVV=123" not in safe
    # Mantém informações não sensíveis
    assert "OUTRO=OK" in safe
