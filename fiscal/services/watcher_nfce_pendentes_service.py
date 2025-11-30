"""
Watcher de reconciliação NFC-e

Responsável por:
  - Reemitir notas pendentes
  - Detectar notas autorizadas na SEFAZ mas não salvas
  - Evitar duplicidade de emissão (idempotência forte)
"""

from django.db import transaction
from django.apps import apps


import logging

from fiscal.services.consultar_nfce_service import consultar_nfce_na_sefaz
from fiscal.services.nfce_venda_service import emitir_nfce_para_venda
logger = logging.getLogger(__name__)


def reconciliar_notas_pendentes(*, limite=50, sefaz_client=None):
    """
    Busca vendas pagas mas **sem nota fiscal** ou com nota **pendente**,
    e tenta regularizar/emitir novamente.

    Seguro para ser executado:
      - Periodicamente (cron)
      - No startup do worker
      - Após restart do PDV
    """

    Venda = apps.get_model("vendas", "Venda")
    NfceDocumento = apps.get_model("fiscal", "NfceDocumento")
    NfceStatus = apps.get_model("fiscal", "NfceStatus")  # se existir no seu projeto

    # 1) Vendas PAGO → sem nfce_documento
    vendas_sem_doc = (
        Venda.objects.filter(
            status="PAGAMENTO_CONFIRMADO",
            nfce_documento__isnull=True,
        )
        .select_for_update(skip_locked=True)
        .order_by("id")[:limite]
    )

    # 2) Vendas com doc pendente/erro
    vendas_doc_pendente = (
        Venda.objects.filter(
            nfce_documento__status__in=[
                "pendente_transmissao",
                "erro_tecnico",
                "timeout",
                "rejeitada",
            ]
        )
        .select_for_update(skip_locked=True)
        .order_by("id")[:limite]
    )

    todas = list(vendas_sem_doc) + list(vendas_doc_pendente)

    resultados = []

    for venda in todas:
        try:
            with transaction.atomic():
                resultado = _processar_venda_pendente(
                    venda=venda,
                    sefaz_client=sefaz_client,
                )
                resultados.append(resultado)
        except Exception as e:
            logger.exception(
                "nfce_watcher_erro",
                extra={
                    "event": "nfce_watcher_erro",
                    "venda_id": str(venda.id),
                    "tenant_id": venda.tenant_id,
                    "erro": str(e),
                },
            )
            resultados.append({"venda": venda.id, "erro": str(e)})

    return resultados


def _processar_venda_pendente(*, venda, sefaz_client):
    """
    Regras:
      - Se já existe chave de acesso → consultar SEFAZ
      - Se autorizada na SEFAZ, sincronizar documento local
      - Se não autorizada, reemitir com mesmo payload/hash
    """

    NfceDocumento = apps.get_model("fiscal", "NfceDocumento")

    doc = getattr(venda, "nfce_documento", None)

    if doc and doc.chave_acesso:
        # Nota pode ter sido autorizada, mas sistema não salvou o resultado
        consulta = consultar_nfce_na_sefaz(
            chave_acesso=doc.chave_acesso,
            sefaz_client=sefaz_client,
            tenant_id=venda.tenant_id,
        )

        if consulta.autorizada:
            # Sincronizar documento localmente
            doc.status = "autorizada"
            doc.protocolo = consulta.protocolo
            doc.raw_sefaz_response = consulta.raw
            doc.save()

            logger.info(
                "nfce_watcher_recuperou_autorizada",
                extra={
                    "event": "nfce_watcher_recuperou_autorizada",
                    "venda_id": str(venda.id),
                    "tenant_id": venda.tenant_id,
                    "chave_acesso": doc.chave_acesso,
                },
            )

            return {"venda": venda.id, "status": "recuperada"}

    # Caso contrário → reemitir usando payload/hash já persistidos
    novo_doc = emitir_nfce_para_venda(
        venda=venda,
        operador=venda.operador,
        request_id="WATCHER",
        sefaz_client=sefaz_client,
        modo_watcher=True,  # para logs/auditoria
    )

    return {
        "venda": venda.id,
        "status": "reenviada",
        "doc_id": novo_doc.id,
    }
