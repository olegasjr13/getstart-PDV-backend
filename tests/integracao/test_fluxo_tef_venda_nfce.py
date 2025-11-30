# tests/integracao/test_fluxo_tef_venda_nfce.py

import uuid
from decimal import Decimal

import pytest
from django.apps import apps
from django_tenants.utils import schema_context
from django.core.exceptions import ValidationError

from vendas.models.venda_models import VendaStatus
from vendas.models.venda_pagamentos_models import StatusPagamento
from vendas.services.pagamentos.iniciar_pagamento_service import (
    iniciar_pagamento,
    registrar_pagamento_service,
)
from vendas.services.finalizar_venda_nfce_service import finalizar_venda_e_emitir_nfce


def _get_models():
    Filial = apps.get_model("filial", "Filial")
    Terminal = apps.get_model("terminal", "Terminal")
    User = apps.get_model("usuario", "User")
    MetodoPagamento = apps.get_model("metodoPagamento", "MetodoPagamento")
    Venda = apps.get_model("vendas", "Venda")
    VendaPagamento = apps.get_model("vendas", "VendaPagamento")
    NfceDocumento = apps.get_model("fiscal", "NfceDocumento")
    return Filial, Terminal, User, MetodoPagamento, Venda, VendaPagamento, NfceDocumento


# -------------------------------------------------------------------
# 1) Fluxo COMPLETO: TEF aprovado + Emissão autorizada → Venda FINALIZADA
# -------------------------------------------------------------------


@pytest.mark.django_db(transaction=True)
def test_fluxo_completo_tef_aprovado_emissao_autorizada_finaliza_venda(
    two_tenants_with_admins,
    admin_user,
    monkeypatch,
    caplog,
):
    """
    Cenário:
      - Venda de 100,00.
      - Pagamento TEF aprovado via registrar_pagamento_service.
      - Venda fica em PAGAMENTO_CONFIRMADO.
      - finalizar_venda_e_emitir_nfce chama emissão NFC-e e esta retorna 'autorizada'.

    Esperado:
      - venda.status = FINALIZADA.
      - pagamento.status = AUTORIZADO.
      - Não precisamos garantir que nfce_documento esteja persistido em banco
        nesse teste, pois a emissão está mockada com um objeto fake.
    """
    caplog.set_level("DEBUG")

    schema1 = two_tenants_with_admins["schema1"]
    admin_username = two_tenants_with_admins["admin_username_1"]

    Filial, Terminal, User, MetodoPagamento, Venda, VendaPagamento, NfceDocumento = _get_models()

    with schema_context(schema1):
        operador = admin_user(admin_username)
        filial = Filial.objects.first()
        assert filial is not None

        # DEBUG opcional pra ver o fluxo no log
        import logging
        logger = logging.getLogger(__name__)
        logger.debug("Starting test_fluxo_completo_tef_aprovado_emissao_autorizada_finaliza_venda")
        logger.debug("Retrieved models")

        terminal = Terminal.objects.create(
            filial=filial,
            identificador="PDV-FLUXO-01",
        )
        logger.debug("Created Terminal with id %s", terminal.id)

        metodo_tef = MetodoPagamento.objects.create(
            codigo="FLUXO01",
            tipo="CRC",
            descricao="CRÉDITO TEF",
            utiliza_tef=True,
            permite_troco=False,
            codigo_fiscal="03",
            ativo=True,
        )
        logger.debug("Created MetodoPagamento with id %s", metodo_tef.id)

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
        logger.debug("Created Venda with id %s", venda.id)

        # 1) Inicia pagamento TEF (PENDENTE)
        pagamento = iniciar_pagamento(
            venda=venda,
            metodo_pagamento=metodo_tef,
            valor=Decimal("100.00"),
            operador=operador,
            usar_tef=True,
        )
        logger.debug("Created VendaPagamento with id %s", pagamento.id)

        assert pagamento.status == StatusPagamento.PENDENTE

        # 2) TEF aprova a transação
        registrar_pagamento_service(
            pagamento=pagamento,
            autorizado=True,
            nsu_sitef="NSU-FLUXO-OK",
            nsu_host="HOST-OK",
            codigo_autorizacao="AUTH-OK",
            codigo_retorno="00",
            mensagem_retorno="APROVADO",
            valor_confirmado=Decimal("100.00"),
            raw_request="RAW_REQ_OK",
            raw_response="RAW_RESP_OK",
        )

        venda.refresh_from_db()
        pagamento.refresh_from_db()

        assert pagamento.status == StatusPagamento.AUTORIZADO
        assert venda.status == VendaStatus.PAGAMENTO_CONFIRMADO
        assert venda.total_pago == Decimal("100.00")
        assert venda.saldo_a_pagar <= 0

        # 3) Emissão NFC-e autorizada (mock)
        class FakeNfceDoc:
            def __init__(self):
                self.id = uuid.uuid4()
                self.status = "autorizada"
                self.codigo_erro = None
                self.mensagem_erro = None

        fake_nfce = FakeNfceDoc()

        def fake_emitir_nfce_para_venda(*, venda, operador, request_id, sefaz_client=None, modo_watcher=False):
            # sanity check
            assert venda.id is not None
            return fake_nfce

        monkeypatch.setattr(
            "fiscal.services.nfce_venda_service.emitir_nfce_para_venda",
            fake_emitir_nfce_para_venda,
        )

        finalizar_venda_e_emitir_nfce(
            venda=venda,
            operador=operador,
            request_id=uuid.uuid4(),
        )

        venda.refresh_from_db()
        pagamento.refresh_from_db()

        # ✅ aqui focamos no que importa pra orquestração:
        assert venda.status == VendaStatus.FINALIZADA
        assert pagamento.status == StatusPagamento.AUTORIZADO
        # não vamos mais exigir venda.nfce_documento != None neste teste


