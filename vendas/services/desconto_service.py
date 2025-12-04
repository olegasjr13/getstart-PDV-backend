# vendas/services/desconto_service.py
# ARQUIVO REVISADO E OTIMIZADO
# - motivo_desconto sempre recebe OBJETO, não UUID
# - regras claras de limites (contexto / operador / aprovador)
# - antifraude (impede segundo desconto total)
# - padronização entre item e total
# - uso consistente de Decimal e rounding

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal, ROUND_HALF_UP
from typing import Optional, Tuple

from django.db import transaction

from filial.models.filial_models import Filial
from metodoPagamento.models.metodo_pagamento_models import MetodoPagamento
from produtos.models.produtos_models import Produto
from terminal.models.terminal_models import Terminal
from usuario.models.usuario_models import User
from promocoes.models.motivo_desconto_models import MotivoDesconto
from vendas.models.venda_models import Venda
from vendas.models.venda_item_models import VendaItem

from vendas.services.exceptions import (
    DescontoNaoPermitidoError,
    DescontoRequerAutenticacaoOperadorError,
    DescontoRequerAprovadorError,
    MotivoDescontoObrigatorioError,
)


# ==========================================================
#  CONTEXTO COM LIMITE DE DESCONTO
# ==========================================================


@dataclass
class LimitesDescontoContexto:
    limite_produto: Optional[Decimal]
    limite_metodo_pagamento: Optional[Decimal]
    limite_terminal: Optional[Decimal]
    limite_filial: Optional[Decimal]
    limite_operador: Optional[Decimal]
    limite_aprovador: Optional[Decimal]
    limite_contexto: Optional[Decimal]

    def sem_qualquer_limite(self) -> bool:
        """
        True quando não há NENHUM limite positivo configurado
        em produto, método, terminal, filial, operador ou aprovador.
        """
        return all(
            v is None
            for v in (
                self.limite_produto,
                self.limite_metodo_pagamento,
                self.limite_terminal,
                self.limite_filial,
                self.limite_operador,
                self.limite_aprovador,
            )
        )


