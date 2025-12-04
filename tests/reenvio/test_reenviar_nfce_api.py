from decimal import Decimal
from uuid import uuid4
import uuid

import pytest
from django.apps import apps
from django.core.exceptions import ValidationError
from django_tenants.utils import schema_context
from rest_framework.test import APIRequestFactory, force_authenticate
from django.utils import timezone
from fiscal.views.reenviar_nfce_view import ReenviarNfceView
from vendas.models.venda_models import VendaStatus
from fiscal.services.reenviar_nfce_service import ReenvioNfceResult



def _get_models():
    Filial = apps.get_model("filial", "Filial")
    Terminal = apps.get_model("terminal", "Terminal")
    User = apps.get_model("usuario", "User")
    Venda = apps.get_model("vendas", "Venda")
    NfceDocumento = apps.get_model("fiscal", "NfceDocumento")
    return Filial, Terminal, User, Venda, NfceDocumento


@pytest.mark.django_db(transaction=True)
def test_reenviar_nfce_api_sucesso_retorna_200(
    two_tenants_with_admins,
    admin_user,
    monkeypatch,
):
    """
    Cenário (API):
      - Venda FINALIZADA com documento_fiscal_tipo = 'NFCE'.
      - Service reenviar_nfce retorna ReenvioNfceResult sem erros.
      - Endpoint deve:
        * retornar 200 OK;
        * retornar payload coerente com o ReenvioNfceResult.
    """
    schema1 = two_tenants_with_admins["schema1"]
    admin_username = two_tenants_with_admins["admin_username_1"]

    Filial, Terminal, _User, Venda, NfceDocumento = _get_models()  # Note que NfceDocumento agora é importado
    factory = APIRequestFactory()

    with schema_context(schema1):
        operador = admin_user(admin_username)
        filial = Filial.objects.first()
        assert filial is not None

        terminal = Terminal.objects.create(
            filial=filial,
            identificador="PDV-REENVIO-API-OK",
        )

        venda = Venda.objects.create(
            filial=filial,
            terminal=terminal,
            operador=operador,
            total_bruto=Decimal("100.00"),
            total_liquido=Decimal("100.00"),
            status=VendaStatus.FINALIZADA,
            documento_fiscal_tipo="NFCE",
        )

        # Criação de uma NFC-e associada à venda
        nfce = NfceDocumento.objects.create(
            filial=filial,
            terminal=terminal,
            numero=1,
            serie=1,
            chave_acesso="1" * 44,
            protocolo="PROTOCOLO-123",
            status="AUTORIZADA",
            request_id=uuid.uuid4(),
        )
       
        fake_nfce_id = uuid4()

        fake_result = ReenvioNfceResult(
            venda_id=venda.id,
            nfce_id=fake_nfce_id,
            destinatario_email="cliente@example.com",
            destinatario_whatsapp=None,
            danfe_url="https://exemplo.test/danfe/123",
            erros=[],
        )

        def fake_reenviar_nfce(
            *, venda, operador, destinatario_email=None,
            destinatario_whatsapp=None, request_id=None,
            sefaz_client=None, whatsapp_client=None
        ):
            # Valida parâmetros mínimos
            assert venda.id == venda.id
            assert operador.id == operador.id
            assert destinatario_email == "cliente@example.com"
            return fake_result

        # Monkeypatch no service usado pela view
        monkeypatch.setattr(
            "fiscal.services.reenviar_nfce_service.reenviar_nfce",
            fake_reenviar_nfce,
        )

        request = factory.post(
            f"/api/v1/vendas/{venda.id}/reenviar-nfce/",
            {"email": "cliente@example.com"},
            format="json",
        )
        force_authenticate(request, user=operador)

        response = ReenviarNfceView.as_view()(request, venda_id=str(venda.id))

        # Verifica se o status code retornado é 200 (OK)
        assert response.status_code == 200
        data = response.data

        # Verifica se os dados retornados são coerentes com o esperado
        assert data["venda_id"] == str(venda.id)
        assert data["nfce_id"] == str(fake_nfce_id)
        assert data["destinatario_email"] == "cliente@example.com"
        assert data["destinatario_whatsapp"] is None
        assert data["danfe_url"] == "https://exemplo.test/danfe/123"
        assert data["erros"] == []



