# tests/fiscal/payloads/test_nfce_payload_builder.py

import logging
from decimal import Decimal

import pytest

from fiscal.services.nfce_payload_builder import NfcePayloadBuilder

logger = logging.getLogger(__name__)


# -------------------------------------------------------------------
# Fakes simples para montar um cenário de Venda em memória
# -------------------------------------------------------------------


class FakeUF:
    def __init__(self, sigla: str, codigo_ibge: str):
        self.sigla = sigla
        self.codigo_ibge = codigo_ibge


class FakeMunicipio:
    def __init__(self, nome: str, codigo_ibge: str, uf: FakeUF):
        self.nome = nome
        self.codigo_ibge = codigo_ibge
        self.uf = uf


class FakeEndereco:
    def __init__(self, municipio: FakeMunicipio, cep: str | None = None):
        self.municipio = municipio
        self.cep = cep or "01001000"

    @property
    def uf(self) -> str:
        return self.municipio.uf.sigla


class FakeFilial:
    def __init__(self, razao_social: str, cnpj: str, endereco: FakeEndereco):
        self.razao_social = razao_social
        self.nome_fantasia = razao_social
        self.cnpj = cnpj
        self.endereco = endereco
        self.inscricao_estadual = "123456789"
        # segue a semântica usada no emissao_service: "producao" vs "homolog"
        self.ambiente = "producao"


class FakeNCM:
    def __init__(self, codigo: str):
        self.codigo = codigo


class FakeUnidadeMedida:
    def __init__(self, sigla: str):
        self.sigla = sigla


class FakeProduto:
    def __init__(self):
        self.codigo_interno = "PROD-001"
        self.descricao = "PRODUTO TESTE"
        self.ncm = FakeNCM("12345678")
        self.unidade_comercial = FakeUnidadeMedida("UN")
        self.cfop_venda_dentro_estado = "5102"

        # Tributação básica
        self.origem_mercadoria = "0"
        self.cst_icms = "00"
        self.aliquota_icms = Decimal("18.00")
        self.cst_pis = "01"
        self.aliquota_pis = Decimal("1.65")
        self.cst_cofins = "01"
        self.aliquota_cofins = Decimal("7.60")


class FakeItem:
    def __init__(self, produto: FakeProduto, quantidade: Decimal, valor_unitario: Decimal):
        self.produto = produto
        self.quantidade = quantidade
        self.valor_unitario = valor_unitario
        self.valor_total = quantidade * valor_unitario


class FakeMetodoPagamento:
    def __init__(self, codigo_fiscal: str, descricao: str):
        self.codigo_fiscal = codigo_fiscal
        self.descricao = descricao


class FakePagamento:
    def __init__(
        self,
        metodo: FakeMetodoPagamento,
        valor_solicitado: Decimal,
        valor_confirmado: Decimal | None = None,
    ):
        self.metodo_pagamento = metodo
        self.valor_solicitado = valor_solicitado
        self.valor_confirmado = valor_confirmado


class _FakeManager:
    """
    Simula o comportamento mínimo de um Manager/QuerySet:
      - all() retorna o próprio manager
      - order_by(...) retorna a lista interna (já ordenada por inserção)

    Isso permite ao builder usar .all().order_by("id") sem precisar de Django.
    """

    def __init__(self, itens):
        self._itens = list(itens)

    def all(self):
        return self

    def order_by(self, *_args, **_kwargs):
        # para esses testes, não precisamos mudar a ordem: só devolvemos a lista
        return list(self._itens)


class FakeVenda:
    def __init__(self, filial: FakeFilial, cpf_na_nota: str | None = None):
        self.filial = filial
        self.cpf_na_nota = cpf_na_nota
        self.serie = 1
        self.numero = 123
        self._itens = []
        self._pagamentos = []

    @property
    def itens(self):
        return _FakeManager(self._itens)

    @property
    def pagamentos(self):
        return _FakeManager(self._pagamentos)

    def adicionar_item(self, item: FakeItem):
        self._itens.append(item)

    def adicionar_pagamento(self, pagamento: FakePagamento):
        self._pagamentos.append(pagamento)


