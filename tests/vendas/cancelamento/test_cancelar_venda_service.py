import uuid
from decimal import Decimal

import pytest
from django_tenants.utils import schema_context

from vendas.models.venda_models import VendaStatus

from tests.vendas.test_finalizar_venda_nfce_service import _get_models
from vendas.models.venda_pagamentos_models import (
    StatusPagamento,
    VendaPagamento,
    MetodoPagamento,
)
from vendas.services.vendas.cancelar_venda_service import cancelar_venda_completo


@pytest.mark.django_db(transaction=True)
def test_cancelar_venda_idempotente_quando_ja_cancelada(
    two_tenants_with_admins,
    admin_user,
    monkeypatch,
):
    """
    Cenário (isolado + real DB):
      - Venda já está CANCELADA.
      - Orquestrador deve ser idempotente:
        * NÃO deve chamar TEF nem Fiscal.
        * Deve retornar status_final=CANCELADA, sem erros.
    """
    schema1 = two_tenants_with_admins["schema1"]
    admin_username = two_tenants_with_admins["admin_username_1"]

    Filial, Terminal, Venda, _User = _get_models()

    with schema_context(schema1):
        operador = admin_user(admin_username)
        filial = Filial.objects.first()
        assert filial is not None

        terminal = Terminal.objects.create(
            filial=filial,
            identificador="PDV-CAN-01",
        )

        venda = Venda.objects.create(
            filial=filial,
            terminal=terminal,
            operador=operador,
            total_bruto=Decimal("100.00"),
            total_liquido=Decimal("100.00"),
            status=VendaStatus.CANCELADA,
            documento_fiscal_tipo="NFCE",
        )

        chamadas_tef = {"count": 0}
        chamadas_fiscal = {"count": 0}

        def fake_estornar_pagamentos_tef_da_venda(
            *, venda, operador, request_id, tef_client_factory
        ):
            chamadas_tef["count"] += 1
            return {"ok": True}

        def fake_cancelar_nfce_da_venda(
            *, venda, operador, request_id, sefaz_client
        ):
            chamadas_fiscal["count"] += 1
            return {"ok": True}

        monkeypatch.setattr(
            "vendas.services.vendas.cancelar_venda_service.estornar_pagamentos_tef_da_venda",
            fake_estornar_pagamentos_tef_da_venda,
        )
        monkeypatch.setattr(
            "vendas.services.vendas.cancelar_venda_service.cancelar_nfce_da_venda",
            fake_cancelar_nfce_da_venda,
        )

        result = cancelar_venda_completo(
            venda=venda,
            operador=operador,
            request_id=str(uuid.uuid4()),
            tef_client_factory=lambda term: object(),
            sefaz_client=object(),
        )

        venda.refresh_from_db()

        assert chamadas_tef["count"] == 0
        assert chamadas_fiscal["count"] == 0
        assert result.status_anterior == VendaStatus.CANCELADA
        assert result.status_final == VendaStatus.CANCELADA
        assert result.erros == []