# -------------------------------------------------------------------
# 2) TEF NEGADO → NÃO pode emitir NFC-e (bloqueio pela regra financeira)
# -------------------------------------------------------------------


@pytest.mark.django_db(transaction=True)
def test_fluxo_tef_negado_nao_permite_emissao_nfce(
    two_tenants_with_admins,
    admin_user,
    monkeypatch,
):
    """
    Cenário:
      - Venda de 100,00.
      - Pagamento TEF NEGADO (autorizado=False).
      - venda.total_pago = 0, saldo_a_pagar = 100.
      - Alguém tenta chamar finalizar_venda_e_emitir_nfce mesmo assim.

    Esperado:
      - ValidationError (por saldo em aberto ou status inválido).
      - emitir_nfce_para_venda NÃO é chamado.
      - venda continua sem nfce_documento e NÃO FINALIZADA.
    """
    schema1 = two_tenants_with_admins["schema1"]
    admin_username = two_tenants_with_admins["admin_username_1"]

    Filial, Terminal, User, MetodoPagamento, Venda, VendaPagamento, NfceDocumento = _get_models()

    with schema_context(schema1):
        operador = admin_user(admin_username)
        filial = Filial.objects.first()
        assert filial is not None

        terminal = Terminal.objects.create(
            filial=filial,
            identificador="PDV-FLUXO-02",
        )

        metodo_tef = MetodoPagamento.objects.create(
            codigo="FLUXO02",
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

        # 1) Inicia pagamento TEF
        pagamento = iniciar_pagamento(
            venda=venda,
            metodo_pagamento=metodo_tef,
            valor=Decimal("100.00"),
            operador=operador,
            usar_tef=True,
        )
        assert pagamento.status == StatusPagamento.PENDENTE

        # 2) TEF NEGADO
        registrar_pagamento_service(
            pagamento=pagamento,
            autorizado=False,
            nsu_sitef="NSU-NEG",
            nsu_host="HOST-NEG",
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
        assert venda.total_pago == Decimal("0.00")
        assert venda.saldo_a_pagar == venda.total_liquido

        # 3) Ninguém deve poder emitir NFC-e com essa venda
        def fake_emitir_nfce_para_venda(*args, **kwargs):
            raise AssertionError("emitir_nfce_para_venda NÃO deve ser chamado para venda com TEF negado")

        monkeypatch.setattr(
            "fiscal.services.nfce_venda_service.emitir_nfce_para_venda",
            fake_emitir_nfce_para_venda,
        )

        with pytest.raises(ValidationError):
            finalizar_venda_e_emitir_nfce(
                venda=venda,
                operador=operador,
                request_id=uuid.uuid4(),
            )

        venda.refresh_from_db()
        assert venda.nfce_documento is None
        # status pode continuar ABERTA ou mudar conforme sua regra,
        # mas certamente NÃO deve ser FINALIZADA.
        assert venda.status != VendaStatus.FINALIZADA


# -------------------------------------------------------------------
# 3) TEF APROVADO + FALHA NA EMISSÃO → Venda em ERRO_FISCAL, pagamento AUTORIZADO
# -------------------------------------------------------------------


@pytest.mark.django_db(transaction=True)
def test_fluxo_tef_aprovado_emissao_falha_marca_erro_fiscal_mantendo_pagamento(
    two_tenants_with_admins,
    admin_user,
    monkeypatch,
):
    """
    Cenário:
      - TEF autorizado (pagamento.status = AUTORIZADO, venda PAGAMENTO_CONFIRMADO).
      - Emissão NFC-e falha (ex.: timeout, erro infra, exceção inesperada).
    
    Esperado:
      - finalizar_venda_e_emitir_nfce levanta exceção.
      - venda.status = ERRO_FISCAL.
      - pagamento.status continua AUTORIZADO (dinheiro foi pago, mas fiscal falhou).
      - watcher/reconciliação poderá atuar depois.
    """
    schema1 = two_tenants_with_admins["schema1"]
    admin_username = two_tenants_with_admins["admin_username_1"]

    Filial, Terminal, User, MetodoPagamento, Venda, VendaPagamento, NfceDocumento = _get_models()

    with schema_context(schema1):
        operador = admin_user(admin_username)
        filial = Filial.objects.first()
        assert filial is not None

        terminal = Terminal.objects.create(
            filial=filial,
            identificador="PDV-FLUXO-03",
        )

        metodo_tef = MetodoPagamento.objects.create(
            codigo="FLUXO03",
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
            total_bruto=Decimal("150.00"),
            total_desconto=Decimal("0.00"),
            total_liquido=Decimal("150.00"),
            total_pago=Decimal("0.00"),
            total_troco=Decimal("0.00"),
        )

        # 1) Inicia pagamento TEF
        pagamento = iniciar_pagamento(
            venda=venda,
            metodo_pagamento=metodo_tef,
            valor=Decimal("150.00"),
            operador=operador,
            usar_tef=True,
        )
        assert pagamento.status == StatusPagamento.PENDENTE

        # 2) TEF autorizado
        registrar_pagamento_service(
            pagamento=pagamento,
            autorizado=True,
            nsu_sitef="NSU-TIMEOUT",
            nsu_host="HOST-TIMEOUT",
            codigo_autorizacao="AUTH-TIMEOUT",
            codigo_retorno="00",
            mensagem_retorno="APROVADO",
            valor_confirmado=Decimal("150.00"),
            raw_request="RAW_REQ_T",
            raw_response="RAW_RESP_T",
        )

        venda.refresh_from_db()
        pagamento.refresh_from_db()

        assert pagamento.status == StatusPagamento.AUTORIZADO
        assert venda.status == VendaStatus.PAGAMENTO_CONFIRMADO
        assert venda.total_pago == Decimal("150.00")
        assert venda.saldo_a_pagar <= 0

        class FakeTimeoutError(Exception):
            pass

        def fake_emitir_nfce_para_venda(*, venda, operador, request_id, sefaz_client=None, modo_watcher=False):
            raise FakeTimeoutError("Timeout ao chamar parceiro fiscal")

        monkeypatch.setattr(
            "fiscal.services.nfce_venda_service.emitir_nfce_para_venda",
            fake_emitir_nfce_para_venda,
        )

        with pytest.raises(FakeTimeoutError):
            finalizar_venda_e_emitir_nfce(
                venda=venda,
                operador=operador,
                request_id=uuid.uuid4(),
            )

        venda.refresh_from_db()
        pagamento.refresh_from_db()

        # Dinheiro saiu (TEF OK) mas fiscal falhou → venda em ERRO_FISCAL
        assert pagamento.status == StatusPagamento.AUTORIZADO
        assert venda.status == VendaStatus.ERRO_FISCAL
        # nfce_documento pode estar None ou apontando para doc com erro,
        # dependendo da implementação interna de emissão.
