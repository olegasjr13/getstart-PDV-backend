# tests/vendas/pagamentos/test_pagamento_tef_services.py

import logging
from decimal import Decimal

import pytest
from django.apps import apps
from django.core.exceptions import ValidationError
from django_tenants.utils import schema_context

from vendas.models.venda_pagamentos_models import StatusPagamento
from vendas.models.venda_models import VendaStatus
from vendas.services.pagamentos.iniciar_pagamento_service import (
    iniciar_pagamento,
    registrar_pagamento_service,
)
from vendas.services.pagamentos.pagamento_tef_services import (
    iniciar_pagamento_tef_com_cliente,
)
from tef.clients.base import TefIniciarResult

logger = logging.getLogger(__name__)


@pytest.mark.django_db(transaction=True)
def test_iniciar_pagamento_tef_com_cliente_cria_pagamento_pendente_e_teftransacao(
    two_tenants_with_admins,
):
    """
    Cenário:
    - Venda normal com total_liquido = 100,00 e status ABERTA.
    - Método de pagamento configurado para TEF (utiliza_tef=True).
    - Cliente TEF (fake) retorna sucesso de comunicação com NSU.

    Esperado:
    - Criado VendaPagamento:
        * utiliza_tef = True
        * status = PENDENTE
        * valor_solicitado = 100,00
        * valor_autorizado = None
    - Criada TefTransacao ligada ao pagamento com NSU/TIDs corretos.
    """
    schema1 = two_tenants_with_admins["schema1"]

    FilialModel = apps.get_model("filial", "Filial")
    TerminalModel = apps.get_model("terminal", "Terminal")
    UserModel = apps.get_model("usuario", "User")
    MetodoPagamentoModel = apps.get_model("metodoPagamento", "MetodoPagamento")
    VendaModel = apps.get_model("vendas", "Venda")
    TefTransacaoModel = apps.get_model("tef", "TefTransacao")

    with schema_context(schema1):
        filial = FilialModel.objects.first()
        operador = UserModel.objects.first()
        assert filial is not None
        assert operador is not None

        terminal = TerminalModel.objects.create(
            filial=filial,
            identificador="CAIXA-01",
        )

        metodo_tef = MetodoPagamentoModel.objects.create(
            codigo="CRC01",
            tipo="CRC",
            descricao="CRÉDITO TEF",
            utiliza_tef=True,
            permite_troco=False,
            codigo_fiscal="03",
            ativo=True,
        )

        venda = VendaModel.objects.create(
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

        nsu_sitef = "123456"
        nsu_host = "654321"

        class FakeTefClient:
            def iniciar_transacao(self, req):
                # Garante que os dados básicos chegaram corretos no client TEF
                assert req.pagamento is not None
                assert req.terminal == terminal
                assert req.valor == Decimal("100.00")
                return TefIniciarResult(
                    sucesso_comunicacao=True,
                    nsu_sitef=nsu_sitef,
                    nsu_host=nsu_host,
                    codigo_retorno="00",
                    mensagem_retorno="TRANSACAO INICIADA",
                    raw_request="RAW_REQ",
                    raw_response="RAW_RESP",
                )

        tef_client = FakeTefClient()

        logger.info("Iniciando pagamento TEF com cliente fake.")
        pagamento = iniciar_pagamento_tef_com_cliente(
            venda=venda,
            metodo_pagamento=metodo_tef,
            valor=Decimal("100.00"),
            operador=operador,
            terminal=terminal,
            tef_client=tef_client,
        )

        venda.refresh_from_db()
        pagamento.refresh_from_db()

        assert pagamento.utiliza_tef is True
        assert pagamento.status == StatusPagamento.PENDENTE
        assert pagamento.valor_solicitado == Decimal("100.00")
        assert pagamento.valor_autorizado is None

        transacoes = TefTransacaoModel.objects.filter(pagamento=pagamento)
        assert transacoes.count() == 1

        transacao = transacoes.first()
        assert transacao.nsu_sitef == nsu_sitef
        assert transacao.nsu_host == nsu_host
        assert transacao.raw_request == "RAW_REQ"
        assert transacao.raw_response == "RAW_RESP"


@pytest.mark.django_db(transaction=True)
def test_registrar_pagamento_service_autorizado_atualiza_totais_e_status(
    two_tenants_with_admins,
):
    """
    Cenário:
    - Venda de 100,00 com status ABERTA.
    - Pagamento TEF iniciado e PENDENTE.
    - registrar_pagamento_service chamado com autorizado=True e valor_confirmado=100,00.

    Esperado:
    - pagamento.status = AUTORIZADO.
    - pagamento.valor_autorizado = 100,00.
    - venda.total_pago = 100,00.
    - saldo_a_pagar <= 0.
    - venda.status = PAGAMENTO_CONFIRMADO.
    """
    schema1 = two_tenants_with_admins["schema1"]

    FilialModel = apps.get_model("filial", "Filial")
    TerminalModel = apps.get_model("terminal", "Terminal")
    UserModel = apps.get_model("usuario", "User")
    MetodoPagamentoModel = apps.get_model("metodoPagamento", "MetodoPagamento")
    VendaModel = apps.get_model("vendas", "Venda")

    with schema_context(schema1):
        filial = FilialModel.objects.first()
        operador = UserModel.objects.first()
        assert filial is not None
        assert operador is not None

        terminal = TerminalModel.objects.create(
            filial=filial,
            identificador="CAIXA-02",
        )

        metodo_tef = MetodoPagamentoModel.objects.create(
            codigo="CRC02",
            tipo="CRC",
            descricao="CRÉDITO TEF",
            utiliza_tef=True,
            permite_troco=False,
            codigo_fiscal="03",
            ativo=True,
        )

        venda = VendaModel.objects.create(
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

        # Inicia pagamento TEF (PENDENTE)
        pagamento = iniciar_pagamento(
            venda=venda,
            metodo_pagamento=metodo_tef,
            valor=Decimal("100.00"),
            operador=operador,
            usar_tef=True,
        )

        assert pagamento.utiliza_tef is True
        assert pagamento.status == StatusPagamento.PENDENTE
        assert pagamento.valor_autorizado is None

        nsu_sitef = "999000"
        nsu_host = "H000"

        logger.info("Registrando resultado TEF autorizado.")
        registrar_pagamento_service(
            pagamento=pagamento,
            autorizado=True,
            nsu_sitef=nsu_sitef,
            nsu_host=nsu_host,
            codigo_autorizacao="ABC123",
            codigo_retorno="00",
            mensagem_retorno="APROVADO",
            valor_confirmado=Decimal("100.00"),
            raw_request="RAW_REQ_AUTH",
            raw_response="RAW_RESP_AUTH",
        )

        venda.refresh_from_db()
        pagamento.refresh_from_db()

        assert pagamento.status == StatusPagamento.AUTORIZADO
        assert pagamento.valor_autorizado == Decimal("100.00")
        assert pagamento.nsu_sitef == nsu_sitef
        assert pagamento.nsu_host == nsu_host

        assert venda.total_pago == Decimal("100.00")
        assert venda.saldo_a_pagar <= 0
        assert venda.status == VendaStatus.PAGAMENTO_CONFIRMADO


@pytest.mark.django_db(transaction=True)
def test_registrar_pagamento_service_idempotente_quando_status_ja_nao_pendente(
    two_tenants_with_admins,
):
    """
    Cenário:
    - Pagamento TEF PENDENTE.
    - 1ª chamada registrar_pagamento_service => autorizado=True.
        * pagamento.status = AUTORIZADO.
        * venda.total_pago = 100,00.
    - 2ª chamada registrar_pagamento_service com os MESMOS dados/NSU.

    Esperado:
    - 2ª chamada tratada como idempotente:
        * pagamento.status continua AUTORIZADO.
        * venda.total_pago permanece o mesmo.
    """
    schema1 = two_tenants_with_admins["schema1"]

    FilialModel = apps.get_model("filial", "Filial")
    TerminalModel = apps.get_model("terminal", "Terminal")
    UserModel = apps.get_model("usuario", "User")
    MetodoPagamentoModel = apps.get_model("metodoPagamento", "MetodoPagamento")
    VendaModel = apps.get_model("vendas", "Venda")

    with schema_context(schema1):
        filial = FilialModel.objects.first()
        operador = UserModel.objects.first()
        assert filial is not None
        assert operador is not None

        terminal = TerminalModel.objects.create(
            filial=filial,
            identificador="CAIXA-03",
        )

        metodo_tef = MetodoPagamentoModel.objects.create(
            codigo="CRC03",
            tipo="CRC",
            descricao="CRÉDITO TEF",
            utiliza_tef=True,
            permite_troco=False,
            codigo_fiscal="03",
            ativo=True,
        )

        venda = VendaModel.objects.create(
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

        nsu_sitef = "999001"
        nsu_host = "H001"

        logger.info("1ª chamada registrar_pagamento_service (AUTORIZADO).")
        registrar_pagamento_service(
            pagamento=pagamento,
            autorizado=True,
            nsu_sitef=nsu_sitef,
            nsu_host=nsu_host,
            codigo_autorizacao="AUTH777",
            codigo_retorno="00",
            mensagem_retorno="APROVADO",
            valor_confirmado=Decimal("100.00"),
            raw_request="RAW_REQ_1",
            raw_response="RAW_RESP_1",
        )

        venda.refresh_from_db()
        pagamento.refresh_from_db()

        assert pagamento.status == StatusPagamento.AUTORIZADO
        total_pago_apos_primeira = venda.total_pago

        logger.info("2ª chamada registrar_pagamento_service com os mesmos dados (idempotente).")
        registrar_pagamento_service(
            pagamento=pagamento,
            autorizado=True,
            nsu_sitef=nsu_sitef,
            nsu_host=nsu_host,
            codigo_autorizacao="AUTH777",
            codigo_retorno="00",
            mensagem_retorno="APROVADO",
            valor_confirmado=Decimal("100.00"),
            raw_request="RAW_REQ_2",
            raw_response="RAW_RESP_2",
        )

        venda.refresh_from_db()
        pagamento.refresh_from_db()

        assert pagamento.status == StatusPagamento.AUTORIZADO
        assert venda.total_pago == total_pago_apos_primeira


@pytest.mark.django_db(transaction=True)
def test_registrar_pagamento_service_negado_nao_atualiza_totais_e_marca_negado(
    two_tenants_with_admins,
):
    """
    Cenário:
    - Venda de 100,00 com status ABERTA.
    - Pagamento TEF iniciado e PENDENTE.
    - registrar_pagamento_service chamado com autorizado=False.

    Esperado:
    - pagamento.status = NEGADO.
    - pagamento.valor_autorizado é None.
    - pagamento.valor_troco = 0.
    - venda.total_pago permanece 0.
    """
    schema1 = two_tenants_with_admins["schema1"]

    FilialModel = apps.get_model("filial", "Filial")
    TerminalModel = apps.get_model("terminal", "Terminal")
    UserModel = apps.get_model("usuario", "User")
    MetodoPagamentoModel = apps.get_model("metodoPagamento", "MetodoPagamento")
    VendaModel = apps.get_model("vendas", "Venda")

    with schema_context(schema1):
        filial = FilialModel.objects.first()
        operador = UserModel.objects.first()
        assert filial is not None
        assert operador is not None

        terminal = TerminalModel.objects.create(
            filial=filial,
            identificador="CAIXA-04",
        )

        metodo_tef = MetodoPagamentoModel.objects.create(
            codigo="CRC04",
            tipo="CRC",
            descricao="CRÉDITO TEF",
            utiliza_tef=True,
            permite_troco=False,
            codigo_fiscal="03",
            ativo=True,
        )

        venda = VendaModel.objects.create(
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

        assert venda.total_pago == Decimal("0.00")

        logger.info("Registrando resultado TEF NEGADO.")
        registrar_pagamento_service(
            pagamento=pagamento,
            autorizado=False,
            nsu_sitef="NSU_NEGADO",
            nsu_host="HOST_NEGADO",
            codigo_autorizacao=None,
            codigo_retorno="05",
            mensagem_retorno="TRANSACAO NEGADA",
            valor_confirmado=None,
            raw_request="RAW_REQ_NEG",
            raw_response="RAW_RESP_NEG",
        )

        venda.refresh_from_db()
        pagamento.refresh_from_db()

        assert pagamento.status == StatusPagamento.NEGADO
        assert pagamento.valor_autorizado is None
        assert pagamento.valor_troco == Decimal("0.00")
        assert venda.total_pago == Decimal("0.00")
        # saldo_a_pagar continua igual ao total_liquido
        assert venda.saldo_a_pagar == venda.total_liquido


@pytest.mark.django_db(transaction=True)
def test_registrar_pagamento_service_erro_quando_pagamento_nao_tef(two_tenants_with_admins):
    """
    Cenário:
    - Pagamento NÃO TEF (utiliza_tef=False).
    - registrar_pagamento_service deve levantar ValidationError.
    """
    schema1 = two_tenants_with_admins["schema1"]

    FilialModel = apps.get_model("filial", "Filial")
    TerminalModel = apps.get_model("terminal", "Terminal")
    UserModel = apps.get_model("usuario", "User")
    MetodoPagamentoModel = apps.get_model("metodoPagamento", "MetodoPagamento")
    VendaModel = apps.get_model("vendas", "Venda")
    VendaPagamentoModel = apps.get_model("vendas", "VendaPagamento")

    with schema_context(schema1):
        filial = FilialModel.objects.first()
        operador = UserModel.objects.first()
        assert filial is not None
        assert operador is not None

        terminal = TerminalModel.objects.create(
            filial=filial,
            identificador="CAIXA-05",
        )

        metodo_dinheiro = MetodoPagamentoModel.objects.create(
            codigo="DIN01",
            tipo="DIN",
            descricao="DINHEIRO",
            utiliza_tef=False,
            permite_troco=True,
            codigo_fiscal="01",
            ativo=True,
        )

        venda = VendaModel.objects.create(
            filial=filial,
            terminal=terminal,
            operador=operador,
            tipo_venda="VENDA",
            documento_fiscal_tipo="NFCE",
            status=VendaStatus.ABERTA,
            total_bruto=Decimal("50.00"),
            total_desconto=Decimal("0.00"),
            total_liquido=Decimal("50.00"),
            total_pago=Decimal("0.00"),
            total_troco=Decimal("0.00"),
        )

        pagamento = VendaPagamentoModel.objects.create(
            venda=venda,
            metodo_pagamento=metodo_dinheiro,
            valor_solicitado=Decimal("50.00"),
            valor_autorizado=Decimal("50.00"),
            valor_troco=Decimal("0.00"),
            status=StatusPagamento.AUTORIZADO,
            utiliza_tef=False,
        )

        with pytest.raises(ValidationError):
            registrar_pagamento_service(
                pagamento=pagamento,
                autorizado=True,
                nsu_sitef="NSU_ERR",
                nsu_host="HOST_ERR",
                codigo_autorizacao="AUTH_ERR",
                codigo_retorno="00",
                mensagem_retorno="APROVADO",
                valor_confirmado=Decimal("50.00"),
                raw_request="RAW_REQ_ERR",
                raw_response="RAW_RESP_ERR",
            )


@pytest.mark.django_db(transaction=True)
def test_registrar_pagamento_service_idempotente_quando_nsu_ja_registrado(two_tenants_with_admins):
    """
    Cenário:
    - Pagamento TEF PENDENTE.
    - Já existe TefTransacao registrada com o mesmo NSU para este pagamento.
    - registrar_pagamento_service chamado com autorizado=True e mesmo NSU.

    Esperado:
    - Função trata como idempotente (via NSU) e NÃO altera:
        * status do pagamento (permanece PENDENTE).
        * totais da venda.
    """
    schema1 = two_tenants_with_admins["schema1"]

    FilialModel = apps.get_model("filial", "Filial")
    TerminalModel = apps.get_model("terminal", "Terminal")
    UserModel = apps.get_model("usuario", "User")
    MetodoPagamentoModel = apps.get_model("metodoPagamento", "MetodoPagamento")
    VendaModel = apps.get_model("vendas", "Venda")
    TefTransacaoModel = apps.get_model("tef", "TefTransacao")

    with schema_context(schema1):
        filial = FilialModel.objects.first()
        operador = UserModel.objects.first()
        assert filial is not None
        assert operador is not None

        terminal = TerminalModel.objects.create(
            filial=filial,
            identificador="CAIXA-06",
        )

        metodo_tef = MetodoPagamentoModel.objects.create(
            codigo="CRC06",
            tipo="CRC",
            descricao="CRÉDITO TEF",
            utiliza_tef=True,
            permite_troco=False,
            codigo_fiscal="03",
            ativo=True,
        )

        venda = VendaModel.objects.create(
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
        assert venda.total_pago == Decimal("0.00")

        nsu_sitef = "NSU_EXISTE"

        # Cria TefTransacao prévia com o mesmo NSU para simular chamada anterior
        TefTransacaoModel.objects.create(
            pagamento=pagamento,
            venda=venda,
            filial=filial,
            terminal=terminal,
            nsu_sitef=nsu_sitef,
        )

        logger.info("Chamando registrar_pagamento_service com NSU já existente.")
        registrar_pagamento_service(
            pagamento=pagamento,
            autorizado=True,
            nsu_sitef=nsu_sitef,
            nsu_host=None,
            codigo_autorizacao="AUTH_PREV",
            codigo_retorno="00",
            mensagem_retorno="APROVADO",
            valor_confirmado=Decimal("80.00"),
            raw_request="RAW_REQ_EXISTE",
            raw_response="RAW_RESP_EXISTE",
        )

        venda.refresh_from_db()
        pagamento.refresh_from_db()

        # Como já havia transação com esse NSU e o pagamento ainda estava PENDENTE,
        # a função deve tratar como idempotente e não alterar status nem totais.
        assert pagamento.status == StatusPagamento.PENDENTE
        assert pagamento.valor_autorizado is None
        assert venda.total_pago == Decimal("0.00")
        assert venda.saldo_a_pagar == venda.total_liquido