@pytest.mark.django_db(transaction=True)
def test_reenviar_nfce_api_quando_service_levanta_validation_error_retorna_400(
    two_tenants_with_admins,
    admin_user,
    monkeypatch,
):
    """
    Cenário:
      - Venda FINALIZADA com NFCE.
      - Service reenviar_nfce levanta ValidationError
        (ex.: nenhum canal informado, venda sem NFCE, etc.).
      - Endpoint deve responder 400 com code 'REENVIO_NFCE_INVALIDO'.
    """
    schema1 = two_tenants_with_admins["schema1"]
    admin_username = two_tenants_with_admins["admin_username_1"]

    Filial, Terminal, _User, Venda, _NfceDocumento = _get_models()
    factory = APIRequestFactory()

    with schema_context(schema1):
        operador = admin_user(admin_username)
        filial = Filial.objects.first()
        assert filial is not None

        terminal = Terminal.objects.create(
            filial=filial,
            identificador="PDV-REENVIO-API-VAL-ERR",
        )

        venda = Venda.objects.create(
            filial=filial,
            terminal=terminal,
            operador=operador,
            total_bruto=Decimal("80.00"),
            total_liquido=Decimal("80.00"),
            status=VendaStatus.FINALIZADA,
            documento_fiscal_tipo="NFCE",
        )

        def fake_reenviar_nfce(*args, **kwargs):
            raise ValidationError("Nenhum canal informado para reenvio.")

        monkeypatch.setattr(
            "fiscal.services.reenviar_nfce_service.reenviar_nfce",
            fake_reenviar_nfce,
        )

        request = factory.post(
            f"/api/v1/vendas/{venda.id}/reenviar-nfce/",
            {},  # sem e-mail / whatsapp
            format="json",
        )
        force_authenticate(request, user=operador)

        response = ReenviarNfceView.as_view()(request, venda_id=str(venda.id))

        assert response.status_code == 400
        data = response.data

        # Mantemos o mesmo padrão conceitual de erro de negócio da CancelarVendaView
        assert data.get("code") == "REENVIO_NFCE_INVALIDO"
        assert "Nenhum canal" in data.get("detail", "") or "canal" in data.get(
            "detail", ""
        )


@pytest.mark.django_db(transaction=True)
def test_reenviar_nfce_api_quando_service_retorna_erros_responde_409(
    two_tenants_with_admins,
    admin_user,
    monkeypatch,
):
    """
    Cenário:
      - Service reenviar_nfce executa, mas retorna `erros` não vazios
        (por exemplo, falha no envio de e-mail).
      - Endpoint deve responder 409 CONFLICT, propagando os erros do result.
    """
    schema1 = two_tenants_with_admins["schema1"]
    admin_username = two_tenants_with_admins["admin_username_1"]

    Filial, Terminal, _User, Venda, _NfceDocumento = _get_models()
    factory = APIRequestFactory()

    with schema_context(schema1):
        operador = admin_user(admin_username)
        filial = Filial.objects.first()
        assert filial is not None

        terminal = Terminal.objects.create(
            filial=filial,
            identificador="PDV-REENVIO-API-CONFLICT",
        )

        venda = Venda.objects.create(
            filial=filial,
            terminal=terminal,
            operador=operador,
            total_bruto=Decimal("120.00"),
            total_liquido=Decimal("120.00"),
            status=VendaStatus.FINALIZADA,
            documento_fiscal_tipo="NFCE",
        )

        fake_nfce_id = uuid4()
        fake_result = ReenvioNfceResult(
            venda_id=venda.id,
            nfce_id=fake_nfce_id,
            destinatario_email="cliente@example.com",
            destinatario_whatsapp=None,
            danfe_url="https://exemplo.test/danfe/erro-email",
            erros=["Erro no envio por e-mail"],
        )

        def fake_reenviar_nfce(
            *, venda, operador, destinatario_email=None,
            destinatario_whatsapp=None, request_id=None,
            sefaz_client=None, whatsapp_client=None
        ):
            return fake_result

        monkeypatch.setattr(
            "fiscal.services.reenviar_nfce_service.reenviar_nfce",
            fake_reenviar_nfce,
        )

        request = factory.post(
            f"/api/v1/vendas/{venda.id}/reenviar-nfce/",
            {"email": "cliente@example.com"},
            format="json",
        )
        force_authenticate(request, user=operador)

        response = ReenviarNfceView.as_view()(request, venda_id=str(venda.id))

        assert response.status_code == 409
        data = response.data

        assert data["venda_id"] == str(venda.id)
        assert data["nfce_id"] == str(fake_nfce_id)
        assert data["danfe_url"] == "https://exemplo.test/danfe/erro-email"
        assert data["erros"] == fake_result.erros