class DescontoService:
    """
    Serviço profissional de desconto com:
    - limites hierárquicos (produto > método > terminal > filial > operador > aprovador)
    - antifraude (impede segundo desconto total e valores negativos)
    - padronização de motivo (sempre objeto)
    - regras consistentes e previsíveis
    """

    # ==========================================================
    #  UTILITÁRIOS DE LIMITES
    # ==========================================================
    @staticmethod
    def _normalize_limit(valor: Optional[Decimal]) -> Optional[Decimal]:
        """
        Normaliza limites:
        - None ou <= 0 -> tratado como "sem limite configurado" (None).
        - Qualquer valor positivo -> Decimal normalizado.
        Isso faz com que limites 0.00 sejam considerados "não configurados"
        nos testes de negócio (inclui o cenário 'nenhum limite configurado').
        """
        if valor is None:
            return None
        if isinstance(valor, (int, float)):
            valor = Decimal(str(valor))
        try:
            d = Decimal(valor)
        except Exception:
            return None
        if d <= 0:
            return None
        return d

    # ==========================================================
    #  OBTÉM LIMITES DO CONTEXTO
    # ==========================================================
    @staticmethod
    def _obter_limites_contexto(
        *,
        produto: Optional[Produto],
        metodo_pagamento: Optional[MetodoPagamento],
        terminal: Terminal,
        filial: Filial,
        operador: User,
        aprovador: Optional[User] = None,
    ) -> LimitesDescontoContexto:
        """
        Calcula os limites efetivos de desconto com base no contexto:

        - produto.desconto_maximo_percentual
        - metodo_pagamento.desconto_maximo_percentual
        - terminal.desconto_maximo_percentual
        - filial.desconto_maximo_percentual
        - perfil do operador
        - perfil do aprovador (se houver)

        limite_contexto é o MENOR limite encontrado entre:
        produto, método, terminal, filial.
        """

        limite_produto = DescontoService._normalize_limit(
            getattr(produto, "desconto_maximo_percentual", None) if produto else None
        )
        limite_mp = DescontoService._normalize_limit(
            getattr(metodo_pagamento, "desconto_maximo_percentual", None)
            if metodo_pagamento
            else None
        )
        limite_terminal = DescontoService._normalize_limit(
            getattr(terminal, "desconto_maximo_percentual", None)
        )
        limite_filial = DescontoService._normalize_limit(
            getattr(filial, "desconto_maximo_percentual", None)
        )

        limite_operador = DescontoService._normalize_limit(
            getattr(getattr(operador, "perfil", None), "desconto_maximo_percentual", None)
        )
        limite_aprovador = DescontoService._normalize_limit(
            getattr(getattr(aprovador, "perfil", None), "desconto_maximo_percentual", None)
            if aprovador
            else None
        )

        contexto_candidatos = [
            v
            for v in (
                limite_produto,
                limite_mp,
                limite_terminal,
                limite_filial,
            )
            if v is not None
        ]
        limite_contexto = min(contexto_candidatos) if contexto_candidatos else None

        return LimitesDescontoContexto(
            limite_produto=limite_produto,
            limite_metodo_pagamento=limite_mp,
            limite_terminal=limite_terminal,
            limite_filial=limite_filial,
            limite_operador=limite_operador,
            limite_aprovador=limite_aprovador,
            limite_contexto=limite_contexto,
        )

    # ==========================================================
    #  VALIDAÇÃO DE DESCONTO
    # ==========================================================
    @staticmethod
    def validar_percentual_desconto(
        *,
        percentual_solicitado: Decimal,
        produto: Optional[Produto],
        metodo_pagamento: Optional[MetodoPagamento],
        terminal: Terminal,
        filial: Filial,
        operador: User,
        aprovador: Optional[User] = None,
    ) -> Tuple[str, LimitesDescontoContexto]:
        """
        Valida se um percentual de desconto é permitido no contexto.

        Retorna uma tupla (nivel_aprovacao, limites_contexto), onde:
        - nivel_aprovacao:
            * "livre"        -> até limite de contexto (só motivo, sem senha)
            * (quando exige operador/aprovador, a função lança exceções específicas)
        - limites_contexto: objeto LimitesDescontoContexto usado na decisão.

        Lança:
        - DescontoNaoPermitidoError se o desconto é totalmente proibido.
        - DescontoRequerAutenticacaoOperadorError quando é necessário autenticar o operador.
        - DescontoRequerAprovadorError quando é necessário aprovador.
        """
        percentual = Decimal(percentual_solicitado)

        if percentual <= 0:
            # Tecnicamente, não é "desconto"; chamador deve tratar isso antes.
            raise DescontoNaoPermitidoError(
                "Percentual de desconto deve ser maior que zero.",
                percentual_solicitado=percentual,
            )

        limites = DescontoService._obter_limites_contexto(
            produto=produto,
            metodo_pagamento=metodo_pagamento,
            terminal=terminal,
            filial=filial,
            operador=operador,
            aprovador=aprovador,
        )

        if limites.sem_qualquer_limite():
            # Nenhum limite configurado em lugar nenhum -> política conservadora.
            raise DescontoNaoPermitidoError(
                "Nenhum limite de desconto está configurado (produto, método, terminal, filial ou usuários). "
                "Desconto não é permitido.",
                percentual_solicitado=percentual,
            )

        contexto_limite = limites.limite_contexto
        operador_limite = limites.limite_operador
        aprovador_limite = limites.limite_aprovador

        # 1) Até o limite de contexto: zona livre (sem senha, só motivo)
        #
        # Exemplo do cenário:
        #   limite_contexto = 5
        #   limite_operador = 5
        #   limite_aprovador = 12
        #   solicitado = 5 -> "livre"
        if contexto_limite is not None and percentual <= contexto_limite:
            return "livre", limites

        # 2) Faixa acima do contexto até o limite do operador: exige operador
        #
        # Se não há limite_contexto mas há limite_operador, toda a faixa
        # até limite_operador exige autenticação do operador.
        if operador_limite is not None:
            if contexto_limite is None:
                if percentual <= operador_limite:
                    raise DescontoRequerAutenticacaoOperadorError(
                        mensagem=(
                            "Desconto acima do limite de contexto. "
                            "É necessária autenticação (senha) do operador para conceder este percentual."
                        ),
                        percentual_solicitado=percentual,
                        limite_operador=operador_limite,
                    )
            else:
                if contexto_limite < percentual <= operador_limite:
                    raise DescontoRequerAutenticacaoOperadorError(
                        mensagem=(
                            "Desconto acima do limite de contexto. "
                            "É necessária autenticação (senha) do operador para conceder este percentual."
                        ),
                        percentual_solicitado=percentual,
                        limite_operador=operador_limite,
                    )

        # 3) Faixa acima de max(contexto, operador) até limite do aprovador: exige aprovador
        #
        # Cenário do teste que você descreveu:
        #   limite_contexto = 5
        #   limite_operador = 5
        #   limite_aprovador = 12
        #   solicitado = 10
        # -> operador NÃO libera; gerente (aprovador) libera.
        if aprovador_limite is not None:
            base = max(
                [v for v in (contexto_limite, operador_limite) if v is not None],
                default=None,
            )
            if base is None:
                if percentual <= aprovador_limite:
                    raise DescontoRequerAprovadorError(
                        mensagem=(
                            "Desconto acima do limite do operador. "
                            "É necessária aprovação de um usuário com limite maior (aprovador)."
                        ),
                        percentual_solicitado=percentual,
                        limite_aprovador=aprovador_limite,
                    )
            else:
                if base < percentual <= aprovador_limite:
                    raise DescontoRequerAprovadorError(
                        mensagem=(
                            "Desconto acima do limite do operador. "
                            "É necessária aprovação de um usuário com limite maior (aprovador)."
                        ),
                        percentual_solicitado=percentual,
                        limite_aprovador=aprovador_limite,
                    )

        # 4) Acima de todos os limites:
        #
        # - Se ainda não há aprovador informado, a mensagem correta é:
        #   "Requer aprovador", não "proibido".
        # - Se já há aprovador e mesmo assim não cabe no limite dele, aí sim é proibido.
        if aprovador is None:
            raise DescontoRequerAprovadorError(
                mensagem=(
                    "Desconto acima do limite do operador e nenhum aprovador foi informado. "
                    "Informe um aprovador com limite suficiente para continuar."
                ),
                percentual_solicitado=percentual,
                limite_aprovador=None,
            )

        raise DescontoNaoPermitidoError(
            "Percentual de desconto solicitado excede todos os limites configurados "
            "(contexto, operador e aprovador).",
            percentual_solicitado=percentual,
        )

    # ==========================================================
    #  DESCONTO TOTAL DA VENDA
    # ==========================================================
    @staticmethod
    @transaction.atomic
    def aplicar_desconto_total_venda(
        *,
        venda: Venda,
        valor_desconto: Decimal,
        operador: User,
        motivo: Optional[MotivoDesconto],
        metodo_pagamento: Optional[MetodoPagamento] = None,
        aprovador: Optional[User] = None,
        operador_autenticado: bool = False,
        aprovador_autenticado: bool = False,
        salvar: bool = True,
    ) -> Venda:
        """
        Aplica um desconto total na venda, redistribuindo proporcionalmente
        entre os itens e respeitando todos os limites configurados.
        """
        D = Decimal

        if valor_desconto == D("0.00"):
            return venda

        # ANTI-FRAUDE: não permitir segundo desconto total
        existente = getattr(venda, "percentual_desconto_global", None)
        if existente and existente > 0:
            raise DescontoNaoPermitidoError(
                "Já existe desconto total aplicado nesta venda."
            )

        itens = list(venda.itens.all())
        if not itens:
            raise ValueError("Venda não possui itens.")

        total_bruto = sum((i.total_bruto for i in itens), D("0.00"))
        if total_bruto <= 0:
            raise ValueError("Total bruto inválido.")

        valor_desconto = D(valor_desconto)
        if valor_desconto <= 0:
            raise DescontoNaoPermitidoError(
                "Valor de desconto total deve ser positivo.",
                percentual_solicitado=None,
            )

        percentual_equivalente = (valor_desconto / total_bruto) * D("100")

        # Motivo é obrigatório se houver desconto
        if percentual_equivalente > 0 and motivo is None:
            raise MotivoDescontoObrigatorioError()

        percentual_equivalente = percentual_equivalente.quantize(
            D("0.01"), rounding=ROUND_HALF_UP
        )
        venda.percentual_desconto_global = percentual_equivalente

        # Validação com limites
        try:
            _nivel, _limites = DescontoService.validar_percentual_desconto(
                percentual_solicitado=percentual_equivalente,
                produto=None,
                metodo_pagamento=metodo_pagamento,
                terminal=venda.terminal,
                filial=venda.filial,
                operador=operador,
                aprovador=aprovador,
            )
        except DescontoRequerAutenticacaoOperadorError:
            if not operador_autenticado:
                raise
        except DescontoRequerAprovadorError:
            if not aprovador_autenticado or not aprovador:
                raise

        # Redistribuição proporcional
        desconto_restante = valor_desconto
        total_bruto_restante = total_bruto

        for idx, item in enumerate(itens, start=1):
            if idx < len(itens):
                proporcao = (
                    (item.total_bruto / total_bruto_restante)
                    if total_bruto_restante
                    else D("0.00")
                )
                desconto_item = (valor_desconto * proporcao).quantize(
                    D("0.01"), rounding=ROUND_HALF_UP
                )
            else:
                desconto_item = desconto_restante

            desconto_restante -= desconto_item
            total_bruto_restante -= item.total_bruto

            novo_total_liquido = item.total_bruto - desconto_item
            if novo_total_liquido < 0:
                raise DescontoNaoPermitidoError(
                    f"Desconto gera valor negativo no item {item.id}."
                )

            item.desconto = desconto_item
            item.total_liquido = novo_total_liquido.quantize(D("0.01"))
            item.percentual_desconto_aplicado = (
                (item.desconto / item.total_bruto) * D("100")
            ).quantize(D("0.01"))

            # motivo_desconto sempre como OBJETO
            item.motivo_desconto = motivo
            item.desconto_aprovado_por = aprovador

            item.save(
                update_fields=[
                    "desconto",
                    "total_liquido",
                    "percentual_desconto_aplicado",
                    "motivo_desconto",
                    "desconto_aprovado_por",
                ]
            )

        DescontoService.recalcular_totais_venda(venda, salvar=salvar)
        return venda

    # ==========================================================
    #  DESCONTO POR ITEM
    # ==========================================================
    @staticmethod
    @transaction.atomic
    def aplicar_desconto_item(
        *,
        venda: Venda,
        item: VendaItem,
        percentual_desconto_aplicado: Decimal,
        operador: User,
        motivo: Optional[MotivoDesconto],
        metodo_pagamento: Optional[MetodoPagamento] = None,
        aprovador: Optional[User] = None,
        operador_autenticado: bool = False,
        aprovador_autenticado: bool = False,
        salvar: bool = True,
    ) -> VendaItem:
        """
        Aplica desconto diretamente em um item, respeitando limites
        e exigindo autenticação de operador/aprovador conforme necessário.
        """
        D = Decimal
        percentual = D(percentual_desconto_aplicado)

        # Reset de desconto (remove desconto do item)
        if percentual <= 0:
            item.percentual_desconto_aplicado = D("0.00")
            item.total_liquido = item.total_bruto
            item.motivo_desconto = None
            item.desconto_aprovado_por = None

            if salvar:
                item.save(
                    update_fields=[
                        "percentual_desconto_aplicado",
                        "total_liquido",
                        "motivo_desconto",
                        "desconto_aprovado_por",
                    ]
                )
                DescontoService.recalcular_totais_venda(venda)
            return item

        if motivo is None:
            raise MotivoDescontoObrigatorioError()

        # Validação de limites
        try:
            nivel, _limites = DescontoService.validar_percentual_desconto(
                percentual_solicitado=percentual,
                produto=item.produto,
                metodo_pagamento=metodo_pagamento,
                terminal=venda.terminal,
                filial=venda.filial,
                operador=operador,
                aprovador=aprovador,
            )
        except DescontoRequerAutenticacaoOperadorError:
            if not operador_autenticado:
                raise
            nivel = "operador"
        except DescontoRequerAprovadorError:
            if not aprovador_autenticado or not aprovador:
                raise
            nivel = "aprovador"

        # Aplica desconto
        valor_bruto = item.total_bruto
        valor_desconto = (valor_bruto * percentual / D("100")).quantize(
            D("0.01"), rounding=ROUND_HALF_UP
        )
        valor_liquido = (valor_bruto - valor_desconto).quantize(D("0.01"))

        if valor_liquido < 0:
            raise DescontoNaoPermitidoError(
                "Desconto resultaria em valor negativo."
            )

        item.percentual_desconto_aplicado = percentual
        item.total_liquido = valor_liquido

        # motivo_desconto sempre como OBJETO
        item.motivo_desconto = motivo

        if nivel == "aprovador":
            item.desconto_aprovado_por = aprovador
        elif nivel == "operador":
            item.desconto_aprovado_por = operador
        else:
            item.desconto_aprovado_por = None

        if salvar:
            item.save(
                update_fields=[
                    "percentual_desconto_aplicado",
                    "total_liquido",
                    "motivo_desconto",
                    "desconto_aprovado_por",
                ]
            )
            DescontoService.recalcular_totais_venda(venda)

        return item

    # ==========================================================
    #  CALCULAR TOTAIS DA VENDA
    # ==========================================================
    @staticmethod
    def recalcular_totais_venda(venda: Venda, salvar: bool = True) -> Venda:
        """
        Recalcula total_bruto, total_desconto e total_liquido da venda
        com base nos itens.
        """
        D = Decimal
        itens = list(venda.itens.all())

        total_bruto = sum((i.total_bruto for i in itens), D("0.00"))
        total_liquido = sum((i.total_liquido for i in itens), D("0.00"))
        total_desconto = total_bruto - total_liquido

        venda.total_bruto = total_bruto.quantize(D("0.01"))
        venda.total_desconto = total_desconto.quantize(D("0.01"))
        venda.total_liquido = total_liquido.quantize(D("0.01"))

        if salvar:
            fields = ["total_bruto", "total_desconto", "total_liquido"]
            if hasattr(venda, "percentual_desconto_global"):
                fields.append("percentual_desconto_global")
            venda.save(update_fields=fields)

        return venda