@pytest.mark.django_db(transaction=True)
def test_cancelar_venda_sucesso_tef_e_nfce_marca_cancelada(
    two_tenants_with_admins,
    admin_user,
    monkeypatch,
):
    """
    Cenário (integração leve):
      - Venda FINALIZADA com NFCE.
      - Existe pagamento TEF autorizado.
      - TEF e NFC-e são "cancelados" com sucesso (mocks).
      - Venda deve ser marcada como CANCELADA.
      - Não deve haver erros no resultado.
    """
    schema1 = two_tenants_with_admins["schema1"]
    admin_username = two_tenants_with_admins["admin_username_1"]

    Filial, Terminal, Venda, _User = _get_models()

    with schema_context(schema1):
        operador = admin_user(admin_username)
        filial = Filial.objects.first()
        assert filial is not None

        terminal = Terminal.objects.create(
            filial=filial,
            identificador="PDV-CAN-02",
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

        # 🔹 Método TEF e pagamento TEF autorizado
        metodo_tef = MetodoPagamento.objects.create(
            descricao="Crédito TEF",
            ativo=True,
            permite_troco=False,
            utiliza_tef=True,
        )

        VendaPagamento.objects.create(
            venda=venda,
            metodo_pagamento=metodo_tef,
            valor_solicitado=Decimal("200.00"),
            valor_autorizado=Decimal("200.00"),
            valor_troco=Decimal("0.00"),
            status=StatusPagamento.AUTORIZADO,
            utiliza_tef=True,
        )

        chamadas = {
            "tef": 0,
            "fiscal": 0,
        }

        def fake_estornar_pagamentos_tef_da_venda(
            *, venda, operador, request_id, tef_client_factory
        ):
            chamadas["tef"] += 1
            assert venda.id is not None
            return {"ok": True, "tipo": "estorno_tef"}

        def fake_cancelar_nfce_da_venda(
            *, venda, operador, request_id, sefaz_client
        ):
            chamadas["fiscal"] += 1
            assert venda.id is not None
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
            # Cliente TEF fake; não será usado diretamente aqui,
            # mas o service de estorno recebe a factory.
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

        assert chamadas["tef"] == 1
        assert chamadas["fiscal"] == 1
        assert result.erros == []
        assert result.status_anterior == VendaStatus.FINALIZADA
        assert result.status_final == VendaStatus.CANCELADA


@pytest.mark.django_db(transaction=True)
def test_cancelar_venda_erro_tef_nao_marca_cancelada(
    two_tenants_with_admins,
    admin_user,
    monkeypatch,
):
    """
    Cenário:
      - Venda FINALIZADA.
      - Estorno TEF lança exceção.
      - Cancelamento NFC-e é chamado normalmente.
      - Venda NÃO deve ser marcada como CANCELADA (mantém status original).
      - Result.erros deve conter o erro de TEF.
    """
    schema1 = two_tenants_with_admins["schema1"]
    admin_username = two_tenants_with_admins["admin_username_1"]

    Filial, Terminal, Venda, _User = _get_models()

    with schema_context(schema1):
        operador = admin_user(admin_username)
        filial = Filial.objects.first()
        assert filial is not None

        terminal = Terminal.objects.create(
            filial=filial,
            identificador="PDV-CAN-03",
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

        # 🔹 Criar um método de pagamento TEF e pagamento AUTORIZADO
        metodo_tef = MetodoPagamento.objects.create(
            descricao="Crédito TEF",
            ativo=True,
            permite_troco=False,
            utiliza_tef=True,
        )

        VendaPagamento.objects.create(
            venda=venda,
            metodo_pagamento=metodo_tef,
            valor_solicitado=Decimal("200.00"),
            valor_autorizado=Decimal("200.00"),
            valor_troco=Decimal("0.00"),
            status=StatusPagamento.AUTORIZADO,
            utiliza_tef=True,
        )

        chamadas = {
            "tef": 0,
            "fiscal": 0,
        }

        def fake_estornar_pagamentos_tef_da_venda(
            *, venda, operador, request_id, tef_client_factory
        ):
            chamadas["tef"] += 1
            assert venda.id is not None
            # 🔹 Aqui simulamos um erro de TEF
            raise RuntimeError("Erro simulado no estorno TEF")

        def fake_cancelar_nfce_da_venda(
            *, venda, operador, request_id, sefaz_client
        ):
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

        result = cancelar_venda_completo(
            venda=venda,
            operador=operador,
            request_id=str(uuid.uuid4()),
            tef_client_factory=fake_tef_client_factory,
            sefaz_client=object(),
        )

        venda.refresh_from_db()

        assert chamadas["tef"] == 1
        assert chamadas["fiscal"] == 1
        # Não deve ter ido para CANCELADA devido ao erro de TEF
        assert venda.status == VendaStatus.FINALIZADA
        assert result.status_final == VendaStatus.FINALIZADA
        assert any("Falha ao estornar pagamentos TEF" in msg for msg in result.erros)


@pytest.mark.django_db(transaction=True)
def test_cancelar_venda_erro_fiscal_nao_marca_cancelada(
    two_tenants_with_admins,
    admin_user,
    monkeypatch,
):
    """
    Cenário:
      - Venda FINALIZADA.
      - Estorno TEF ok.
      - Cancelamento NFC-e lança exceção.
      - Venda NÃO deve ser marcada como CANCELADA.
      - Result.erros deve conter o erro fiscal.
    """
    schema1 = two_tenants_with_admins["schema1"]
    admin_username = two_tenants_with_admins["admin_username_1"]

    Filial, Terminal, Venda, _User = _get_models()

    with schema_context(schema1):
        operador = admin_user(admin_username)
        filial = Filial.objects.first()
        assert filial is not None

        terminal = Terminal.objects.create(
            filial=filial,
            identificador="PDV-CAN-04",
        )

        venda = Venda.objects.create(
            filial=filial,
            terminal=terminal,
            operador=operador,
            total_bruto=Decimal("180.00"),
            total_liquido=Decimal("180.00"),
            status=VendaStatus.FINALIZADA,
            documento_fiscal_tipo="NFCE",
        )

        # 🔹 Criar um método de pagamento TEF e pagamento AUTORIZADO
        metodo_tef = MetodoPagamento.objects.create(
            descricao="Crédito TEF",
            ativo=True,
            permite_troco=False,
            utiliza_tef=True,
        )

        VendaPagamento.objects.create(
            venda=venda,
            metodo_pagamento=metodo_tef,
            valor_solicitado=Decimal("180.00"),
            valor_autorizado=Decimal("180.00"),
            valor_troco=Decimal("0.00"),
            status=StatusPagamento.AUTORIZADO,
            utiliza_tef=True,
        )

        chamadas = {"tef": 0, "fiscal": 0}

        def fake_estornar_pagamentos_tef_da_venda(
            *, venda, operador, request_id, tef_client_factory
        ):
            chamadas["tef"] += 1
            return {"ok": True}

        def fake_cancelar_nfce_da_venda(
            *, venda, operador, request_id, sefaz_client
        ):
            chamadas["fiscal"] += 1
            raise RuntimeError("Falha simulada no cancelamento NFC-e")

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

        result = cancelar_venda_completo(
            venda=venda,
            operador=operador,
            request_id=str(uuid.uuid4()),
            tef_client_factory=fake_tef_client_factory,
            sefaz_client=object(),
        )

        venda.refresh_from_db()

        assert chamadas["tef"] == 1
        assert chamadas["fiscal"] == 1
        # Não deve ter ido para CANCELADA devido ao erro fiscal
        assert venda.status == VendaStatus.FINALIZADA
        assert result.status_final == VendaStatus.FINALIZADA
        assert any("Falha ao cancelar NFC-e" in msg for msg in result.erros)


@pytest.mark.django_db(transaction=True)
def test_cancelar_venda_sem_tef_mas_com_nfce(
    two_tenants_with_admins,
    admin_user,
    monkeypatch,
):
    """
    Cenário:
      - Venda FINALIZADA com NFCE.
      - Nenhum tef_client_factory informado (não há TEF).
      - Apenas cancelamento NFC-e é executado.
      - Venda deve ser marcada como CANCELADA.
      - tef_result deve indicar que TEF não foi executado.
    """
    schema1 = two_tenants_with_admins["schema1"]
    admin_username = two_tenants_with_admins["admin_username_1"]

    Filial, Terminal, Venda, _User = _get_models()

    with schema_context(schema1):
        operador = admin_user(admin_username)
        filial = Filial.objects.first()
        assert filial is not None

        terminal = Terminal.objects.create(
            filial=filial,
            identificador="PDV-CAN-05",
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

        chamadas_fiscal = {"count": 0}

        def fake_cancelar_nfce_da_venda(
            *, venda, operador, request_id, sefaz_client
        ):
            chamadas_fiscal["count"] += 1
            return {"ok": True, "tipo": "cancelamento_nfce"}

        # TEF NÃO será chamado porque tef_client_factory=None
        monkeypatch.setattr(
            "vendas.services.vendas.cancelar_venda_service.cancelar_nfce_da_venda",
            fake_cancelar_nfce_da_venda,
        )

        result = cancelar_venda_completo(
            venda=venda,
            operador=operador,
            request_id=str(uuid.uuid4()),
            tef_client_factory=None,
            sefaz_client=object(),
        )

        venda.refresh_from_db()

        assert chamadas_fiscal["count"] == 1
        assert result.erros == []
        assert result.status_anterior == VendaStatus.FINALIZADA
        assert result.status_final == VendaStatus.CANCELADA
        assert "estorno TEF não executado" in (
            result.tef_result.get("info", "")
            if isinstance(result.tef_result, dict)
            else ""
        )
