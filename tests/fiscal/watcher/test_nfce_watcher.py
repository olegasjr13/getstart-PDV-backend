# tests/fiscal/watcher/test_nfce_watcher.py

import pytest
from decimal import Decimal
from django.apps import apps
from django_tenants.utils import schema_context
from fiscal.services.watcher_nfce_pendentes_service import reconciliar_notas_pendentes
from tests.fiscal.emissao.test_nfce_emissao_view import FakeSefazClient



@pytest.mark.django_db(transaction=True)
def test_watcher_reemite_venda_sem_documento(two_tenants_with_admins):
    schema1 = two_tenants_with_admins["schema1"]

    Filial = apps.get_model("filial", "Filial")
    Terminal = apps.get_model("terminal", "Terminal")
    User = apps.get_model("usuario", "User")
    Venda = apps.get_model("vendas", "Venda")

    with schema_context(schema1):
        filial = Filial.objects.first()
        operador = User.objects.first()
        terminal = Terminal.objects.create(filial=filial, identificador="PDV1")

        # VENDA PAGA MAS SEM DOCUMENTO
        venda = Venda.objects.create(
            filial=filial,
            operador=operador,
            terminal=terminal,
            status="PAGAMENTO_CONFIRMADO",
            total_bruto=Decimal("100.00"),
            total_liquido=Decimal("100.00"),
            total_pago=Decimal("100.00"),
        )

        sefaz = FakeSefazClient(autorizada=True)

        resultado = reconciliar_notas_pendentes(sefaz_client=sefaz)

        assert len(resultado) == 1
        assert resultado[0]["status"] == "reenviada"

        venda.refresh_from_db()
        assert venda.nfce_documento is not None
        assert venda.nfce_documento.status == "autorizada"


@pytest.mark.django_db(transaction=True)
def test_watcher_recupera_documento_autorizado_na_sefaz(two_tenants_with_admins):
    schema1 = two_tenants_with_admins["schema1"]

    Filial = apps.get_model("filial", "Filial")
    Terminal = apps.get_model("terminal", "Terminal")
    User = apps.get_model("usuario", "User")
    Venda = apps.get_model("vendas", "Venda")
    NfceDocumento = apps.get_model("fiscal", "NfceDocumento")

    with schema_context(schema1):
        filial = Filial.objects.first()
        operador = User.objects.first()
        terminal = Terminal.objects.create(filial=filial, identificador="PDV2")

        doc = NfceDocumento.objects.create(
            status="erro_tecnico",
            chave_acesso="12345ABC",
        )

        venda = Venda.objects.create(
            filial=filial,
            operador=operador,
            terminal=terminal,
            total_pago=Decimal("50.00"),
            total_liquido=Decimal("50.00"),
            status="PAGAMENTO_CONFIRMADO",
            nfce_documento=doc,
        )

        sefaz = FakeSefazClient(
            autorizada=True,
            protocolo="XYZ123",
            chave="12345ABC",
        )

        resultado = reconciliar_notas_pendentes(sefaz_client=sefaz)

        assert resultado[0]["status"] == "recuperada"

        doc.refresh_from_db()
        assert doc.status == "autorizada"
        assert doc.protocolo == "XYZ123"


@pytest.mark.django_db(transaction=True)
def test_watcher_nao_cria_duplicidade(two_tenants_with_admins):
    """
    Se o watcher rodar duas vezes seguidas, não pode gerar duas notas diferentes.
    Idempotência forte.
    """
    schema1 = two_tenants_with_admins["schema1"]

    Filial = apps.get_model("filial", "Filial")
    Terminal = apps.get_model("terminal", "Terminal")
    User = apps.get_model("usuario", "User")
    Venda = apps.get_model("vendas", "Venda")

    with schema_context(schema1):
        filial = Filial.objects.first()
        operador = User.objects.first()
        terminal = Terminal.objects.create(filial=filial, identificador="PDV3")

        venda = Venda.objects.create(
            filial=filial,
            operador=operador,
            terminal=terminal,
            total_pago=Decimal("80.00"),
            total_liquido=Decimal("80.00"),
            status="PAGAMENTO_CONFIRMADO",
        )

        sefaz = FakeSefazClient(autorizada=True)

        # Primeira execução
        resultado1 = reconciliar_notas_pendentes(sefaz_client=sefaz)

        doc1 = Venda.objects.get(pk=venda.pk).nfce_documento
        chave1 = doc1.chave_acesso

        # Segunda execução (idempotência)
        resultado2 = reconciliar_notas_pendentes(sefaz_client=sefaz)
        doc2 = Venda.objects.get(pk=venda.pk).nfce_documento
        chave2 = doc2.chave_acesso

        assert chave1 == chave2  # mesma chave ⇒ idempotente
