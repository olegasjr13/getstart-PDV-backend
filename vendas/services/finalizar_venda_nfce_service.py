# vendas/services/finalizar_venda_nfce_service.py

from __future__ import annotations

from decimal import Decimal
import logging
from typing import Optional, Union
from uuid import UUID

from django.core.exceptions import ValidationError
from django.db import transaction

from impressao.models.impressao_models import TipoDocumentoImpressao
from impressao.services.cupom_service import solicitar_impressao_cupom_venda
from vendas.models.venda_models import Venda, VendaStatus
from usuario.models.usuario_models import User
from vendas.services.venda_state_machine import VendaStateMachine  # NOVO IMPORT

logger = logging.getLogger(__name__)


def finalizar_venda_e_emitir_nfce(
    *,
    venda: Venda,
    operador: Optional[User] = None,
    request_id: Optional[Union[str, UUID]] = None,
    sefaz_client=None,
):
    """
    Orquestra o fluxo:

    - Garante que a venda está em estado válido para emissão de NFC-e.
    - Trata idempotência: se a venda já estiver FINALIZADA, não chama fiscal novamente.
    - Atualiza status da venda para AGUARDANDO_EMISSAO_FISCAL.
    - Chama o fluxo fiscal (emitir_nfce_para_venda).
    - Ajusta status final da venda: FINALIZADA ou ERRO_FISCAL.
    - Propaga o objeto retornado pelo fluxo fiscal (nfce_doc / result).

    Em caso de erro inesperado (ex.: timeout, infra):
    - Marca venda como ERRO_FISCAL com mensagem genérica.
    - Faz commit dessas alterações.
    - Propaga a exceção para o chamador.

    Observação:
    - NÃO depende de FK venda ↔ NfceDocumento.
    - Idempotência é feita exclusivamente pelo status da venda.
    """

    from fiscal.services.nfce_venda_service import emitir_nfce_para_venda

    logger.info(
        "Iniciando orquestração de emissão NFC-e para venda. "
        "venda_id=%s status_atual=%s documento_fiscal_tipo=%s request_id=%s",
        venda.id,
        venda.status,
        getattr(venda, "documento_fiscal_tipo", None),
        request_id,
    )

    # Idempotência antes de qualquer coisa: se já FINALIZADA, não faz nada
    venda_db = Venda.objects.select_related("filial", "terminal").get(pk=venda.pk)
    if venda_db.status == VendaStatus.FINALIZADA:
        logger.info(
            "Venda já está FINALIZADA. Tratando chamada como idempotente. "
            "venda_id=%s request_id=%s",
            venda_db.id,
            request_id,
        )
        return None

    # Valida status e tipo fiscal ANTES de entrar em transação
    if venda_db.status not in {
        VendaStatus.PAGAMENTO_CONFIRMADO,
        VendaStatus.AGUARDANDO_EMISSAO_FISCAL,
    }:
        raise ValidationError(
            f"Venda não está em status válido para emissão de NFC-e. "
            f"Status atual: {venda_db.status}"
        )

    if getattr(venda_db, "documento_fiscal_tipo", None) != "NFCE":
        raise ValidationError(
            "Somente vendas configuradas para documento_fiscal_tipo = 'NFCE' "
            "podem ser processadas neste fluxo."
        )

    nfce_doc = None
    erro_interno: Optional[Exception] = None

    # ------------------------------------------------------------------
    # Bloco transacional: garante consistência de concorrência
    # ------------------------------------------------------------------
    with transaction.atomic():
        # Recarrega sob lock
        venda_db = (
            Venda.objects.select_for_update()
            .select_related("filial", "terminal")
            .get(pk=venda.pk)
        )

        # Não permitir emissão se a venda ainda tiver saldo em aberto.
        saldo_a_pagar = getattr(venda_db, "saldo_a_pagar", None)
        if saldo_a_pagar is None:
            # fallback defensivo se for propriedade calculada
            total_liquido = getattr(venda_db, "total_liquido", Decimal("0.00"))
            total_pago = getattr(venda_db, "total_pago", Decimal("0.00"))
            saldo_a_pagar = total_liquido - total_pago

        if saldo_a_pagar > 0:
            raise ValidationError(
                "Venda com saldo em aberto não pode emitir NFC-e. "
                f"Saldo pendente: {saldo_a_pagar}"
            )

        # ------------------------------------------------------------------
        # Valida flags do terminal: CPF, identificação e vendedor obrigatórios
        # ------------------------------------------------------------------
        terminal = venda_db.terminal

        # CPF obrigatório
        if getattr(terminal, "solicita_cpf_cliente", False):
            if not getattr(venda_db, "cpf_na_nota", None):
                logger.info(
                    "Bloqueando emissão NFC-e: terminal exige CPF do cliente. "
                    "venda_id=%s terminal_id=%s",
                    venda_db.id,
                    terminal.id,
                )
                raise ValidationError(
                    "CPF do cliente é obrigatório para emissão fiscal neste terminal."
                )

        # Identificação do cliente obrigatória
        if getattr(terminal, "solicita_identificacao_cliente", False):
            if not getattr(venda_db, "identificacao_cliente", None):
                logger.info(
                    "Bloqueando emissão NFC-e: terminal exige identificação do cliente. "
                    "venda_id=%s terminal_id=%s",
                    venda_db.id,
                    terminal.id,
                )
                raise ValidationError(
                    "Identificação do cliente é obrigatória para emissão fiscal "
                    "neste terminal."
                )

        # Vendedor obrigatório
        if getattr(terminal, "solicita_vendedor", False):
            if getattr(venda_db, "vendedor_id", None) is None:
                logger.info(
                    "Bloqueando emissão NFC-e: terminal exige vendedor. "
                    "venda_id=%s terminal_id=%s",
                    venda_db.id,
                    terminal.id,
                )
                raise ValidationError(
                    "Vendedor é obrigatório para emissão fiscal neste terminal."
                )

        # Re-checa idempotência dentro do lock
        if venda_db.status == VendaStatus.FINALIZADA:
            logger.info(
                "Venda já está FINALIZADA (dentro do lock). "
                "Tratando chamada como idempotente. venda_id=%s request_id=%s",
                venda_db.id,
                request_id,
            )
            return None

        status_original = venda_db.status

        # Atualiza para AGUARDANDO_EMISSAO_FISCAL via state machine (sem salvar ainda)
        VendaStateMachine.para_aguardando_emissao_fiscal(
            venda_db,
            motivo="Preparando emissão NFC-e.",
            save=False,
        )

        # Zera campos de erro fiscal (se existirem)
        if hasattr(venda_db, "codigo_erro_fiscal"):
            venda_db.codigo_erro_fiscal = None
        if hasattr(venda_db, "mensagem_erro_fiscal"):
            venda_db.mensagem_erro_fiscal = None

        campos_update = ["status"]
        if hasattr(venda_db, "codigo_erro_fiscal"):
            campos_update.append("codigo_erro_fiscal")
        if hasattr(venda_db, "mensagem_erro_fiscal"):
            campos_update.append("mensagem_erro_fiscal")

        venda_db.save(update_fields=campos_update)

        logger.info(
            "Status da venda atualizado para AGUARDANDO_EMISSAO_FISCAL. "
            "venda_id=%s status_anterior=%s request_id=%s",
            venda_db.id,
            status_original,
            request_id,
        )

        # -----------------------------
        # Chama fluxo fiscal
        # -----------------------------
        try:
            nfce_doc = emitir_nfce_para_venda(
                venda=venda_db,
                operador=operador,
                sefaz_client=sefaz_client,
                request_id=str(request_id) if request_id is not None else None,
            )
        except Exception as exc:
            # Marca erro fiscal e salva, mas NÃO re-raise aqui dentro
            logger.exception(
                "Falha inesperada ao emitir NFC-e para venda_id=%s request_id=%s: %s",
                venda_db.id,
                request_id,
                exc,
            )

            # Via state machine (sem salvar aqui)
            VendaStateMachine.para_erro_fiscal(
                venda_db,
                motivo="Falha interna ao emitir NFC-e.",
                save=False,
            )
            if hasattr(venda_db, "mensagem_erro_fiscal"):
                venda_db.mensagem_erro_fiscal = (
                    "Falha interna ao emitir NFC-e. Ver logs."
                )

            campos_update = ["status"]
            if hasattr(venda_db, "mensagem_erro_fiscal"):
                campos_update.append("mensagem_erro_fiscal")

            venda_db.save(update_fields=campos_update)

            erro_interno = exc
        else:
            # Sucesso na chamada fiscal -> decide status com base no retorno
            status_nfce_raw = getattr(nfce_doc, "status", None)
            status_nfce = (status_nfce_raw or "").upper()

            codigo_erro = getattr(nfce_doc, "codigo_erro", None)
            mensagem_erro = getattr(nfce_doc, "mensagem_erro", None)

            if status_nfce in {"AUTORIZADA", "AUT"}:
                venda_db.status = VendaStatus.FINALIZADA
                if hasattr(venda_db, "codigo_erro_fiscal"):
                    venda_db.codigo_erro_fiscal = None
                if hasattr(venda_db, "mensagem_erro_fiscal"):
                    venda_db.mensagem_erro_fiscal = None
            else:
                venda_db.status = VendaStatus.ERRO_FISCAL
                if hasattr(venda_db, "codigo_erro_fiscal"):
                    venda_db.codigo_erro_fiscal = codigo_erro
                if hasattr(venda_db, "mensagem_erro_fiscal"):
                    venda_db.mensagem_erro_fiscal = mensagem_erro

            campos_update = ["status"]
            if hasattr(venda_db, "codigo_erro_fiscal"):
                campos_update.append("codigo_erro_fiscal")
            if hasattr(venda_db, "mensagem_erro_fiscal"):
                campos_update.append("mensagem_erro_fiscal")

            venda_db.save(update_fields=campos_update)

            logger.info(
                "Finalização de venda após emissão NFC-e. venda_id=%s status_venda=%s "
                "status_nfce=%s codigo_erro=%s mensagem_erro=%s request_id=%s",
                venda_db.id,
                venda_db.status,
                status_nfce,
                codigo_erro,
                mensagem_erro,
                request_id,
            )

    # ------------------------------------------------------------------
    # Fora do atomic: se houve erro interno, propaga a exceção
    # (as alterações já foram commitadas).
    # ------------------------------------------------------------------
    if erro_interno is not None:
        raise erro_interno

    # ------------------------------------------------------------------
    # Se a venda foi FINALIZADA (NFC-e AUTORIZADA), registra pedido de
    # impressão de cupom de venda de forma idempotente.
    # ------------------------------------------------------------------
    try:
        if (
            nfce_doc is not None
            and venda_db.status == VendaStatus.FINALIZADA
            and getattr(venda_db, "documento_fiscal_tipo", None) == "NFCE"
        ):
            solicitar_impressao_cupom_venda(
                venda=venda_db,
                nfce=nfce_doc,
                tipo_documento=TipoDocumentoImpressao.CUPOM_FISCAL,
                via=1,
                reimpressao=False,
                request_id=str(request_id) if request_id is not None else None,
            )
    except Exception:
        # Não podemos deixar a impressão derrubar o fluxo fiscal;
        # apenas logamos o erro. Auditoria posterior verá o problema.
        logger.exception(
            "Falha ao registrar pedido de impressão de cupom de venda. "
            "venda_id=%s request_id=%s",
            venda_db.id,
            request_id,
        )

    return nfce_doc
