# fiscal/services/reenviar_nfce_service.py

from __future__ import annotations

import logging
from dataclasses import dataclass, asdict
from typing import Optional, List, Any
from uuid import UUID

from django.core.exceptions import ValidationError
from django.core.mail import EmailMessage

from fiscal.services.nfce_reimpressao_service import reimprimir_nfce
from vendas.models.venda_models import Venda
from usuario.models.usuario_models import User

# Importa o service da Etapa 1 (reimpressão de NFC-e)


logger = logging.getLogger(__name__)


@dataclass
class ReenvioNfceResult:
    """
    Resultado do reenvio de NFC-e (canal e-mail / WhatsApp).

    - Não se preocupa com como a DANFE foi obtida (reimpressão cuida disso).
    - Apenas encapsula:
      * para quem foi enviado
      * qual URL foi usada
      * eventual lista de erros de envio
    """

    venda_id: UUID
    nfce_id: UUID
    destinatario_email: Optional[str]
    destinatario_whatsapp: Optional[str]
    danfe_url: str
    erros: List[str]

    def as_dict(self) -> dict:
        return asdict(self)


def reenviar_nfce(
    *,
    venda: Venda,
    operador: User,
    destinatario_email: Optional[str] = None,
    destinatario_whatsapp: Optional[str] = None,
    request_id: Optional[UUID | str] = None,
    sefaz_client: Optional[Any] = None,
    whatsapp_client: Optional[Any] = None,
) -> ReenvioNfceResult:
    """
    Orquestra o REENVIO da NFC-e (DANFE) por e-mail e/ou WhatsApp.

    Regras atuais:
      - Obrigatório: venda.documento_fiscal_tipo == "NFCE".
      - Pelo menos um canal deve ser informado (e-mail ou WhatsApp).
      - A obtenção da DANFE é delegada ao service de reimpressão:
        reimprimir_nfce(...), que retorna URL/PDF.
      - Nesta etapa, só vamos efetivamente enviar por E-MAIL.
        O canal WhatsApp fica preparado, mas ainda não configurado.
    """

    if venda.documento_fiscal_tipo != "NFCE":
        raise ValidationError("Venda não está vinculada a NFC-e para reenvio.")

    if not destinatario_email and not destinatario_whatsapp:
        raise ValidationError(
            "Pelo menos um canal (email ou whatsapp) deve ser informado."
        )

    logger.info(
        "Iniciando reenvio de NFC-e. venda_id=%s operador_id=%s request_id=%s",
        venda.id,
        operador.id,
        request_id,
    )

    # 1) Obter DANFE via service de reimpressão (Etapa 1)
    try:
        reimp_result = reimprimir_nfce(
            venda=venda,
            operador=operador,
            request_id=request_id,
            sefaz_client=sefaz_client,
        )
    except ValidationError:
        # Erro de negócio (ex.: NFC-e não encontrada, não autorizada, etc.)
        logger.exception("Falha na reimpressão da NFC-e para reenvio.")
        raise
    except Exception as exc:
        logger.exception("Erro inesperado ao reimprimir NFC-e.")
        raise ValidationError(f"Falha ao preparar DANFE para reenvio: {exc}")

    danfe_url = getattr(reimp_result, "danfe_url", None)
    pdf_base64 = getattr(reimp_result, "pdf_base64", None)
    nfce_id = getattr(reimp_result, "nfce_id", None)

    if not danfe_url:
        raise ValidationError("Service de reimpressão não retornou uma URL de DANFE.")

    erros: List[str] = []

    # 2) Envio por E-MAIL
    if destinatario_email:
        try:
            msg = EmailMessage(
                subject="DANFE da sua compra",
                body=f"Sua DANFE está disponível no link abaixo:\n\n{danfe_url}",
                to=[destinatario_email],
            )

            if pdf_base64:
                import base64

                pdf_bytes = base64.b64decode(pdf_base64)
                msg.attach("danfe.pdf", pdf_bytes, "application/pdf")

            msg.send()
            logger.info(
                "DANFE enviada por e-mail com sucesso. venda_id=%s email=%s",
                venda.id,
                destinatario_email,
            )
        except Exception as exc:
            logger.exception("Falha ao enviar DANFE por e-mail.")
            erros.append(f"Erro no envio por e-mail: {exc}")

    # 3) Envio por WHATSAPP (ainda não implementado de fato)
    if destinatario_whatsapp:
        if whatsapp_client is None:
            # Nesta etapa não vamos falhar o fluxo por causa do WhatsApp.
            logger.warning(
                "Destino WhatsApp informado, mas whatsapp_client não configurado."
            )
            erros.append("Envio por WhatsApp não configurado.")
        else:
            try:
                whatsapp_client.send_message(
                    telefone=destinatario_whatsapp,
                    texto=f"Sua DANFE está disponível:\n{danfe_url}",
                    pdf_base64=pdf_base64,
                )
            except Exception as exc:
                logger.exception("Falha ao enviar DANFE por WhatsApp.")
                erros.append(f"Erro no envio por WhatsApp: {exc}")

    result = ReenvioNfceResult(
        venda_id=venda.id,
        nfce_id=nfce_id,
        destinatario_email=destinatario_email,
        destinatario_whatsapp=destinatario_whatsapp,
        danfe_url=danfe_url,
        erros=erros,
    )

    logger.info(
        "ReenvioNfceResult gerado. venda_id=%s result=%s",
        venda.id,
        result.as_dict(),
    )

    return result
