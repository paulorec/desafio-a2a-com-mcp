"""A ponte: traduz o ciclo de MRTR do MCP para o ciclo de vida da Task A2A.

Nenhuma regra de sala mora aqui. Conflito, politica e alternativas vem prontos do servidor MCP;
este modulo so confere se a escolha do cliente esta entre as opcoes que o servidor ofereceu.
"""

import json
import re
import sys
from typing import Any

import mcp_types as types
from mcp.shared.exceptions import MCPError

from cliente_mcp import ClienteMCP
from tarefas import CANCELED, COMPLETED, FAILED, INPUT_REQUIRED, WORKING, Pausa, Tarefa, novo_id

TOOL = "reservar_sala"
PEDIDO = re.compile(r"reservar sala=(?P<sala>\S+) inicio=(?P<inicio>\S+) fim=(?P<fim>\S+) responsavel=(?P<responsavel>\S.*)")
ESCOLHA = re.compile(r"escolha=(\S+)")
RECUSAR = "recusar"
FORMATO = (
    "Pedido fora do formato. Use: "
    "reservar sala=<id> inicio=<iso8601> fim=<iso8601> responsavel=<nome>"
)


def _ler_pausa(resultado: types.InputRequiredResult) -> Pausa:
    """Guarda a pergunta do servidor: a chave, as opcoes na ordem do enum e o requestState intocado."""
    pedidos = resultado.input_requests or {}
    if len(pedidos) != 1:
        raise RuntimeError("o servidor MCP deveria pedir exatamente uma informacao")
    chave, pedido = next(iter(pedidos.items()))
    esquema = getattr(pedido.params, "requested_schema", None) or {}
    campo = esquema.get("properties", {}).get("sala", {})
    # Com uma unica opcao, alguns geradores de schema emitem const no lugar de enum.
    opcoes = campo.get("enum") or ([campo["const"]] if "const" in campo else [])
    if not opcoes:
        raise RuntimeError("o servidor MCP pediu uma informacao que este agente nao sabe repassar")
    return Pausa(chave=chave, opcoes=opcoes, request_state=resultado.request_state)


def _texto(resultado: types.CallToolResult) -> str:
    return "\n".join(bloco.text for bloco in resultado.content if isinstance(bloco, types.TextContent))


class Ponte:
    def __init__(self, mcp: ClienteMCP) -> None:
        self._mcp = mcp

    async def iniciar(self, tarefa: Tarefa, texto: str) -> None:
        """Primeira mensagem de uma Task."""
        tarefa.mudar(WORKING)
        pedido = PEDIDO.fullmatch(texto)
        if pedido is None:
            tarefa.mudar(FAILED, FORMATO)
            return
        tarefa.argumentos = pedido.groupdict()
        try:
            if TOOL not in await self._mcp.nomes_das_tools(tarefa.trace):
                raise RuntimeError(f"o servidor MCP nao oferece a tool {TOOL}")
            tarefa.versao_da_politica = await self._mcp.versao_da_politica(tarefa.trace)
            self._aplicar(tarefa, await self._mcp.chamar(TOOL, tarefa.argumentos, tarefa.trace))
        except Exception as erro:
            self._falhar(tarefa, erro)

    async def continuar(self, tarefa: Tarefa, texto: str) -> None:
        """Resposta do cliente a uma Task em INPUT_REQUIRED."""
        pausa = tarefa.pausa
        assert pausa is not None
        achado = ESCOLHA.fullmatch(texto)
        escolha = achado[1] if achado else None
        if escolha in pausa.opcoes:
            resposta = types.ElicitResult(action="accept", content={"sala": escolha})
        elif escolha == RECUSAR:
            resposta = types.ElicitResult(action="decline")
        else:
            self._pausar(tarefa, pausa)
            return
        tarefa.mudar(WORKING)
        tarefa.pausa = None
        try:
            # O requestState volta ao servidor aqui, como veio, com os argumentos originais.
            resultado = await self._mcp.chamar(
                TOOL, tarefa.argumentos, tarefa.trace, {pausa.chave: resposta}, pausa.request_state
            )
            self._aplicar(tarefa, resultado)
        except Exception as erro:
            self._falhar(tarefa, erro)

    def _aplicar(self, tarefa: Tarefa, resultado: types.CallToolResult | types.InputRequiredResult) -> None:
        """Traduz o desfecho do tools/call, do primeiro request ou do retry, em estado da Task."""
        if isinstance(resultado, types.InputRequiredResult):
            # Aqui o input_required do MCP vira TASK_STATE_INPUT_REQUIRED.
            self._pausar(tarefa, _ler_pausa(resultado))
        elif resultado.is_error:
            tarefa.mudar(FAILED, _texto(resultado))
        else:
            dados: dict[str, Any] = resultado.structured_content or {}
            if dados.get("reservado") is True:
                self._concluir(tarefa, dados)
            else:
                tarefa.mudar(CANCELED, f"Reserva nao realizada: {dados.get('motivo')}.")

    def _pausar(self, tarefa: Tarefa, pausa: Pausa) -> None:
        tarefa.pausa = pausa
        tarefa.mudar(INPUT_REQUIRED, f"alternativas: {', '.join(pausa.opcoes)}")

    def _concluir(self, tarefa: Tarefa, dados: dict[str, Any]) -> None:
        reserva = {campo: dados[campo] for campo in ("reserva", "sala", "inicio", "fim", "responsavel")}
        reserva["politica"] = tarefa.versao_da_politica
        tarefa.artifacts.append(
            {
                "artifactId": novo_id("art"),
                "name": "reserva",
                "parts": [{"text": json.dumps(reserva, ensure_ascii=False)}],
            }
        )
        tarefa.mudar(COMPLETED, f"Reserva {reserva['reserva']} confirmada na {reserva['sala']}.")

    def _falhar(self, tarefa: Tarefa, erro: Exception) -> None:
        """Falha de protocolo, de rede ou resposta inesperada: a Task nao pode ficar presa em WORKING."""
        # So o tipo do erro vai para o log, porque o texto pode citar o corpo da mensagem.
        codigo = f" code={erro.code}" if isinstance(erro, MCPError) else ""
        print(f"task {tarefa.id} falha_mcp={type(erro).__name__}{codigo}", file=sys.stderr, flush=True)
        detalhe = f": {erro}" if isinstance(erro, MCPError) else ""
        tarefa.mudar(FAILED, f"Falha na comunicacao com o servidor de salas{detalhe}")
