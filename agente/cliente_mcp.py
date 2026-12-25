"""O agente como host MCP: cliente Streamable HTTP que enxerga o input_required cru."""

import re
import secrets
from contextlib import AsyncExitStack
from typing import Any

import mcp_types as types
from mcp import Client

VERSAO_DO_PROTOCOLO = "2026-07-28"
URI_DA_POLITICA = "politica://uso"
TIMEOUT = 30  # segundos

_TRACEPARENT = re.compile(r"(?!ff)[0-9a-f]{2}-(?!0{32})([0-9a-f]{32})-(?!0{16})[0-9a-f]{16}-([0-9a-f]{2})(-.*)?")

Trace = tuple[str, str]


def ler_traceparent(header: str | None) -> Trace | None:
    """Extrai (trace-id, flags) de um header W3C valido; um header invalido e ignorado."""
    achado = _TRACEPARENT.fullmatch(header.strip()) if header else None
    return (achado[1], achado[2]) if achado else None


def _meta(trace: Trace | None) -> Any:
    """_meta do request: mesmo trace-id da Task, span-id novo. O SDK acrescenta os campos do protocolo."""
    if trace is None:
        return None
    trace_id, flags = trace
    return {"traceparent": f"00-{trace_id}-{secrets.token_hex(8)}-{flags}"}


async def _elicitation_nunca_respondida_aqui(contexto: Any, params: Any) -> Any:
    # Registrado so porque o SDK apenas declara a capability junto com um callback.
    # Quem responde a pergunta e o cliente A2A; se o SDK chamar isto, a Task deixaria de pausar.
    raise RuntimeError("elicitation_callback chamado: o input_required deveria ter chegado cru ao agente")


class ClienteMCP:
    """Um unico cliente vivo por processo: os ids JSON-RPC sao um contador por sessao do SDK, entao o
    retry nunca repete o id do request original. Nenhum estado de protocolo depende da conexao."""

    def __init__(self, url: str) -> None:
        self._cliente = Client(
            url,
            # Versao fixada: conecta sem probe, e o agente pode subir antes do servidor MCP.
            mode=VERSAO_DO_PROTOCOLO,
            client_info=types.Implementation(name="agente-central-de-salas", version="1.0.0"),
            elicitation_callback=_elicitation_nunca_respondida_aqui,
            elicitation_capabilities=types.ElicitationCapability(form=types.FormElicitationCapability()),
            read_timeout_seconds=TIMEOUT,
            keep_open_on_network_error=True,
        )
        self._pilha = AsyncExitStack()

    async def __aenter__(self) -> "ClienteMCP":
        await self._pilha.enter_async_context(self._cliente)
        return self

    async def __aexit__(self, *erro: Any) -> None:
        await self._pilha.__aexit__(*erro)

    async def nomes_das_tools(self, trace: Trace | None) -> set[str]:
        params = types.PaginatedRequestParams(_meta=_meta(trace))
        return {t.name for t in (await self._cliente.session.list_tools(params=params)).tools}

    async def versao_da_politica(self, trace: Trace | None) -> str:
        resultado = await self._cliente.session.read_resource(URI_DA_POLITICA, meta=_meta(trace))
        primeira_linha = getattr(resultado.contents[0], "text", "").partition("\n")[0]
        chave, _, versao = primeira_linha.partition(":")
        if chave.strip() != "versao" or not versao.strip():
            raise RuntimeError(f"{URI_DA_POLITICA} nao declara a versao na primeira linha")
        return versao.strip()

    async def chamar(
        self,
        tool: str,
        argumentos: dict[str, str],
        trace: Trace | None,
        respostas: dict[str, Any] | None = None,
        request_state: str | None = None,
    ) -> types.CallToolResult | types.InputRequiredResult:
        return await self._cliente.session.call_tool(
            tool,
            argumentos,
            meta=_meta(trace),
            input_responses=respostas,
            request_state=request_state,
            allow_input_required=True,
        )
