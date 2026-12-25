"""Tasks A2A em memoria: identidade, estado, historico e o que ficou guardado de uma pausa."""

import asyncio
import secrets
import sys
from dataclasses import dataclass, field
from typing import Any

SUBMITTED = "TASK_STATE_SUBMITTED"
WORKING = "TASK_STATE_WORKING"
INPUT_REQUIRED = "TASK_STATE_INPUT_REQUIRED"
COMPLETED = "TASK_STATE_COMPLETED"
CANCELED = "TASK_STATE_CANCELED"
FAILED = "TASK_STATE_FAILED"
TERMINAIS = {COMPLETED, CANCELED, FAILED}


def novo_id(prefixo: str) -> str:
    return f"{prefixo}-{secrets.token_hex(6)}"


@dataclass(frozen=True)
class Pausa:
    """O que o retry precisa devolver ao servidor MCP. O request_state e opaco e fica fora do repr."""

    chave: str
    opcoes: list[str]
    request_state: str | None = field(repr=False)


@dataclass
class Tarefa:
    id: str = field(default_factory=lambda: novo_id("task"))
    contexto: str = field(default_factory=lambda: novo_id("ctx"))
    estado: str = SUBMITTED
    mensagem: dict[str, Any] | None = None
    historico: list[dict[str, Any]] = field(default_factory=list)
    artifacts: list[dict[str, Any]] = field(default_factory=list)
    trace: tuple[str, str] | None = None  # (trace-id, flags) do traceparent recebido
    argumentos: dict[str, str] = field(default_factory=dict)
    versao_da_politica: str = ""
    pausa: Pausa | None = None
    # Serializa as mensagens da mesma Task: duas continuacoes simultaneas nao viram dois retries.
    trava: asyncio.Lock = field(default_factory=asyncio.Lock, repr=False)

    def mudar(self, estado: str, texto: str | None = None) -> None:
        if self.estado in TERMINAIS:
            raise RuntimeError(f"Task {self.id} ja terminou em {self.estado}")
        print(f"task {self.id} {self.estado} -> {estado}", file=sys.stderr, flush=True)
        self.estado = estado
        self.mensagem = None
        if texto is not None:
            self.mensagem = {
                "messageId": novo_id("msg"),
                "role": "ROLE_AGENT",
                "parts": [{"text": texto}],
                "taskId": self.id,
                "contextId": self.contexto,
            }
            self.historico.append(self.mensagem)

    def publica(self) -> dict[str, Any]:
        """A forma A2A da Task. Campos internos (pausa, argumentos, trace) nao aparecem aqui."""
        status: dict[str, Any] = {"state": self.estado}
        if self.mensagem is not None:
            status["message"] = self.mensagem
        return {
            "id": self.id,
            "contextId": self.contexto,
            "status": status,
            "history": list(self.historico),
            "artifacts": list(self.artifacts),
        }


class Tarefas:
    """Todo acesso acontece no event loop e sem await no meio, entao o dict nao precisa de trava."""

    def __init__(self) -> None:
        self._por_id: dict[str, Tarefa] = {}

    def abrir(self) -> Tarefa:
        tarefa = Tarefa()
        self._por_id[tarefa.id] = tarefa
        return tarefa

    def buscar(self, id: str) -> Tarefa | None:
        return self._por_id.get(id)
