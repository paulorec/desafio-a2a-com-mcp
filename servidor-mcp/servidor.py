"""Servidor MCP da central de salas (Streamable HTTP, stateless)."""

import os
import sys
from typing import Annotated, Literal

import uvicorn
from pydantic import BaseModel, Field, create_model

from mcp.server.mcpserver import (
    AcceptedElicitation,
    CancelledElicitation,
    Context,
    DeclinedElicitation,
    Elicit,
    ElicitationResult,
    MCPServer,
    RequestStateSecurity,
    Resolve,
)
from mcp.server.mcpserver.exceptions import ToolError

from dominio import CentralDeSalas, ErroDeDominio, Intervalo
from log_requests import LogDeRequests

HOST = "127.0.0.1"
CAMINHO = "/mcp"
VALIDADE_DO_ESTADO = 600  # segundos
RECUSAS = (DeclinedElicitation, CancelledElicitation)


class SalaOut(BaseModel):
    id: str
    nome: str
    capacidade: int
    recursos: list[str]


class ListaDeSalas(BaseModel):
    salas: list[SalaOut]


class ConflitoOut(BaseModel):
    id: str
    inicio: str
    fim: str
    responsavel: str


class Disponibilidade(BaseModel):
    sala: str
    livre: bool
    conflitos: list[ConflitoOut]


class ReservaOut(BaseModel):
    reserva: str | None = None
    reservado: bool = True
    sala: str | None = None
    inicio: str | None = None
    fim: str | None = None
    responsavel: str | None = None
    politica: str | None = None
    motivo: str | None = None


def ler_segredo() -> str:
    segredo = os.environ.get("REQUEST_STATE_SECRET", "")
    if len(segredo.encode()) < 32:
        sys.exit(
            "REQUEST_STATE_SECRET ausente ou com menos de 32 bytes. Gere um valor com:\n"
            '  python3 -c "import secrets; print(secrets.token_hex(32))"'
        )
    return segredo


central = CentralDeSalas()
mcp = MCPServer(
    "central-de-salas",
    version="1.0.0",
    request_state_security=RequestStateSecurity(keys=[ler_segredo()], ttl=VALIDADE_DO_ESTADO),
)


def validar(sala: str, inicio: str, fim: str) -> Intervalo:
    try:
        return central.validar(sala, inicio, fim)
    except ErroDeDominio as erro:
        raise ToolError(str(erro)) from erro


@mcp.tool(description="Lista todas as salas com capacidade e recursos.")
async def listar_salas() -> ListaDeSalas:
    return ListaDeSalas(
        salas=[SalaOut(id=s.id, nome=s.nome, capacidade=s.capacidade, recursos=s.recursos) for s in central.salas]
    )


@mcp.tool(description="Diz se uma sala esta livre no intervalo, e quais reservas conflitam.")
async def consultar_disponibilidade(sala: str, inicio: str, fim: str) -> Disponibilidade:
    conflitos = central.conflitos(sala, validar(sala, inicio, fim))
    return Disponibilidade(
        sala=sala,
        livre=not conflitos,
        conflitos=[
            ConflitoOut(
                id=r.id,
                inicio=r.intervalo.inicio.isoformat(),
                fim=r.intervalo.fim.isoformat(),
                responsavel=r.responsavel,
            )
            for r in conflitos
        ],
    )


async def escolha_de_sala(sala: str, inicio: str, fim: str, ctx: Context):
    """Roda antes de reservar_sala, inclusive no retry, e pergunta a alternativa quando ha conflito.

    No retry a pergunta e refeita mesmo que o conflito tenha sumido (a reserva conflitante vivia
    em memoria e o processo reiniciou, por exemplo). Devolver None ali faria a tool reservar a sala
    original, ignorando a resposta. O SDK so consome a resposta se a pergunta for a mesma; se as
    alternativas mudaram, ele pergunta de novo.
    """
    intervalo = validar(sala, inicio, fim)
    # O SDK ja verificou o requestState: se ele esta presente, este request e um retry legitimo.
    retry = ctx.request_state is not None
    if retry:
        for resposta in (ctx.input_responses or {}).values():
            # Recusa vale sempre, mesmo que as alternativas tenham mudado desde a pergunta.
            if getattr(resposta, "action", None) in ("decline", "cancel"):
                return DeclinedElicitation()
    if not retry and not central.conflitos(sala, intervalo):
        return None
    try:
        alternativas = central.alternativas(sala, intervalo)
    except ErroDeDominio as erro:
        raise ToolError(str(erro)) from erro
    escolha = create_model(
        "Escolha",
        sala=(Literal[tuple(alternativas)], Field(title="Sala", description="Sala alternativa escolhida")),
    )
    return Elicit("A sala pedida esta ocupada nesse intervalo. Escolha uma alternativa.", escolha)


@mcp.tool(description="Reserva uma sala. Se o intervalo estiver ocupado, pergunta qual alternativa usar.")
async def reservar_sala(
    sala: str,
    inicio: str,
    fim: str,
    responsavel: str,
    escolha: Annotated[ElicitationResult[BaseModel], Resolve(escolha_de_sala)],
) -> ReservaOut:
    # O valor devolvido direto pelo resolver (None ou a recusa) chega embrulhado em AcceptedElicitation.
    resposta = escolha.data if isinstance(escolha, AcceptedElicitation) else escolha
    if isinstance(resposta, RECUSAS):
        return ReservaOut(reservado=False, motivo="recusado")
    sala_final = sala if resposta is None else resposta.sala
    reserva = central.reservar(sala_final, validar(sala, inicio, fim), responsavel)
    return ReservaOut(
        reserva=reserva.id,
        sala=reserva.sala,
        inicio=reserva.intervalo.inicio.isoformat(),
        fim=reserva.intervalo.fim.isoformat(),
        responsavel=reserva.responsavel,
        politica=central.versao_da_politica,
    )


@mcp.resource("politica://uso", name="politica-de-uso", mime_type="text/markdown")
def politica_de_uso() -> str:
    """Politica de uso das salas. A primeira linha declara a versao."""
    return central.politica


def main() -> None:
    porta = os.environ.get("MCP_PORT", "7301")
    if not porta.isdigit():
        sys.exit(f"MCP_PORT invalida: {porta}")
    app = mcp.streamable_http_app(
        streamable_http_path=CAMINHO, stateless_http=True, json_response=True, host=HOST
    )
    uvicorn.run(LogDeRequests(app, CAMINHO), host=HOST, port=int(porta), access_log=False)


if __name__ == "__main__":
    main()
