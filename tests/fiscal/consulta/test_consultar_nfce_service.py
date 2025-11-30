import pytest

from fiscal.services.consultar_nfce_service import ConsultaNfceResultado, consultar_nfce_na_sefaz




class FakeSefazClientOK:
    def consultar_nfce(self, chave_acesso: str):
        assert chave_acesso == "CHAVE123"
        return {
            "autorizada": True,
            "protocolo": "PROTO123",
            "raw": {"cStat": "100", "xMotivo": "Autorizado o uso da NF-e"},
        }


class FakeSefazClientDictLike:
    def consultar_nfce(self, chave_acesso: str):
        # retorna um objeto com atributos
        class Resp:
            autorizada = True
            protocolo = "P-ATTR-999"
            raw = {"ok": True}

        return Resp()


@pytest.mark.django_db(transaction=True)
def test_consultar_nfce_na_sefaz_com_dict():
    client = FakeSefazClientOK()
    res = consultar_nfce_na_sefaz(
        chave_acesso="CHAVE123",
        sefaz_client=client,
        tenant_id="12345678000199",
    )

    assert isinstance(res, ConsultaNfceResultado)
    assert res.autorizada is True
    assert res.protocolo == "PROTO123"
    assert isinstance(res.raw, dict)
    assert res.raw["cStat"] == "100"


@pytest.mark.django_db(transaction=True)
def test_consultar_nfce_na_sefaz_com_objeto_attr():
    client = FakeSefazClientDictLike()
    res = consultar_nfce_na_sefaz(
        chave_acesso="CHAVE123",
        sefaz_client=client,
        tenant_id=None,
    )

    assert res.autorizada is True
    assert res.protocolo == "P-ATTR-999"
    assert res.raw == {"ok": True}
