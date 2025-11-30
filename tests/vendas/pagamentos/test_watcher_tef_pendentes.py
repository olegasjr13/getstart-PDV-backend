# tests/vendas/pagamentos/test_watcher_tef_pendentes.py

import pytest
from decimal import Decimal
from django.apps import apps
from django_tenants.utils import schema_context

from vendas.models.venda_models import VendaStatus
from vendas.models.venda_pagamentos_models import StatusPagamento
from vendas.services.pagamentos.iniciar_pagamento_service import iniciar_pagamento
from vendas.services.pagamentos.watcher_tef_pendentes_service import (
    reconciliar_pagamentos_tef_pendentes,
)


def _get_models():
    Filial = apps.get_model("filial", "Filial")
    Terminal = apps.get_model("terminal", "Terminal")
    User = apps.get_model("usuario", "User")
    MetodoPagamento = apps.get_model("metodoPagamento", "MetodoPagamento")
    Venda = apps.get_model("vendas", "Venda")
    TefTransacao = apps.get_model("tef", "TefTransacao")
    return Filial, Terminal, User, MetodoPagamento, Venda, TefTransacao


# ---------------------------
# Cenário 1: adquirente autorizou
# ---------------------------

@pytest.mark.django_db(transaction=True)
def test_watcher_tef_pendente_atualiza_para_autorizado(
    two_tenants_with_admins,
):
    schema1 = two_tenants_with_admins["schema1"]

    (
        Filial,
        Terminal,
        User,
        MetodoPagamento,
        Venda,
        TefTransacao,
    ) = _get_models()

    with schema_context(schema1):
        filial = Filial.objects.first()
        operador = User.objects.first()
        assert filial is not None
        assert operador is not None

        terminal = Terminal.objects.create(
            filial=filial,
            identificador="PDV-TEF-01",
        )

        metodo_tef = MetodoPagamento.objects.create(
            codigo="TEF-01",
            tipo="CRC",
            descricao="CRÉDITO TEF",
            utiliza_tef=True,
            permite_troco=False,
            codigo_fiscal="03",
            ativo=True,
        )

        venda = Venda.objects.create(
            filial=filial,
            terminal=terminal,
            operador=operador,
            tipo_venda="VENDA",
            documento_fiscal_tipo="NFCE",
            status=VendaStatus.ABERTA,
            total_bruto=Decimal("100.00"),
            total_desconto=Decimal("0.00"),
            total_liquido=Decimal("100.00"),
            total_pago=Decimal("0.00"),
            total_troco=Decimal("0.00"),
        )

        pagamento = iniciar_pagamento(
            venda=venda,
            metodo_pagamento=metodo_tef,
            valor=Decimal("100.00"),
            operador=operador,
            usar_tef=True,
        )
        print(f"Pagamento criado: {pagamento.id} com status {pagamento.status}")
        assert pagamento.status == StatusPagamento.PENDENTE

        transacao = TefTransacao.objects.create(
            pagamento=pagamento,
            venda=venda,
            filial=filial,
            terminal=terminal,
            nsu_sitef="NSU-PEND-OK",
            nsu_host="HOST-PEND-OK",
        )

        class FakeTefClientAutorizado:
            def __init__(self, terminal_):
                self.terminal = terminal_

            def consultar_transacao(self, nsu_sitef, nsu_host, valor):
                assert nsu_sitef == "NSU-PEND-OK"
                return {
                    "autorizada": True,
                    "finalizada": True,
                    "codigo_retorno": "00",
                    "mensagem_retorno": "APROVADO",
                    "valor_confirmado": str(valor),
                }

        def tef_client_factory(terminal_arg):
            assert terminal_arg.id == terminal.id
            return FakeTefClientAutorizado(terminal_arg)

        resultados = reconciliar_pagamentos_tef_pendentes(
            limite=10,
            tef_client_factory=tef_client_factory,
        )

        assert len(resultados) == 1
        res = resultados[0]
        assert res["pagamento_id"] == pagamento.id
        assert res["acao"] == "atualizado"
        assert "autorizada" in res["motivo"]

        pagamento.refresh_from_db()
        venda.refresh_from_db()

        assert pagamento.status == StatusPagamento.AUTORIZADO
        assert venda.total_pago == Decimal("100.00")
        assert venda.saldo_a_pagar <= 0
        # status da venda deve ter avançado conforme sua state machine (PG_OK, etc.)
        assert venda.status != VendaStatus.ABERTA


