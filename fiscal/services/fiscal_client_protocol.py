# fiscal/services/clients/fiscal_client_protocol.py

from typing import Protocol, Any, Dict


class FiscalClientProtocol(Protocol):
    """
    Protocolo para parceiros fiscais (NDD, Tecnospeed, PlugNotas, etc.).
    """

    def enviar_documento(self, *, payload: Dict, request_id: str) -> Any:
        ...

    def consultar_documento(self, *, chave_acesso: str) -> Any:
        ...

    def cancelar_documento(self, *, chave_acesso: str, justificativa: str) -> Any:
        ...

    def inutilizar_numeracao(self, *, serie: int, numero_inicial: int, numero_final: int) -> Any:
        ...