def _criar_venda_fake(*, com_cpf: bool = True, com_cnpj: bool = False) -> FakeVenda:
    """
    Monta uma venda fake com:

      - filial (SP / São Paulo / CEP)
      - 1 item de produto com NCM / CFOP / tributação
      - 1 pagamento em dinheiro

    Permite alternar entre:
      - CPF em cpf_na_nota
      - CNPJ em cpf_na_nota
      - nenhum documento no destinatário
    """
    uf = FakeUF(sigla="SP", codigo_ibge="35")
    municipio = FakeMunicipio(nome="SAO PAULO", codigo_ibge="3550308", uf=uf)
    endereco = FakeEndereco(municipio=municipio, cep="01001000")
    filial = FakeFilial(razao_social="EMPRESA TESTE LTDA", cnpj="12345678000199", endereco=endereco)

    if com_cnpj:
        doc = "12.345.678/0001-90"
    elif com_cpf:
        doc = "123.456.789-09"
    else:
        doc = None

    venda = FakeVenda(filial=filial, cpf_na_nota=doc)

    produto = FakeProduto()
    item = FakeItem(produto=produto, quantidade=Decimal("2.000"), valor_unitario=Decimal("10.00"))
    venda.adicionar_item(item)

    metodo = FakeMetodoPagamento(codigo_fiscal="01", descricao="DINHEIRO")
    pagamento = FakePagamento(metodo=metodo, valor_solicitado=Decimal("20.00"))
    venda.adicionar_pagamento(pagamento)

    return venda


# -------------------------------------------------------------------
# TESTES
# -------------------------------------------------------------------


@pytest.mark.unit
def test_nfce_payload_builder_monta_estrutura_completa():
    """
    Garante que o builder monta a estrutura principal do payload NFC-e:

      - identificacao
      - emitente
      - destinatario
      - itens
      - pagamentos
      - tributos dentro de cada item
    """
    logger.debug("Iniciando test_nfce_payload_builder_monta_estrutura_completa")

    venda = _criar_venda_fake(com_cpf=True)
    builder = NfcePayloadBuilder(venda=venda)

    payload = builder.build()
    logger.debug("Payload gerado: %s", payload)

    # Estrutura raiz
    assert "identificacao" in payload
    assert "emitente" in payload
    assert "destinatario" in payload
    assert "itens" in payload
    assert "pagamentos" in payload

    ident = payload["identificacao"]
    assert ident["modelo"] == "65"
    assert ident["serie"] == 1
    assert ident["numero"] == 123
    # UF / município devem vir do endereço da filial
    assert ident["UF"] == "SP"
    assert ident["cUF"] == "35"
    assert ident["cMunFG"] == "3550308"

    emit = payload["emitente"]
    assert emit["CNPJ"] == "12345678000199"
    assert emit["xNome"] == "EMPRESA TESTE LTDA"
    assert emit["enderEmit"]["UF"] == "SP"
    assert emit["enderEmit"]["CEP"] == "01001000"

    itens = payload["itens"]
    assert len(itens) == 1
    item0 = itens[0]

    assert item0["codigo"] == "PROD-001"
    assert item0["descricao"] == "PRODUTO TESTE"
    assert item0["ncm"] == "12345678"
    assert item0["cfop"] == "5102"
    assert item0["unidade"] == "UN"
    # valores devem ser strings representando decimais
    assert Decimal(item0["quantidade"]) == Decimal("2.000")
    assert Decimal(item0["valor_unitario"]) == Decimal("10.00")
    assert Decimal(item0["valor_total"]) == Decimal("20.00")

    tributos = item0["tributos"]
    assert "icms" in tributos
    assert "pis" in tributos
    assert "cofins" in tributos

    assert tributos["icms"]["cst"] == "00"
    assert tributos["icms"]["pICMS"] == "18.00"
    assert tributos["pis"]["cst"] == "01"
    assert tributos["pis"]["pPIS"] == "1.65"
    assert tributos["cofins"]["cst"] == "01"
    assert tributos["cofins"]["pCOFINS"] == "7.60"

    pagamentos = payload["pagamentos"]
    assert len(pagamentos) == 1
    pg0 = pagamentos[0]
    assert pg0["codigo_fiscal"] == "01"
    assert pg0["descricao_metodo"] == "DINHEIRO"
    assert pg0["valor"] == "20.00"


