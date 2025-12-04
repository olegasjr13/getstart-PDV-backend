# tests/impressao/test_cupom_service.py
from decimal import Decimal
import uuid

import pytest
from django.apps import apps
from django_tenants.utils import schema_context

from vendas.models.venda_models import VendaStatus
from impressao.models.impressao_models import (
    ImpressaoRegistro,
    TipoDocumentoImpressao,
    StatusImpressao,
)
from impressao.services.cupom_service import solicitar_impressao_cupom_venda


def _get_models():
    Filial = apps.get_model("filial", "Filial")
    Terminal = apps.get_model("terminal", "Terminal")
    Venda = apps.get_model("vendas", "Venda")
    NfceDocumento = apps.get_model("fiscal", "NfceDocumento")
    User = apps.get_model("usuario", "User")
    return Filial, Terminal, Venda, NfceDocumento, User


@pytest.mark.django_db(transaction=True)
def test_solicitar_impressao_cupom_venda_cria_registro_pendente(
    two_tenants_with_admins,
    admin_user,
):
    """
    Cenário:
    - Venda FINALIZADA com NFC-e.
    - Chama solicitar_impressao_cupom_venda pela primeira vez.
    - Espera: ImpressaoRegistro criado com status PENDENTE.
    """
    schema1 = two_tenants_with_admins["schema1"]
    admin_username = two_tenants_with_admins["admin_username_1"]

    Filial, Terminal, Venda, NfceDocumento, User = _get_models()

    with schema_context(schema1):
        operador = admin_user(admin_username)
        filial = Filial.objects.first()
        assert filial is not None

        terminal = Terminal.objects.create(
            filial=filial,
            identificador="PDV-IMP-01",
        )

        venda = Venda.objects.create(
            filial=filial,
            terminal=terminal,
            operador=operador,
            total_bruto=Decimal("100.00"),
            total_desconto=Decimal("0.00"),
            total_liquido=Decimal("100.00"),
            total_pago=Decimal("100.00"),
            status=VendaStatus.FINALIZADA,
            tipo_venda="VENDA",
            documento_fiscal_tipo="NFCE",
        )

        nfce_doc = NfceDocumento.objects.create(
            filial=filial,
            terminal=terminal,
            serie=1,
            numero=1,
            chave_acesso="12345678901234567890123456789012345678901234",
            #url_qrcode="https://sefaz.exemplo/qrcode",
            status="AUTORIZADA",
            request_id=uuid.uuid4(),
        )

        registro = solicitar_impressao_cupom_venda(
            venda=venda,
            nfce=nfce_doc,
            tipo_documento=TipoDocumentoImpressao.CUPOM_FISCAL,
            via=1,
            reimpressao=False,
            request_id=None,
        )

        assert registro.status == StatusImpressao.PENDENTE
        assert registro.venda_id == venda.id
        assert registro.nfce_documento_id == nfce_doc.id
        assert registro.tipo_documento == TipoDocumentoImpressao.CUPOM_FISCAL
        assert registro.via == 1
        assert registro.reimpressao is False
        assert isinstance(registro.payload, dict)
        assert ImpressaoRegistro.objects.count() == 1


@pytest.mark.django_db(transaction=True)
def test_solicitar_impressao_cupom_venda_idempotente(
    two_tenants_with_admins,
    admin_user,
):
    """
    Cenário:
    - Chama o serviço duas vezes para a mesma venda/NFC-e/via.
    - Espera: mesmo ImpressaoRegistro (idempotência), sem duplicar linhas.
    """
    schema1 = two_tenants_with_admins["schema1"]
    admin_username = two_tenants_with_admins["admin_username_1"]

    Filial, Terminal, Venda, NfceDocumento, User = _get_models()

    with schema_context(schema1):
        operador = admin_user(admin_username)
        filial = Filial.objects.first()
        assert filial is not None

        terminal = Terminal.objects.create(
            filial=filial,
            identificador="PDV-IMP-02",
        )

        venda = Venda.objects.create(
            filial=filial,
            terminal=terminal,
            operador=operador,
            total_bruto=Decimal("50.00"),
            total_desconto=Decimal("0.00"),
            total_liquido=Decimal("50.00"),
            total_pago=Decimal("50.00"),
            status=VendaStatus.FINALIZADA,
            tipo_venda="VENDA",
            documento_fiscal_tipo="NFCE",
        )

        nfce_doc = NfceDocumento.objects.create(
            filial=filial,
            terminal=terminal,
            serie=1,
            numero=99,
            chave_acesso="99999999999999999999999999999999999999999999",
            #url_qrcode="https://sefaz.exemplo/qrcode2",
            status="AUTORIZADA",
            request_id=uuid.uuid4(),
        )

        registro1 = solicitar_impressao_cupom_venda(
            venda=venda,
            nfce=nfce_doc,
            tipo_documento=TipoDocumentoImpressao.CUPOM_FISCAL,
            via=1,
            reimpressao=False,
            request_id=None,
        )

        registro2 = solicitar_impressao_cupom_venda(
            venda=venda,
            nfce=nfce_doc,
            tipo_documento=TipoDocumentoImpressao.CUPOM_FISCAL,
            via=1,
            reimpressao=False,
            request_id=None,
        )

        assert registro1.id == registro2.id
        assert ImpressaoRegistro.objects.count() == 1
