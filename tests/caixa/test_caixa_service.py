# tests/caixa/test_caixa_service.py

import pytest
from decimal import Decimal
from django.apps import apps
from django.core.exceptions import ValidationError
from django_tenants.utils import schema_context

from caixa.models.caixa_models import Caixa
from caixa.services.caixa_service import CaixaService, CaixaServiceError



@pytest.mark.django_db(transaction=True)
def test_abrir_caixa_em_terminal_que_nao_permite_caixa(two_tenants_with_admins):
    """
    Cenário:
    - Terminal com abre_fecha_caixa = False
    - Operador tenta abrir caixa

    Esperado:
    - CaixaServiceError com código TERMINAL_NAO_PERMITE_CAIXA
    - Nenhum caixa deve ser criado
    """

    schema1 = two_tenants_with_admins["schema1"]

    # Carrega modelos pelo apps.get_model (igual ao outro teste)
    TerminalModel = apps.get_model("terminal", "Terminal")
    UserModel = apps.get_model("usuario", "User")
    FilialModel = apps.get_model("filial", "Filial")
    CaixaModel = apps.get_model("caixa", "Caixa")

    with schema_context(schema1):
        filial = FilialModel.objects.first()
        operador = UserModel.objects.first()

        # Terminal sem permissão para abrir caixa
        terminal = TerminalModel.objects.create(
            filial=filial,
            identificador="CX_TESTE_001",
            abre_fecha_caixa=False,
            ativo=True,
        )

        with pytest.raises(CaixaServiceError) as exc:
            CaixaService.abrir_caixa(
                terminal=terminal,
                operador=operador,
                saldo_inicial=Decimal("100.00")
            )

        # Verificações
        assert exc.value.code == "TERMINAL_NAO_PERMITE_CAIXA"
        assert CaixaModel.objects.count() == 0


@pytest.mark.django_db(transaction=True)
def test_abrir_segundo_caixa_para_mesmo_terminal(two_tenants_with_admins):
    """
    Cenário:
    - Terminal permite abertura de caixa
    - Um caixa é aberto normalmente
    - Tentativa de abrir um segundo caixa no mesmo terminal sem fechar o primeiro

    Esperado:
    - CaixaServiceError com código CAIXA_JA_ABERTO
    - Apenas um caixa existente no banco
    """

    schema1 = two_tenants_with_admins["schema1"]

    # Carregando modelos exatamente como no padrão anterior
    TerminalModel = apps.get_model("terminal", "Terminal")
    UserModel = apps.get_model("usuario", "User")
    FilialModel = apps.get_model("filial", "Filial")
    CaixaModel = apps.get_model("caixa", "Caixa")

    with schema_context(schema1):
        filial = FilialModel.objects.first()
        operador = UserModel.objects.first()
        
        # Terminal apto a abrir caixa
        terminal = TerminalModel.objects.create(
            filial=filial,
            identificador="CX_DUPLO_001",
            abre_fecha_caixa=True,
            ativo=True,
        )

        # Primeira abertura — deve funcionar
        CaixaService.abrir_caixa(
            terminal=terminal,
            operador=operador,
            saldo_inicial=Decimal("0.00"),
        )

        # Segunda abertura — deve falhar
        with pytest.raises(CaixaServiceError) as exc:
            CaixaService.abrir_caixa(
                terminal=terminal,
                operador=operador,
                saldo_inicial=Decimal("0.00"),
            )

        assert exc.value.code == "CAIXA_JA_ABERTO"
        assert CaixaModel.objects.filter(terminal=terminal).count() == 1

@pytest.mark.django_db(transaction=True)
def test_abrir_caixa_para_operadores_diferentes_no_mesmo_terminal(two_tenants_with_admins):
    """
    Cenário:
    - Terminal permite abertura de caixa
    - Operador A abre um caixa
    - Operador B também abre um caixa no mesmo terminal

    Esperado:
    - Ambas aberturas devem ser permitidas
    - Devem existir DOIS caixas ativos, cada um com operador diferente
    """

    schema1 = two_tenants_with_admins["schema1"]

    TerminalModel = apps.get_model("terminal", "Terminal")
    UserModel = apps.get_model("usuario", "User")
    FilialModel = apps.get_model("filial", "Filial")
    CaixaModel = apps.get_model("caixa", "Caixa")

    with schema_context(schema1):
        filial = FilialModel.objects.first()

        # Criando dois operadores distintos
        operador1 = UserModel.objects.create_user(
            username="operadorA",
            password="123456"
        )
        operador2 = UserModel.objects.create_user(
            username="operadorB",
            password="123456"
        )

        terminal = TerminalModel.objects.create(
            filial=filial,
            identificador="CX_MULTI_OP_001",
            abre_fecha_caixa=True,
            ativo=True,
        )

        # Abertura do operador 1
        caixa1 = CaixaService.abrir_caixa(
            terminal=terminal,
            operador=operador1,
            saldo_inicial=Decimal("50.00"),
        )

        # Abertura do operador 2 — permitido!
        caixa2 = CaixaService.abrir_caixa(
            terminal=terminal,
            operador=operador2,
            saldo_inicial=Decimal("80.00"),
        )

        # Verificações
        assert CaixaModel.objects.filter(terminal=terminal).count() == 2

        assert caixa1.operador == operador1
        assert caixa2.operador == operador2

        assert caixa1.id != caixa2.id, "Cada caixa deve ser um registro independente."

        # Ambientes independentes
        assert caixa1.saldo_inicial == Decimal("50.00")
        assert caixa2.saldo_inicial == Decimal("80.00")