# ---------------------------
# Cenário 2: adquirente negou
# ---------------------------

@pytest.mark.django_db(transaction=True)
def test_watcher_tef_pendente_atualiza_para_negado(
    two_tenants_with_admins,
):
    schema1 = two_tenants_with_admins["schema1"]

    (
        Filial,
        Terminal,
        User,
        MetodoPagamento,
        Venda,
        TefTransacao,
    ) = _get_models()

    with schema_context(schema1):
        filial = Filial.objects.first()
        operador = User.objects.first()
        assert filial is not None
        assert operador is not None

        terminal = Terminal.objects.create(
            filial=filial,
            identificador="PDV-TEF-02",
        )

        metodo_tef = MetodoPagamento.objects.create(
            codigo="TEF-02",
            tipo="CRC",
            descricao="CRÉDITO TEF",
            utiliza_tef=True,
            permite_troco=False,
            codigo_fiscal="03",
            ativo=True,
        )

        venda = Venda.objects.create(
            filial=filial,
            terminal=terminal,
            operador=operador,
            tipo_venda="VENDA",
            documento_fiscal_tipo="NFCE",
            status=VendaStatus.ABERTA,
            total_bruto=Decimal("80.00"),
            total_desconto=Decimal("0.00"),
            total_liquido=Decimal("80.00"),
            total_pago=Decimal("0.00"),
            total_troco=Decimal("0.00"),
        )

        pagamento = iniciar_pagamento(
            venda=venda,
            metodo_pagamento=metodo_tef,
            valor=Decimal("80.00"),
            operador=operador,
            usar_tef=True,
        )

        assert pagamento.status == StatusPagamento.PENDENTE

        TefTransacao.objects.create(
            pagamento=pagamento,
            venda=venda,
            filial=filial,
            terminal=terminal,
            nsu_sitef="NSU-PEND-NEG",
            nsu_host="HOST-PEND-NEG",
        )

        class FakeTefClientNegado:
            def __init__(self, terminal_):
                self.terminal = terminal_

            def consultar_transacao(self, nsu_sitef, nsu_host, valor):
                assert nsu_sitef == "NSU-PEND-NEG"
                return {
                    "autorizada": False,
                    "finalizada": True,
                    "codigo_retorno": "05",
                    "mensagem_retorno": "TRANSACAO NEGADA",
                }

        def tef_client_factory(terminal_arg):
            return FakeTefClientNegado(terminal_arg)

        resultados = reconciliar_pagamentos_tef_pendentes(
            limite=10,
            tef_client_factory=tef_client_factory,
        )

        assert len(resultados) == 1
        res = resultados[0]
        assert res["pagamento_id"] == pagamento.id
        assert res["acao"] == "atualizado"
        assert "não autorizada" in res["motivo"]

        pagamento.refresh_from_db()
        venda.refresh_from_db()

        assert pagamento.status == StatusPagamento.NEGADO
        assert venda.total_pago == Decimal("0.00")
        assert venda.saldo_a_pagar == venda.total_liquido


# ---------------------------
# Cenário 3: adquirente ainda pendente
# ---------------------------

