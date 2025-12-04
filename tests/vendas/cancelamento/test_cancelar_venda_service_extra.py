# tests/vendas/cancelamento/test_cancelar_venda_service_extra.py

import uuid
from decimal import Decimal

import pytest
from django.core.exceptions import ValidationError
from django_tenants.utils import schema_context

from tests.impressao.test_cupom_service import _get_models
from vendas.models.venda_models import VendaStatus
from vendas.services.vendas.cancelar_venda_service import cancelar_venda_completo

@pytest.mark.django_db(transaction=True)
def test_cancelar_venda_status_invalido_nao_permite(
    two_tenants_with_admins,
    admin_user,
    monkeypatch,
):
    """
    Cenário:
      - Venda NÃO está FINALIZADA (ex.: PAGAMENTO_INICIADO).
      - Orquestrador NÃO deve:
        * chamar TEF
        * chamar Fiscal
        * alterar o status da venda
      - Deve levantar ValidationError.
    """
    schema1 = two_tenants_with_admins["schema1"]
    admin_username = two_tenants_with_admins["admin_username_1"]

    Filial, Terminal, Venda, _User, *_ = _get_models()

    with schema_context(schema1):
        operador = admin_user(admin_username)
        filial = Filial.objects.first()
        assert filial is not None

        terminal = Terminal.objects.create(
            filial=filial,
            identificador="PDV-CAN-STATUS-INV-01",
        )

        venda = Venda.objects.create(
            filial=filial,
            terminal=terminal,
            operador=operador,
            total_bruto=Decimal("150.00"),
            total_liquido=Decimal("150.00"),
            status=VendaStatus.ABERTA,  # use aqui um status não finalizável
            documento_fiscal_tipo="NFCE",
        )

        chamadas = {"tef": 0, "fiscal": 0}

        def fake_estornar_pagamentos_tef_da_venda(*, venda, operador, request_id, tef_client_factory):
            chamadas["tef"] += 1
            return {"ok": True}

        def fake_cancelar_nfce_da_venda(*, venda, operador, request_id, sefaz_client):
            chamadas["fiscal"] += 1
            return {"ok": True}

        monkeypatch.setattr(
            "vendas.services.vendas.cancelar_venda_service.estornar_pagamentos_tef_da_venda",
            fake_estornar_pagamentos_tef_da_venda,
        )
        monkeypatch.setattr(
            "vendas.services.vendas.cancelar_venda_service.cancelar_nfce_da_venda",
            fake_cancelar_nfce_da_venda,
        )

        def fake_tef_client_factory(terminal):
            return object()

        request_id = uuid.uuid4()

        with pytest.raises(ValidationError):
            cancelar_venda_completo(
                venda=venda,
                operador=operador,
                request_id=request_id,
                tef_client_factory=fake_tef_client_factory,
                sefaz_client=object(),
            )

        venda.refresh_from_db()

        # Não pode ter mudado o status
        assert venda.status == VendaStatus.ABERTA
        # Não chamou TEF / Fiscal
        assert chamadas["tef"] == 0
        assert chamadas["fiscal"] == 0

