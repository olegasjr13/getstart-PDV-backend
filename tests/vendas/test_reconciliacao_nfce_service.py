# tests/vendas/emissao/test_reconciliacao_nfce_service.py

import uuid
from decimal import Decimal

import pytest
from django.apps import apps
from django_tenants.utils import schema_context

from vendas.models.venda_models import VendaStatus


@pytest.mark.django_db(transaction=True)
def test_reconciliar_vendas_pagas_sem_nfce_emite_para_vendas_sem_documento(
    two_tenants_with_admins,
    monkeypatch,
):
    schema1 = two_tenants_with_admins["schema1"]

    FilialModel = apps.get_model("filial", "Filial")
    TerminalModel = apps.get_model("terminal", "Terminal")
    UserModel = apps.get_model("usuario", "User")
    VendaModel = apps.get_model("vendas", "Venda")

    with schema_context(schema1):
        filial = FilialModel.objects.first()
        operador = UserModel.objects.first()
        assert filial is not None
        assert operador is not None

        terminal = TerminalModel.objects.create(
            filial=filial,
            identificador="PDV-REC-01",
        )

        venda = VendaModel.objects.create(
            filial=filial,
            terminal=terminal,
            operador=operador,
            status=VendaStatus.PAGAMENTO_CONFIRMADO,
            total_bruto=Decimal("100.00"),
            total_liquido=Decimal("100.00"),
            total_pago=Decimal("100.00"),
        )

        assert venda.nfce_documento is None

        chamadas = {
            "finalizar": [],
            "factory_filial_ids": [],
        }

        def fake_finalizar_venda_e_emitir_nfce(*, venda, operador, request_id, sefaz_client):
            chamadas["finalizar"].append(
                {
                    "venda_id": venda.id,
                    "operador_id": operador.id,
                    "request_id": str(request_id),
                }
            )

            class DummyDoc:
                def __init__(self, id_):
                    self.id = id_

            return DummyDoc(id_=uuid.uuid4())

        # Patching no módulo real do orquestrador
        monkeypatch.setattr(
            "vendas.services.finalizar_venda_nfce_service.finalizar_venda_e_emitir_nfce",
            fake_finalizar_venda_e_emitir_nfce,
        )

        def fake_sefaz_client_factory(filial_arg):
            chamadas["factory_filial_ids"].append(filial_arg.id)
            return object()

        from vendas.services.reconciliacao_nfce_service import (
            reconciliar_vendas_pagas_sem_nfce,
        )

        resultados = reconciliar_vendas_pagas_sem_nfce(
            limite=10,
            sefaz_client_factory=fake_sefaz_client_factory,
        )

        assert len(resultados) == 1
        res = resultados[0]
        assert res["venda_id"] == venda.id
        assert res["status"] == "emitida"
        assert res["nfce_documento_id"] is not None

        # Garantir que usamos a filial correta no factory
        assert chamadas["factory_filial_ids"] == [filial.id]

        # Garantir que o orquestrador foi invocado exatamente uma vez
        assert len(chamadas["finalizar"]) == 1
        assert chamadas["finalizar"][0]["venda_id"] == venda.id