@pytest.mark.django_db(transaction=True)
def test_watcher_tef_pendente_mantem_quando_adquirente_ainda_pendente(
    two_tenants_with_admins,
):
    schema1 = two_tenants_with_admins["schema1"]

    (
        Filial,
        Terminal,
        User,
        MetodoPagamento,
        Venda,
        TefTransacao,
    ) = _get_models()

    with schema_context(schema1):
        filial = Filial.objects.first()
        operador = User.objects.first()
        assert filial is not None
        assert operador is not None

        terminal = Terminal.objects.create(
            filial=filial,
            identificador="PDV-TEF-03",
        )

        metodo_tef = MetodoPagamento.objects.create(
            codigo="TEF-03",
            tipo="CRC",
            descricao="CRÉDITO TEF",
            utiliza_tef=True,
            permite_troco=False,
            codigo_fiscal="03",
            ativo=True,
        )

        venda = Venda.objects.create(
            filial=filial,
            terminal=terminal,
            operador=operador,
            tipo_venda="VENDA",
            documento_fiscal_tipo="NFCE",
            status=VendaStatus.ABERTA,
            total_bruto=Decimal("60.00"),
            total_desconto=Decimal("0.00"),
            total_liquido=Decimal("60.00"),
            total_pago=Decimal("0.00"),
            total_troco=Decimal("0.00"),
        )

        pagamento = iniciar_pagamento(
            venda=venda,
            metodo_pagamento=metodo_tef,
            valor=Decimal("60.00"),
            operador=operador,
            usar_tef=True,
        )

        assert pagamento.status == StatusPagamento.PENDENTE

        TefTransacao.objects.create(
            pagamento=pagamento,
            venda=venda,
            filial=filial,
            terminal=terminal,
            nsu_sitef="NSU-PEND-PEND",
            nsu_host="HOST-PEND-PEND",
        )

        class FakeTefClientAindaPendente:
            def __init__(self, terminal_):
                self.terminal = terminal_

            def consultar_transacao(self, nsu_sitef, nsu_host, valor):
                return {
                    "autorizada": False,
                    "finalizada": False,
                    "codigo_retorno": "99",
                    "mensagem_retorno": "EM PROCESSAMENTO",
                }

        def tef_client_factory(terminal_arg):
            return FakeTefClientAindaPendente(terminal_arg)

        resultados = reconciliar_pagamentos_tef_pendentes(
            limite=10,
            tef_client_factory=tef_client_factory,
        )

        assert len(resultados) == 1
        res = resultados[0]
        assert res["pagamento_id"] == pagamento.id
        assert res["acao"] == "mantido"
        assert "pendente" in res["motivo"].lower()

        pagamento.refresh_from_db()
        venda.refresh_from_db()

        assert pagamento.status == StatusPagamento.PENDENTE
        assert venda.total_pago == Decimal("0.00")


# ---------------------------
# Cenário 4: pagamento pendente sem NSU
# ---------------------------

@pytest.mark.django_db(transaction=True)
def test_watcher_tef_pendente_sem_nsu_marca_sem_nsu(
    two_tenants_with_admins,
):
    schema1 = two_tenants_with_admins["schema1"]

    (
        Filial,
        Terminal,
        User,
        MetodoPagamento,
        Venda,
        TefTransacao,
    ) = _get_models()

    with schema_context(schema1):
        filial = Filial.objects.first()
        operador = User.objects.first()
        assert filial is not None
        assert operador is not None

        terminal = Terminal.objects.create(
            filial=filial,
            identificador="PDV-TEF-04",
        )

        metodo_tef = MetodoPagamento.objects.create(
            codigo="TEF-04",
            tipo="CRC",
            descricao="CRÉDITO TEF",
            utiliza_tef=True,
            permite_troco=False,
            codigo_fiscal="03",
            ativo=True,
        )

        venda = Venda.objects.create(
            filial=filial,
            terminal=terminal,
            operador=operador,
            tipo_venda="VENDA",
            documento_fiscal_tipo="NFCE",
            status=VendaStatus.ABERTA,
            total_bruto=Decimal("40.00"),
            total_desconto=Decimal("0.00"),
            total_liquido=Decimal("40.00"),
            total_pago=Decimal("0.00"),
            total_troco=Decimal("0.00"),
        )

        pagamento = iniciar_pagamento(
            venda=venda,
            metodo_pagamento=metodo_tef,
            valor=Decimal("40.00"),
            operador=operador,
            usar_tef=True,
        )

        assert pagamento.status == StatusPagamento.PENDENTE

        # Cria TefTransacao sem NSU
        TefTransacao.objects.create(
            pagamento=pagamento,
            venda=venda,
            filial=filial,
            terminal=terminal,
            nsu_sitef=None,
            nsu_host=None,
        )

        def tef_client_factory(_terminal):
            raise AssertionError("tef_client_factory não deveria ser chamado quando não há NSU.")

        resultados = reconciliar_pagamentos_tef_pendentes(
            limite=10,
            tef_client_factory=tef_client_factory,
        )

        assert len(resultados) == 1
        res = resultados[0]
        assert res["pagamento_id"] == pagamento.id
        assert res["acao"] == "sem_nsu"
        assert "sem TefTransacao com NSU" in res["motivo"]

        pagamento.refresh_from_db()
        assert pagamento.status == StatusPagamento.PENDENTE