@pytest.mark.unit
def test_nfce_payload_builder_destinatario_cpf_cnpj_ou_anonimo():
    """
    Garante o comportamento correto do bloco 'destinatario':

      - Quando cpf_na_nota é CPF, envia CPF sem máscara.
      - Quando cpf_na_nota é CNPJ, envia CNPJ sem máscara.
      - Quando cpf_na_nota é None, não envia CPF/CNPJ, apenas indIEDest=9.
    """
    logger.debug("Iniciando test_nfce_payload_builder_destinatario_cpf_cnpj_ou_anonimo")

    venda_cpf = _criar_venda_fake(com_cpf=True, com_cnpj=False)
    venda_cnpj = _criar_venda_fake(com_cpf=False, com_cnpj=True)
    venda_sem_doc = _criar_venda_fake(com_cpf=False, com_cnpj=False)

    payload_cpf = NfcePayloadBuilder(venda_cpf).build()
    dest_cpf = payload_cpf["destinatario"]
    logger.debug("Destinatário com CPF: %s", dest_cpf)

    assert dest_cpf["indIEDest"] == "9"
    assert dest_cpf.get("CPF") == "12345678909"
    assert "CNPJ" not in dest_cpf

    payload_cnpj = NfcePayloadBuilder(venda_cnpj).build()
    dest_cnpj = payload_cnpj["destinatario"]
    logger.debug("Destinatário com CNPJ: %s", dest_cnpj)

    assert dest_cnpj["indIEDest"] == "9"
    assert dest_cnpj.get("CNPJ") == "12345678000190"
    assert "CPF" not in dest_cnpj

    payload_sem = NfcePayloadBuilder(venda_sem_doc).build()
    dest_sem = payload_sem["destinatario"]
    logger.debug("Destinatário sem doc: %s", dest_sem)

    assert dest_sem["indIEDest"] == "9"
    assert "CPF" not in dest_sem
    assert "CNPJ" not in dest_sem


@pytest.mark.unit
def test_nfce_payload_builder_hash_deterministico():
    """
    Mesmo conteúdo de venda → mesmo payload → mesmo hash.
    Qualquer alteração relevante (ex.: quantidade) → payload diferente → hash diferente.
    """
    logger.debug("Iniciando test_nfce_payload_builder_hash_deterministico")

    venda1 = _criar_venda_fake(com_cpf=True)
    venda2 = _criar_venda_fake(com_cpf=True)

    builder1 = NfcePayloadBuilder(venda1)
    builder2 = NfcePayloadBuilder(venda2)

    payload1 = builder1.build()
    payload2 = builder2.build()

    hash1 = NfcePayloadBuilder.gerar_hash(payload1)
    hash2 = NfcePayloadBuilder.gerar_hash(payload2)

    logger.debug("Hash1: %s", hash1)
    logger.debug("Hash2: %s", hash2)

    assert payload1 == payload2
    assert hash1 == hash2

    # Altera quantidade/valor total de um item → payload muda → hash muda
    venda2._itens[0].quantidade = Decimal("3.000")
    venda2._itens[0].valor_total = Decimal("30.00")

    payload2_mod = builder2.build()
    hash2_mod = NfcePayloadBuilder.gerar_hash(payload2_mod)

    logger.debug("Payload original: %s", payload1)
    logger.debug("Payload modificado: %s", payload2_mod)
    logger.debug("Hash modificado: %s", hash2_mod)

    assert payload1 != payload2_mod
    assert hash1 != hash2_mod


@pytest.mark.unit
def test_nfce_payload_builder_suporta_variacao_de_ambiente():
    """
    Garante que o campo tpAmb é derivado corretamente a partir do ambiente da filial:

      - ambiente = "producao" → tpAmb = "1"
      - ambiente começando com "homolog" → tpAmb = "2"
    """
    logger.debug("Iniciando test_nfce_payload_builder_suporta_variacao_de_ambiente")

    # Venda em ambiente de produção
    venda_prod = _criar_venda_fake(com_cpf=True)
    venda_prod.filial.ambiente = "producao"

    payload_prod = NfcePayloadBuilder(venda_prod).build()
    ident_prod = payload_prod["identificacao"]
    logger.debug("Identificação produção: %s", ident_prod)
    assert ident_prod["tpAmb"] == "1"

    # Venda em ambiente de homologação
    venda_hom = _criar_venda_fake(com_cpf=True)
    venda_hom.filial.ambiente = "homologacao"

    payload_hom = NfcePayloadBuilder(venda_hom).build()
    ident_hom = payload_hom["identificacao"]
    logger.debug("Identificação homologação: %s", ident_hom)
    assert ident_hom["tpAmb"] == "2"