@pytest.mark.django_db(transaction=True)
def test_reconciliar_vendas_pagas_sem_nfce_ignora_vendas_com_documento_ou_status_invalido(
    two_tenants_with_admins,
    monkeypatch,
):
    schema1 = two_tenants_with_admins["schema1"]

    FilialModel = apps.get_model("filial", "Filial")
    TerminalModel = apps.get_model("terminal", "Terminal")
    UserModel = apps.get_model("usuario", "User")
    VendaModel = apps.get_model("vendas", "Venda")
    NfceDocumentoModel = apps.get_model("fiscal", "NfceDocumento")

    with schema_context(schema1):
        filial = FilialModel.objects.first()
        operador = UserModel.objects.first()
        assert filial is not None
        assert operador is not None

        terminal = TerminalModel.objects.create(
            filial=filial,
            identificador="PDV-REC-02",
        )
        print("DEBUG: Created Terminal with id", terminal.id)
        # 1) Venda paga mas JÁ com documento
        doc = NfceDocumentoModel.objects.create(
            filial=filial,
            status="autorizada",
        )
        print("DEBUG: Created NfceDocumento with id", doc.id)
        venda_com_doc = VendaModel.objects.create(
            filial=filial,
            terminal=terminal,
            operador=operador,
            status=VendaStatus.PAGAMENTO_CONFIRMADO,
            total_bruto=Decimal("50.00"),
            total_liquido=Decimal("50.00"),
            total_pago=Decimal("50.00"),
            nfce_documento=doc,
        )

        # 2) Venda com status diferente de PAGAMENTO_CONFIRMADO
        venda_status_invalido = VendaModel.objects.create(
            filial=filial,
            terminal=terminal,
            operador=operador,
            status=VendaStatus.ABERTA,
            total_bruto=Decimal("30.00"),
            total_liquido=Decimal("30.00"),
            total_pago=Decimal("0.00"),
        )

        # 3) Venda elegível (paga sem doc)
        venda_ok = VendaModel.objects.create(
            filial=filial,
            terminal=terminal,
            operador=operador,
            status=VendaStatus.PAGAMENTO_CONFIRMADO,
            total_bruto=Decimal("80.00"),
            total_liquido=Decimal("80.00"),
            total_pago=Decimal("80.00"),
        )

        chamadas = {"finalizar_ids": []}

        def fake_finalizar_venda_e_emitir_nfce(*, venda, operador, request_id, sefaz_client):
            chamadas["finalizar_ids"].append(venda.id)

            class DummyDoc:
                def __init__(self, id_):
                    self.id = id_

            return DummyDoc(id_=uuid.uuid4())

        monkeypatch.setattr(
            "vendas.services.finalizar_venda_nfce_service.finalizar_venda_e_emitir_nfce",
            fake_finalizar_venda_e_emitir_nfce,
        )

        from vendas.services.reconciliacao_nfce_service import (
            reconciliar_vendas_pagas_sem_nfce,
        )

        resultados = reconciliar_vendas_pagas_sem_nfce(limite=10)

        # Apenas a venda_ok deve ser processada
        assert len(resultados) == 1
        assert resultados[0]["venda_id"] == venda_ok.id
        assert resultados[0]["status"] == "emitida"

        assert chamadas["finalizar_ids"] == [venda_ok.id]

        # Sanidade: vendas ignoradas continuam intocadas
        venda_com_doc.refresh_from_db()
        venda_status_invalido.refresh_from_db()
        assert venda_com_doc.nfce_documento_id is not None
        assert venda_status_invalido.nfce_documento_id is None


@pytest.mark.django_db(transaction=True)
def test_reconciliar_vendas_pagas_sem_nfce_registra_erro_quando_finalizacao_falha(
    two_tenants_with_admins,
    monkeypatch,
):
    schema1 = two_tenants_with_admins["schema1"]

    FilialModel = apps.get_model("filial", "Filial")
    TerminalModel = apps.get_model("terminal", "Terminal")
    UserModel = apps.get_model("usuario", "User")
    VendaModel = apps.get_model("vendas", "Venda")

    with schema_context(schema1):
        filial = FilialModel.objects.first()
        operador = UserModel.objects.first()
        assert filial is not None
        assert operador is not None

        terminal = TerminalModel.objects.create(
            filial=filial,
            identificador="PDV-REC-03",
        )

        venda = VendaModel.objects.create(
            filial=filial,
            terminal=terminal,
            operador=operador,
            status=VendaStatus.PAGAMENTO_CONFIRMADO,
            total_bruto=Decimal("120.00"),
            total_liquido=Decimal("120.00"),
            total_pago=Decimal("120.00"),
        )

        def fake_finalizar_venda_e_emitir_nfce(*, venda, operador, request_id, sefaz_client):
            raise RuntimeError("Falha simulada na emissão")

        monkeypatch.setattr(
            "vendas.services.finalizar_venda_nfce_service.finalizar_venda_e_emitir_nfce",
            fake_finalizar_venda_e_emitir_nfce,
        )

        from vendas.services.reconciliacao_nfce_service import (
            reconciliar_vendas_pagas_sem_nfce,
        )

        resultados = reconciliar_vendas_pagas_sem_nfce(limite=10)

        assert len(resultados) == 1
        res = resultados[0]
        assert res["venda_id"] == venda.id
        assert res["status"] == "erro"
        assert "Falha simulada" in res["erro"]