@pytest.mark.django_db(transaction=True)
def test_cancelar_venda_sem_tef_com_nfce_so_chama_fiscal(
    two_tenants_with_admins,
    admin_user,
    monkeypatch,
):
    """
    Cenário:
      - Venda FINALIZADA com NFCE.
      - Não há pagamentos TEF.
      - Esperado:
        * NÃO chamar estornar_pagamentos_tef_da_venda.
        * Chamar cancelar_nfce_da_venda exatamente 1 vez.
        * Venda marcada como CANCELADA.
    """
    schema1 = two_tenants_with_admins["schema1"]
    admin_username = two_tenants_with_admins["admin_username_1"]

    Filial, Terminal, Venda, _User, *_ = _get_models()

    with schema_context(schema1):
        operador = admin_user(admin_username)
        filial = Filial.objects.first()
        assert filial is not None

        terminal = Terminal.objects.create(
            filial=filial,
            identificador="PDV-CAN-NFCE-SEM-TEF",
        )

        venda = Venda.objects.create(
            filial=filial,
            terminal=terminal,
            operador=operador,
            total_bruto=Decimal("300.00"),
            total_liquido=Decimal("300.00"),
            status=VendaStatus.FINALIZADA,
            documento_fiscal_tipo="NFCE",
        )

        chamadas = {
            "tef": 0,
            "fiscal": 0,
        }

        def fake_estornar_pagamentos_tef_da_venda(*, venda, operador, request_id, tef_client_factory):
            chamadas["tef"] += 1
            return {"ok": True, "tipo": "estorno_tef"}

        def fake_cancelar_nfce_da_venda(*, venda, operador, request_id, sefaz_client):
            chamadas["fiscal"] += 1
            return {"ok": True, "tipo": "cancelamento_nfce"}

        monkeypatch.setattr(
            "vendas.services.vendas.cancelar_venda_service.estornar_pagamentos_tef_da_venda",
            fake_estornar_pagamentos_tef_da_venda,
        )
        monkeypatch.setattr(
            "vendas.services.vendas.cancelar_venda_service.cancelar_nfce_da_venda",
            fake_cancelar_nfce_da_venda,
        )

        def fake_tef_client_factory(terminal):
            return object()

        request_id = uuid.uuid4()

        result = cancelar_venda_completo(
            venda=venda,
            operador=operador,
            request_id=request_id,
            tef_client_factory=fake_tef_client_factory,
            sefaz_client=object(),
        )

        venda.refresh_from_db()

        # Não chamou TEF, só Fiscal
        assert chamadas["tef"] == 0
        assert chamadas["fiscal"] == 1

        assert result.erros == []
        assert result.status_anterior == VendaStatus.FINALIZADA
        assert result.status_final == VendaStatus.CANCELADA

@pytest.mark.django_db(transaction=True)
def test_cancelar_venda_sem_tef_com_nfce_so_chama_fiscal(
    two_tenants_with_admins,
    admin_user,
    monkeypatch,
):
    """
    Cenário:
      - Venda FINALIZADA com NFCE.
      - Não há pagamentos TEF.
      - Esperado:
        * NÃO chamar estornar_pagamentos_tef_da_venda.
        * Chamar cancelar_nfce_da_venda exatamente 1 vez.
        * Venda marcada como CANCELADA.
    """
    schema1 = two_tenants_with_admins["schema1"]
    admin_username = two_tenants_with_admins["admin_username_1"]

    Filial, Terminal, Venda, _User, *_ = _get_models()

    with schema_context(schema1):
        operador = admin_user(admin_username)
        filial = Filial.objects.first()
        assert filial is not None

        terminal = Terminal.objects.create(
            filial=filial,
            identificador="PDV-CAN-NFCE-SEM-TEF",
        )

        venda = Venda.objects.create(
            filial=filial,
            terminal=terminal,
            operador=operador,
            total_bruto=Decimal("300.00"),
            total_liquido=Decimal("300.00"),
            status=VendaStatus.FINALIZADA,
            documento_fiscal_tipo="NFCE",
        )

        chamadas = {
            "tef": 0,
            "fiscal": 0,
        }

        def fake_estornar_pagamentos_tef_da_venda(*, venda, operador, request_id, tef_client_factory):
            chamadas["tef"] += 1
            return {"ok": True, "tipo": "estorno_tef"}

        def fake_cancelar_nfce_da_venda(*, venda, operador, request_id, sefaz_client):
            chamadas["fiscal"] += 1
            return {"ok": True, "tipo": "cancelamento_nfce"}

        monkeypatch.setattr(
            "vendas.services.vendas.cancelar_venda_service.estornar_pagamentos_tef_da_venda",
            fake_estornar_pagamentos_tef_da_venda,
        )
        monkeypatch.setattr(
            "vendas.services.vendas.cancelar_venda_service.cancelar_nfce_da_venda",
            fake_cancelar_nfce_da_venda,
        )

        def fake_tef_client_factory(terminal):
            return object()

        request_id = uuid.uuid4()

        result = cancelar_venda_completo(
            venda=venda,
            operador=operador,
            request_id=request_id,
            tef_client_factory=fake_tef_client_factory,
            sefaz_client=object(),
        )

        venda.refresh_from_db()

        # Não chamou TEF, só Fiscal
        assert chamadas["tef"] == 0
        assert chamadas["fiscal"] == 1

        assert result.erros == []
        assert result.status_anterior == VendaStatus.FINALIZADA
        assert result.status_final == VendaStatus.CANCELADA
