from decimal import Decimal
from uuid import uuid4

from django.apps import apps
import pytest
from rest_framework.test import APIRequestFactory, force_authenticate
from django_tenants.utils import schema_context

from vendas.models.venda_models import VendaStatus
from vendas.services.vendas.cancelar_venda_service import CancelarVendaResult
from vendas.views.api.cancelar_venda_view import CancelarVendaView
from vendas.models.venda_pagamentos_models import StatusPagamento

def _get_models():
    """
    Helper centralizado para pegar as models envolvidas nos testes.
    """
    Filial = apps.get_model("filial", "Filial")
    Terminal = apps.get_model("terminal", "Terminal")
    User = apps.get_model("usuario", "User")
    Venda = apps.get_model("vendas", "Venda")
    VendaPagamento = apps.get_model("vendas", "VendaPagamento")

    # Enum de status gerado pelo Django a partir do campo status (choices)
   

    return Filial, Terminal, Venda, User, VendaPagamento, StatusPagamento


@pytest.mark.django_db(transaction=True)
def test_cancelar_venda_api_sucesso_tef_e_nfce_marca_cancelada(
    two_tenants_with_admins,
    admin_user,
    monkeypatch,
):
    """
    Cenário (API):
      - Venda FINALIZADA com NFCE.
      - (Opcionalmente pode haver pagamento TEF, mas não vamos depender de TEF real).
      - Service cancelar_venda_completo é simulado (monkeypatch) retornando sucesso.
      - Endpoint deve:
        * retornar 200 OK;
        * retornar payload coerente com CancelarVendaResult;
        * marcar venda como CANCELADA no banco.
    """
    schema1 = two_tenants_with_admins["schema1"]
    admin_username = two_tenants_with_admins["admin_username_1"]

    Filial, Terminal, Venda, _User, VendaPagamento, StatusPagamento = _get_models()

    factory = APIRequestFactory()

    with schema_context(schema1):
        operador = admin_user(admin_username)
        filial = Filial.objects.first()
        assert filial is not None

        terminal = Terminal.objects.create(
            filial=filial,
            identificador="PDV-CAN-API-OK",
        )

        venda = Venda.objects.create(
            filial=filial,
            terminal=terminal,
            operador=operador,
            total_bruto=Decimal("200.00"),
            total_liquido=Decimal("200.00"),
            status=VendaStatus.FINALIZADA,
            documento_fiscal_tipo="NFCE",
        )

        # Mantemos um pagamento TEF autorizado apenas por coerência de domínio,
        # mas o comportamento de TEF já está coberto nos testes de service.
        VendaPagamento.objects.create(
            venda=venda,
            valor_solicitado=Decimal("200.00"),
            valor_autorizado=Decimal("200.00"),
            utiliza_tef=True,
            status=StatusPagamento.AUTORIZADO,
        )

        # Resultado fake de sucesso do service
        fake_result = CancelarVendaResult(
            venda_id=venda.id,
            status_anterior="FINALIZADA",
            status_final="CANCELADA",
            tef_result={"ok": True, "tipo": "estorno_tef"},
            nfce_result={"ok": True, "tipo": "cancelamento_nfce"},
            erros=[],
        )

        def fake_cancelar_venda_completo(
            *,
            venda,
            operador,
            request_id,
            tef_client_factory=None,
            sefaz_client=None,
        ):
            # Simula o comportamento do service real: marcar a venda como CANCELADA
            venda.status = VendaStatus.CANCELADA
            venda.save(update_fields=["status"])
            return fake_result

        # Monkeypatch no service usado pela view
        monkeypatch.setattr(
            "vendas.views.api.cancelar_venda_view.cancelar_venda_completo",
            fake_cancelar_venda_completo,
        )

        request = factory.post(
            f"/api/v1/vendas/{venda.id}/cancelar/",
            {"motivo": "Cliente desistiu"},
            format="json",
        )
        force_authenticate(request, user=operador)

        response = CancelarVendaView.as_view()(request, venda_id=str(venda.id))

        assert response.status_code == 200

        data = response.data
        venda.refresh_from_db()

        # Verifica payload coerente com o CancelarVendaResult
        assert data["venda_id"] == str(venda.id)
        assert data["status_anterior"] == fake_result.status_anterior
        assert data["status_final"] == fake_result.status_final
        assert data["erros"] == fake_result.erros

        # Garante que a venda foi efetivamente marcada como CANCELADA no banco
        assert venda.status == VendaStatus.CANCELADA


