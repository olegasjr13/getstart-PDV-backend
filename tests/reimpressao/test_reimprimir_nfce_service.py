from decimal import Decimal
from uuid import uuid4

import pytest
from django.apps import apps
from django.core.exceptions import ValidationError
from django_tenants.utils import schema_context

from fiscal.services.nfce_reimpressao_service import reimprimir_nfce


def _get_models():
    Filial = apps.get_model("filial", "Filial")
    Terminal = apps.get_model("terminal", "Terminal")
    Venda = apps.get_model("vendas", "Venda")
    User = apps.get_model("usuario", "User")
    NfceDocumento = apps.get_model("fiscal", "NfceDocumento")
    return Filial, Terminal, Venda, User, NfceDocumento


@pytest.mark.django_db(transaction=True)
def test_reimprimir_nfce_com_url_cache(two_tenants_with_admins, admin_user):
    """
    Cenário:
      - Venda FINALIZADA com documento_fiscal_tipo = NFCE.
      - Existe NfceDocumento associado à mesma filial/terminal com url_danfe preenchida.
      - Service deve retornar a mesma url_danfe e não gerar erros.
    """
    schema1 = two_tenants_with_admins["schema1"]
    admin_username = two_tenants_with_admins["admin_username_1"]

    Filial, Terminal, Venda, _User, NfceDocumento = _get_models()

    with schema_context(schema1):
        operador = admin_user(admin_username)
        filial = Filial.objects.first()
        assert filial is not None

        terminal = Terminal.objects.create(
            filial=filial,
            identificador="PDV-REIMP-01",
        )

        venda = Venda.objects.create(
            filial=filial,
            terminal=terminal,
            operador=operador,
            total_bruto=Decimal("100.00"),
            total_liquido=Decimal("100.00"),
            status="FINALIZADA",
            documento_fiscal_tipo="NFCE",
        )

        nfce = NfceDocumento.objects.create(
            filial=filial,
            terminal=terminal,
            numero=1,
            serie=1,
            chave_acesso="NFE12345678901234567890123456789012345678901234",
            protocolo="1234567890",
            status="AUTORIZADA",
            request_id=uuid4(),
            url_danfe="https://exemplo.com/danfe/1",
        )

        result = reimprimir_nfce(
            venda=venda,
            operador=operador,
            request_id=uuid4(),
            sefaz_client=None,  # como temos url_danfe em cache, não precisamos de sefaz_client
        )

        assert result.erros == []
        assert result.venda_id == str(venda.id)
        assert result.nfce_id == str(nfce.id)
        assert result.numero == nfce.numero
        assert result.serie == nfce.serie
        assert result.chave_acesso == nfce.chave_acesso
        assert result.danfe_url == nfce.url_danfe
        assert result.danfe_pdf_base64 is None


@pytest.mark.django_db(transaction=True)
def test_reimprimir_nfce_sem_nfc_e_lanca_erro(two_tenants_with_admins, admin_user):
    """
    Cenário:
      - Venda FINALIZADA com documento_fiscal_tipo = NFCE.
      - NÃO existe NfceDocumento para a venda.
      - Esperado: ValidationError.
    """
    schema1 = two_tenants_with_admins["schema1"]
    admin_username = two_tenants_with_admins["admin_username_1"]

    Filial, Terminal, Venda, _User, _NfceDocumento = _get_models()

    with schema_context(schema1):
        operador = admin_user(admin_username)
        filial = Filial.objects.first()
        assert filial is not None

        terminal = Terminal.objects.create(
            filial=filial,
            identificador="PDV-REIMP-SEM-NFCE",
        )

        venda = Venda.objects.create(
            filial=filial,
            terminal=terminal,
            operador=operador,
            total_bruto=Decimal("100.00"),
            total_liquido=Decimal("100.00"),
            status="FINALIZADA",
            documento_fiscal_tipo="NFCE",
        )

        with pytest.raises(ValidationError):
            reimprimir_nfce(
                venda=venda,
                operador=operador,
                request_id=uuid4(),
            )
