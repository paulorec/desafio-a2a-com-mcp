"""Agente A2A v1.0 da central de salas (binding JSON-RPC 2.0 sobre HTTP)."""

import json
import os
import sys
from contextlib import asynccontextmanager
from typing import Any

import uvicorn
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route

from cliente_mcp import ClienteMCP, ler_traceparent
from ponte import Ponte
from tarefas import TERMINAIS, Tarefa, Tarefas

HOST = "127.0.0.1"

ERRO_DE_PARSE = -32700
REQUEST_INVALIDO = -32600
METODO_INEXISTENTE = -32601
PARAMS_INVALIDOS = -32602
TASK_INEXISTENTE = -32001
OPERACAO_NAO_SUPORTADA = -32004


class ErroJsonRpc(Exception):
    def __init__(self, codigo: int, mensagem: str) -> None:
        super().__init__(mensagem)
        self.codigo = codigo


def agent_card(porta: int) -> dict[str, Any]:
    return {
        "name": "Central de Salas",
        "description": "Reserva salas de reuniao da Hill Valley Tech.",
        "provider": {"organization": "Hill Valley Tech", "url": "https://hillvalley.example"},
        "version": "1.0.0",
        "supportedInterfaces": [
            {"url": f"http://localhost:{porta}/a2a", "protocolBinding": "JSONRPC", "protocolVersion": "1.0"}
        ],
        "capabilities": {"streaming": False, "pushNotifications": False, "extendedAgentCard": False},
        "defaultInputModes": ["text/plain"],
        "defaultOutputModes": ["text/plain"],
        "skills": [
            {
                "id": "reservar-sala",
                "name": "Reservar sala",
                "description": "Reserva uma sala em um intervalo. Se houver conflito, pergunta qual alternativa usar.",
                "tags": ["salas", "agenda"],
                "inputModes": ["text/plain"],
                "outputModes": ["text/plain"],
                "examples": [
                    "reservar sala=sala-garagem inicio=2026-11-03T14:00:00-03:00 "
                    "fim=2026-11-03T15:00:00-03:00 responsavel=Marty"
                ],
            }
        ],
    }


def ler_mensagem(params: dict[str, Any]) -> tuple[dict[str, Any], str]:
    """Valida o envelope da Message e devolve a mensagem com o seu texto."""
    mensagem = params.get("message")
    if not isinstance(mensagem, dict):
        raise ErroJsonRpc(PARAMS_INVALIDOS, "params.message e obrigatorio")
    if not isinstance(mensagem.get("messageId"), str) or not mensagem["messageId"]:
        raise ErroJsonRpc(PARAMS_INVALIDOS, "message.messageId e obrigatorio")
    if mensagem.get("role") != "ROLE_USER":
        raise ErroJsonRpc(PARAMS_INVALIDOS, "message.role deve ser ROLE_USER")
    partes = mensagem.get("parts")
    if not isinstance(partes, list) or not partes or not all(
        isinstance(p, dict) and isinstance(p.get("text"), str) for p in partes
    ):
        raise ErroJsonRpc(PARAMS_INVALIDOS, "message.parts deve ser uma lista de partes de texto")
    return mensagem, " ".join(p["text"] for p in partes).strip()


class ServidorA2A:
    def __init__(self, porta: int, url_mcp: str) -> None:
        self._card = agent_card(porta)
        self._tarefas = Tarefas()
        self._mcp = ClienteMCP(url_mcp)
        self._ponte = Ponte(self._mcp)
        self.app = Starlette(
            routes=[
                Route("/.well-known/agent-card.json", self._get_card, methods=["GET"]),
                Route("/a2a", self._post_a2a, methods=["POST"]),
            ],
            lifespan=self._lifespan,
        )

    @asynccontextmanager
    async def _lifespan(self, app: Starlette):
        async with self._mcp:
            yield

    async def _get_card(self, request: Request) -> JSONResponse:
        return JSONResponse(self._card)

    async def _post_a2a(self, request: Request) -> JSONResponse:
        id_do_request = None
        try:
            try:
                corpo = json.loads(await request.body())
            except (ValueError, RecursionError):
                raise ErroJsonRpc(ERRO_DE_PARSE, "Corpo nao e JSON valido") from None
            if not isinstance(corpo, dict):
                raise ErroJsonRpc(REQUEST_INVALIDO, "O corpo deve ser um objeto JSON-RPC")
            if isinstance(corpo.get("id"), str | int) and not isinstance(corpo["id"], bool):
                id_do_request = corpo["id"]
            metodo = corpo.get("method")
            if corpo.get("jsonrpc") != "2.0" or not isinstance(metodo, str) or id_do_request is None:
                raise ErroJsonRpc(REQUEST_INVALIDO, "Request JSON-RPC 2.0 invalido")
            params = corpo.get("params")
            if not isinstance(params, dict):
                raise ErroJsonRpc(PARAMS_INVALIDOS, "params deve ser um objeto")
            if metodo == "SendMessage":
                tarefa = await self._send_message(params, request.headers.get("traceparent"))
            elif metodo == "GetTask":
                tarefa = self._buscar(params.get("id"))
            else:
                raise ErroJsonRpc(METODO_INEXISTENTE, f"Metodo nao suportado: {metodo}")
        except ErroJsonRpc as erro:
            return JSONResponse(
                {"jsonrpc": "2.0", "id": id_do_request, "error": {"code": erro.codigo, "message": str(erro)}}
            )
        return JSONResponse({"jsonrpc": "2.0", "id": id_do_request, "result": {"task": tarefa.publica()}})

    def _buscar(self, id: Any) -> Tarefa:
        tarefa = self._tarefas.buscar(id) if isinstance(id, str) else None
        if tarefa is None:
            raise ErroJsonRpc(TASK_INEXISTENTE, "Task nao encontrada")
        return tarefa

    async def _send_message(self, params: dict[str, Any], traceparent: str | None) -> Tarefa:
        mensagem, texto = ler_mensagem(params)
        if mensagem.get("taskId"):
            tarefa = self._buscar(mensagem["taskId"])
            if mensagem.get("contextId") not in (None, "", tarefa.contexto):
                raise ErroJsonRpc(PARAMS_INVALIDOS, "message.contextId nao corresponde a Task")
        else:
            tarefa = self._tarefas.abrir()

        async with tarefa.trava:
            # Conferido depois da trava: outra continuacao pode ter terminado a Task nesse meio tempo.
            if tarefa.estado in TERMINAIS:
                raise ErroJsonRpc(OPERACAO_NAO_SUPORTADA, f"Task ja terminou em {tarefa.estado}")
            # O trace-id que abriu a Task vale ate o fim dela, inclusive no retry vindo de outro POST.
            tarefa.trace = tarefa.trace or ler_traceparent(traceparent)
            tarefa.historico.append(mensagem)
            if tarefa.pausa is None:
                await self._ponte.iniciar(tarefa, texto)
            else:
                await self._ponte.continuar(tarefa, texto)
        return tarefa


def main() -> None:
    porta = os.environ.get("AGENTE_PORT", "7300")
    if not porta.isdigit():
        sys.exit(f"AGENTE_PORT invalida: {porta}")
    url_mcp = os.environ.get("MCP_URL", "http://localhost:7301/mcp")
    uvicorn.run(ServidorA2A(int(porta), url_mcp).app, host=HOST, port=int(porta), access_log=False)


if __name__ == "__main__":
    main()
