"""Middleware ASGI que registra no stderr cada POST recebido no endpoint MCP.

Fica por fora do SDK para registrar tambem os requests que o transporte recusa com HTTP 400.
"""

import json
import sys
from typing import Any

from mcp.server.transport_security import DEFAULT_MAX_REQUEST_BODY_SIZE

TAMANHO_MAXIMO_DO_CAMPO = 200


def _campo(valor: Any) -> str:
    """Formata um valor vindo do cliente sem deixar que ele quebre ou forje linhas de log."""
    if valor is None or valor == "":
        return "-"
    texto = valor if isinstance(valor, str) else json.dumps(valor)
    if not (texto.isascii() and texto.isprintable()) or " " in texto:
        texto = json.dumps(texto)
    return texto[:TAMANHO_MAXIMO_DO_CAMPO]


def _objeto(valor: Any) -> dict:
    return valor if isinstance(valor, dict) else {}


def linha_de_log(corpo: bytes) -> str:
    try:
        mensagem = _objeto(json.loads(corpo))
    except (ValueError, RecursionError):
        mensagem = {}
    params = _objeto(mensagem.get("params"))
    meta = _objeto(params.get("_meta"))
    return (
        f"mcp_request method={_campo(mensagem.get('method'))} id={_campo(mensagem.get('id'))} "
        f"name={_campo(params.get('name') or params.get('uri'))} traceparent={_campo(meta.get('traceparent'))}"
    )


class LogDeRequests:
    def __init__(self, app: Any, caminho: str = "/mcp") -> None:
        self.app = app
        self.caminho = caminho

    async def __call__(self, scope: dict, receive: Any, send: Any) -> None:
        if scope["type"] != "http" or scope["method"] != "POST" or scope["path"].rstrip("/") != self.caminho:
            await self.app(scope, receive, send)
            return

        # Le o corpo ate o limite do SDK. Acima dele para de acumular e deixa a recusa para o app.
        lidas: list[dict] = []
        corpo = bytearray()
        while True:
            evento = await receive()
            lidas.append(evento)
            corpo += evento.get("body", b"")
            if not evento.get("more_body", False) or len(corpo) > DEFAULT_MAX_REQUEST_BODY_SIZE:
                break
        print(linha_de_log(bytes(corpo)), file=sys.stderr, flush=True)

        pendentes = iter(lidas)

        async def reproduzir() -> dict:
            # Devolve os eventos ja lidos e depois volta ao canal original (http.disconnect).
            evento = next(pendentes, None)
            return evento if evento is not None else await receive()

        await self.app(scope, reproduzir, send)
