# tests/reenvio/test_reenviar_nfce_service.py

import uuid
from decimal import Decimal
from dataclasses import dataclass

import pytest
from django.apps import apps
from django.core.exceptions import ValidationError
from django_tenants.utils import schema_context

from vendas.models.venda_models import VendaStatus
from fiscal.services.reenviar_nfce_service import reenviar_nfce, ReenvioNfceResult


def _get_models():
    Filial = apps.get_model("filial", "Filial")
    Terminal = apps.get_model("terminal", "Terminal")
    Venda = apps.get_model("vendas", "Venda")
    User = apps.get_model("usuario", "User")
    NfceDocumento = apps.get_model("fiscal", "NfceDocumento")
    return Filial, Terminal, Venda, User, NfceDocumento


@dataclass
class _FakeReimpressaoResult:
    nfce_id: uuid.UUID
    danfe_url: str
    pdf_base64: str | None = None


@pytest.mark.django_db(transaction=True)
def test_reenviar_nfce_email_sucesso_usa_reimpressao_e_envia_email(
    two_tenants_with_admins,
    admin_user,
    monkeypatch,
):
    """
    Cenário:
      - Venda FINALIZADA, documento_fiscal_tipo = "NFCE".
      - Existe NfceDocumento no tenant.
      - Service de reimpressão retorna URL válida.
      - E-mail é enviado com sucesso (mock de EmailMessage).
      - Resultado não contém erros.
    """
    schema1 = two_tenants_with_admins["schema1"]
    admin_username = two_tenants_with_admins["admin_username_1"]

    Filial, Terminal, Venda, _User, NfceDocumento = _get_models()

    with schema_context(schema1):
        operador = admin_user(admin_username)
        filial = Filial.objects.first()
        assert filial is not None

        terminal = Terminal.objects.create(
            filial=filial,
            identificador="PDV-REENVIO-01",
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

        # ---- Mock do service de reimpressão ----
        def fake_reimprimir_nfce(*, venda, operador, request_id, sefaz_client=None):
            return _FakeReimpressaoResult(
                nfce_id=nfce.id,
                danfe_url="https://exemplo.test/danfe/123",
                pdf_base64=None,
            )

        monkeypatch.setattr(
            "fiscal.services.reenviar_nfce_service.reimprimir_nfce",
            fake_reimprimir_nfce,
        )

        # ---- Mock do EmailMessage para não depender de backend real ----
        enviados = {}

        class FakeEmailMessage:
            def __init__(self, subject, body, to, *args, **kwargs):
                self.subject = subject
                self.body = body
                self.to = to
                enviados["ultimo"] = self

            def attach(self, *args, **kwargs):
                # Não precisamos validar anexo neste cenário
                pass

            def send(self, *args, **kwargs):
                enviados["enviado"] = True
                return 1

        monkeypatch.setattr(
            "fiscal.services.reenviar_nfce_service.EmailMessage",
            FakeEmailMessage,
        )

        result = reenviar_nfce(
            venda=venda,
            operador=operador,
            destinatario_email="cliente@example.com",
            request_id=uuid.uuid4(),
        )

        assert isinstance(result, ReenvioNfceResult)
        assert result.erros == []
        assert result.danfe_url == "https://exemplo.test/danfe/123"
        assert result.destinatario_email == "cliente@example.com"
        assert result.nfce_id == nfce.id

        # Garante que o "envio" de e-mail ocorreu
        assert enviados.get("enviado") is True
        fake_email = enviados["ultimo"]
        assert fake_email.to == ["cliente@example.com"]
        assert "https://exemplo.test/danfe/123" in fake_email.body


@pytest.mark.django_db(transaction=True)
def test_reenviar_nfce_sem_canal_gera_validation_error(
    two_tenants_with_admins,
    admin_user,
    monkeypatch,
):
    """
    Cenário:
      - Venda NFCE.
      - Nenhum canal informado (sem e-mail e sem WhatsApp).
      - Esperado: ValidationError antes mesmo de chamar reimpressão.
    """
    schema1 = two_tenants_with_admins["schema1"]
    admin_username = two_tenants_with_admins["admin_username_1"]

    Filial, Terminal, Venda, _User, NfceDocumento = _get_models()

    with schema_context(schema1):
        operador = admin_user(admin_username)
        filial = Filial.objects.first()
        assert filial is not None

        terminal = Terminal.objects.create(
            filial=filial,
            identificador="PDV-REENVIO-SEM-CANAL",
        )

        venda = Venda.objects.create(
            filial=filial,
            terminal=terminal,
            operador=operador,
            total_bruto=Decimal("50.00"),
            total_liquido=Decimal("50.00"),
            status=VendaStatus.FINALIZADA,
            documento_fiscal_tipo="NFCE",
        )

        # Garante que NÃO chamamos reimpressão se não houver canal
        chamado = {"reimpressao": 0}

        def fake_reimprimir_nfce(*args, **kwargs):
            chamado["reimpressao"] += 1
            raise AssertionError("reimprimir_nfce não deveria ter sido chamado")

        monkeypatch.setattr(
            "fiscal.services.reenviar_nfce_service.reimprimir_nfce",
            fake_reimprimir_nfce,
        )

        with pytest.raises(ValidationError) as excinfo:
            reenviar_nfce(
                venda=venda,
                operador=operador,
                request_id=uuid.uuid4(),
            )

        assert "Pelo menos um canal" in str(excinfo.value)
        assert chamado["reimpressao"] == 0


@pytest.mark.django_db(transaction=True)
def test_reenviar_nfce_quando_reimpressao_falha_propagamos_validation_error(
    two_tenants_with_admins,
    admin_user,
    monkeypatch,
):
    """
    Cenário:
      - Venda NFCE.
      - Canal e-mail informado.
      - reimprimir_nfce levanta ValidationError (ex.: NFC-e não encontrada).
      - Esperado: reenviar_nfce também levanta ValidationError.
    """
    schema1 = two_tenants_with_admins["schema1"]
    admin_username = two_tenants_with_admins["admin_username_1"]

    Filial, Terminal, Venda, _User, NfceDocumento = _get_models()

    with schema_context(schema1):
        operador = admin_user(admin_username)
        filial = Filial.objects.first()
        assert filial is not None

        terminal = Terminal.objects.create(
            filial=filial,
            identificador="PDV-REENVIO-REIMP-ERRO",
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

        def fake_reimprimir_nfce(*args, **kwargs):
            raise ValidationError("NFC-e não encontrada para esta venda.")

        monkeypatch.setattr(
            "fiscal.services.reenviar_nfce_service.reimprimir_nfce",
            fake_reimprimir_nfce,
        )

        with pytest.raises(ValidationError) as excinfo:
            reenviar_nfce(
                venda=venda,
                operador=operador,
                destinatario_email="cliente@example.com",
                request_id=uuid.uuid4(),
            )

        assert "NFC-e não encontrada" in str(excinfo.value)


@pytest.mark.django_db(transaction=True)
def test_reenviar_nfce_quando_envio_email_falha_nao_explode_mas_registra_erro(
    two_tenants_with_admins,
    admin_user,
    monkeypatch,
):
    """
    Cenário:
      - reimpressão retorna DANFE ok.
      - EmailMessage.send() lança exceção (ex.: problema de conexão).
      - Esperado:
        * reenviar_nfce não levanta exceção;
        * result.erros contém entrada referente ao e-mail.
    """
    schema1 = two_tenants_with_admins["schema1"]
    admin_username = two_tenants_with_admins["admin_username_1"]

    Filial, Terminal, Venda, _User, NfceDocumento = _get_models()

    with schema_context(schema1):
        operador = admin_user(admin_username)
        filial = Filial.objects.first()
        assert filial is not None

        terminal = Terminal.objects.create(
            filial=filial,
            identificador="PDV-REENVIO-EMAIL-ERRO",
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

        nfce = NfceDocumento.objects.create(
            filial=filial,
            terminal=terminal,
            numero=2,
            serie=1,
            chave_acesso="2" * 44,
            protocolo="PROTO-ERR-EMAIL",
            status="AUTORIZADA",
            request_id=uuid.uuid4(),
        )

        def fake_reimprimir_nfce(*, venda, operador, request_id, sefaz_client=None):
            return _FakeReimpressaoResult(
                nfce_id=nfce.id,
                danfe_url="https://exemplo.test/danfe/erro-email",
                pdf_base64=None,
            )

        monkeypatch.setattr(
            "fiscal.services.reenviar_nfce_service.reimprimir_nfce",
            fake_reimprimir_nfce,
        )

        class FakeEmailMessageErro:
            def __init__(self, subject, body, to, *args, **kwargs):
                self.subject = subject
                self.body = body
                self.to = to

            def attach(self, *args, **kwargs):
                pass

            def send(self, *args, **kwargs):
                raise RuntimeError("Falha simulada no envio SMTP")

        monkeypatch.setattr(
            "fiscal.services.reenviar_nfce_service.EmailMessage",
            FakeEmailMessageErro,
        )

        result = reenviar_nfce(
            venda=venda,
            operador=operador,
            destinatario_email="cliente@example.com",
            request_id=uuid.uuid4(),
        )

        assert isinstance(result, ReenvioNfceResult)
        assert len(result.erros) == 1
        assert "Erro no envio por e-mail" in result.erros[0]
        assert result.danfe_url == "https://exemplo.test/danfe/erro-email"