@pytest.mark.django_db(transaction=True)
def test_cancelar_venda_api_status_invalido_retorna_400(
    two_tenants_with_admins,
    admin_user,
):
    """
    Cenário:
      - Venda em status NÃO elegível para cancelamento (ex.: ABERTA).
      - Service _validar_status_para_cancelamento deve disparar ValidationError.
      - Endpoint deve responder 400 com código VENDA_CANC_STATUS_INVALIDO.
    """
    schema1 = two_tenants_with_admins["schema1"]
    admin_username = two_tenants_with_admins["admin_username_1"]

    Filial, Terminal, Venda, _User, *_ = _get_models()

    factory = APIRequestFactory()

    with schema_context(schema1):
        operador = admin_user(admin_username)
        filial = Filial.objects.first()
        assert filial is not None

        terminal = Terminal.objects.create(
            filial=filial,
            identificador="PDV-CAN-API-STATUS-INVAL",
        )

        venda = Venda.objects.create(
            filial=filial,
            terminal=terminal,
            operador=operador,
            total_bruto=Decimal("150.00"),
            total_liquido=Decimal("150.00"),
            status=VendaStatus.ABERTA,  # <- status não elegível
            documento_fiscal_tipo="NFCE",
        )

        request = factory.post(
            f"/api/v1/vendas/{venda.id}/cancelar/",
            {"motivo": "Teste status inválido"},
            format="json",
        )
        force_authenticate(request, user=operador)

        response = CancelarVendaView.as_view()(request, venda_id=str(venda.id))

        assert response.status_code == 400
        data = response.data

        # Estrutura esperada do erro
        assert data["code"] == "VENDA_CANC_STATUS_INVALIDO"
        assert "status" in data["detail"] or "status_atual" in data["detail"]


@pytest.mark.django_db(transaction=True)
def test_cancelar_venda_api_quando_service_retorna_erros_responde_409(
    two_tenants_with_admins,
    admin_user,
    monkeypatch,
):
    """
    Cenário:
      - Venda FINALIZADA, elegível para cancelamento.
      - Service cancelar_venda_completo é chamado mas retorna `erros` não vazios.
      - Endpoint deve responder 409 CONFLICT, propagando os erros do service.
    """
    schema1 = two_tenants_with_admins["schema1"]
    admin_username = two_tenants_with_admins["admin_username_1"]

    Filial, Terminal, Venda, _User, *_ = _get_models()

    factory = APIRequestFactory()

    with schema_context(schema1):
        operador = admin_user(admin_username)
        filial = Filial.objects.first()
        assert filial is not None

        terminal = Terminal.objects.create(
            filial=filial,
            identificador="PDV-CAN-API-CONFLICT",
        )

        venda = Venda.objects.create(
            filial=filial,
            terminal=terminal,
            operador=operador,
            total_bruto=Decimal("250.00"),
            total_liquido=Decimal("250.00"),
            status=VendaStatus.FINALIZADA,
            documento_fiscal_tipo="NFCE",
        )

        # Monta um resultado fake com erro para simular falha em TEF ou Fiscal.
        fake_result = CancelarVendaResult(
            venda_id=venda.id,
            status_anterior="FINALIZADA",
            status_final="FINALIZADA",
            tef_result={"erro": "Falha no estorno TEF"},
            nfce_result={},
            erros=["Falha no estorno TEF"],
        )

        def fake_cancelar_venda_completo(
            *,
            venda,
            operador,
            request_id,
            tef_client_factory=None,
            sefaz_client=None,
        ):
            return fake_result

        # Monkeypatch no service usado pela view
        monkeypatch.setattr(
            "vendas.views.api.cancelar_venda_view.cancelar_venda_completo",
            fake_cancelar_venda_completo,
        )

        request = factory.post(
            f"/api/v1/vendas/{venda.id}/cancelar/",
            {"motivo": "Simular erro no service"},
            format="json",
        )
        force_authenticate(request, user=operador)

        response = CancelarVendaView.as_view()(request, venda_id=str(venda.id))

        assert response.status_code == 409
        data = response.data

        assert data["venda_id"] == str(venda.id)
        assert data["erros"] == fake_result.erros

        # Status no banco não deve ter ido para CANCELADA, pois houve erro no service
        venda.refresh_from_db()
        assert venda.status == VendaStatus.FINALIZADA
