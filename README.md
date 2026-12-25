# A Ponte: agente A2A com MCP por dentro

Dois processos: um servidor MCP que expõe as salas de reunião (`servidor-mcp/`, porta 7301) e um agente que o consome como host MCP e se publica como servidor A2A v1.0 (`agente/`, porta 7300). Não há LLM no caminho de execução.

## Como rodar

Pré-requisitos:

- [uv](https://docs.astral.sh/uv/getting-started/installation/). Ele usa o Python 3.12 instalado ou baixa um, e instala as versões travadas em cada `uv.lock`.
- `python3` no PATH, para gerar o segredo. O validador exige Python 3.10 ou superior, e o comando abaixo já usa o 3.12 do uv.

São três terminais. Todos os comandos partem da raiz do clone.

```bash
git clone https://github.com/paulorec/desafio-a2a-com-mcp.git
cd desafio-a2a-com-mcp
```

**Terminal 1: servidor MCP.** O `REQUEST_STATE_SECRET` é obrigatório e precisa ter no mínimo 32 bytes; sem ele, o servidor não sobe. O comando gera um valor aleatório e o exporta:

```bash
export REQUEST_STATE_SECRET="$(python3 -c "import secrets; print(secrets.token_hex(32))")"
cd servidor-mcp
uv run --locked python servidor.py
```

Para reiniciar o servidor sem invalidar pausas pendentes, use o mesmo terminal e não gere outro valor. Nunca versione o segredo.

**Terminal 2: agente.**

```bash
cd agente
uv run --locked python agente.py
```

**Terminal 3: validador.**

```bash
uv run --no-project --python 3.12 python validador/validar.py --agente http://localhost:7300 --mcp http://localhost:7301
```

Se o seu `python3` for 3.10 ou superior, `python3 validador/validar.py` com os mesmos argumentos é equivalente. Reinicie os dois processos antes de cada execução, porque as reservas criadas por uma mudam o resultado da seguinte.

Variáveis opcionais:

| Variável | Processo | Padrão |
|---|---|---|
| `MCP_PORT` | servidor MCP | `7301` |
| `AGENTE_PORT` | agente | `7300` |
| `MCP_URL` | agente | `http://localhost:7301/mcp` |

## Onde a ponte acontece

O agente chama `reservar_sala` e recebe o `input_required` cru, sem que o SDK responda por ele. Em `agente/ponte.py`, `Ponte._aplicar` reconhece esse resultado e chama `Ponte._pausar`, que leva a Task a `TASK_STATE_INPUT_REQUIRED` com a linha `alternativas: ...`, na ordem do enum. A chave do `inputRequests`, as opções e o `requestState` ficam guardados na própria Task, na classe `Pausa` de `agente/tarefas.py`; `Tarefa.publica` não os inclui nas respostas A2A. Quando chega `escolha=<id>` ou `escolha=recusar`, `Ponte.continuar` monta a resposta (`accept` ou `decline`) e devolve o `requestState` sem modificação por `ClienteMCP.chamar`, em `agente/cliente_mcp.py`, com os argumentos originais e um id JSON-RPC novo. O resultado do retry passa de novo por `Ponte._aplicar`, que conclui, cancela, falha ou pausa a Task outra vez.

## Decisões técnicas

**Proteção do `requestState`.** Usamos o `RequestStateSecurity` do SDK `mcp`: AES-256-GCM, com a chave derivada por HKDF do `REQUEST_STATE_SECRET`. O conteúdo é cifrado e autenticado, e fica amarrado à tool e aos argumentos do request. Um estado adulterado, expirado ou reapresentado com outros argumentos recebe `-32602`.

**Validade.** O estado vale 600 segundos (10 minutos). Ele sobrevive a um restart do servidor, porque a chave vem do ambiente e nada fica em memória entre o `input_required` e o retry.

**Resolver no retry.** O SDK executa o resolver de novo a cada retry. Se o conflito tiver sumido (por exemplo, a reserva conflitante estava em memória e o servidor reiniciou), uma implementação direta reservaria a sala original e ignoraria a resposta. Por isso, `escolha_de_sala` (`servidor-mcp/servidor.py`) sempre refaz a pergunta no retry, e uma recusa sempre vale. Se as alternativas mudaram desde a pausa, um aceite gera um novo `input_required` e a Task pausa de novo, com a lista atual.

**Onde fica o estado.** As Tasks ficam em memória no agente, cada uma com a sua pausa e uma trava que serializa as suas mensagens. As reservas ficam em memória no servidor MCP. A persistência está fora do escopo do desafio.

**Starlette em vez do `a2a-sdk`.** Testamos o `a2a-sdk` 1.4.1 contra os wires 07 a 10. O Agent Card sai idêntico, mas o endpoint JSON-RPC diverge, e usá-lo exigiria injetar um header e reescrever as respostas:

| Ponto | `a2a-sdk` 1.4.1 | Wires e validador |
|---|---|---|
| Request sem o header `A2A-Version` | recusado com `-32009` (assume a versão 0.3) | o header não é enviado |
| `GetTask` | `result` é a própria Task | `result.task` |
| `history` de uma Task pausada | não inclui a mensagem do agente | inclui |
| `artifacts` vazio | campo omitido | `[]` |
| `status.timestamp` | presente | ausente |

**uv.** O `python@3.12` do Homebrew falhou no macOS 26 (`pyexpat` incompatível com a `libexpat` do sistema), o que quebra `venv` e `pip`. O uv usa um Python próprio e trava as dependências em `uv.lock`.

**Limitação conhecida.** Se o servidor MCP estiver fora do ar durante um pedido ou um retry, a Task termina em `TASK_STATE_FAILED`, e o cliente precisa abrir outra. Reiniciar o servidor enquanto a Task está pausada não causa problema, desde que o segredo seja o mesmo e o estado não tenha expirado.

**Diferença em relação ao wire 01.** O SDK 2.4.1 não emite os `title` automáticos dos campos e dos `inputSchema` no `tools/list`. O restante dos schemas é igual, e o validador não verifica os títulos.

## Saída do validador

Execução a partir de um clone limpo, com os dois processos recém-iniciados. Código de saída: 0.

```text
trace-id desta execucao: e91b826a3f667f23c5509e88fc31bf28
procure esse valor no stderr do servidor MCP para conferir a propagacao do traceparent.

PASS 01 tools/list traz as tres tools
PASS 02 toda tool tem inputSchema de objeto
PASS 03 listar_salas devolve structuredContent e o mesmo JSON em texto
PASS 04 _meta sem protocolVersion devolve -32602 e HTTP 400
PASS 05 _meta sem clientCapabilities devolve -32602 e HTTP 400
PASS 06 tool inexistente e recusada, por -32602 ou por isError
PASS 07 resources/read de politica://uso devolve a politica
PASS 08 resources/read de URI inexistente devolve -32602
PASS 09 sala inexistente devolve isError com a mensagem exata
PASS 10 fora da janela devolve isError com a mensagem exata
PASS 11 duracao acima de 2h devolve isError com a mensagem exata
PASS 12 intervalo invertido devolve isError com a mensagem exata
PASS 13 conflito devolve input_required com inputRequests e requestState
PASS 14 a elicitation e form mode e oferece as alternativas na ordem certa
PASS 15 conflito sem a capability elicitation devolve -32021 e HTTP 400
PASS 16 retry com inputResponses e requestState conclui a reserva
PASS 17 requestState adulterado e rejeitado com -32602
PASS 18 argumentos adulterados no retry nao tomam efeito
PASS 19 recusa conclui sem reservar e sem isError
PASS 20 conflito sem alternativa possivel devolve isError com a mensagem exata

PASS 21 agent card responde 200 no well-known com JSON
PASS 22 o card declara a interface JSON-RPC com url e versao 1.0
PASS 23 o card declara a skill reservar-sala
PASS 24 SendMessage com sala livre conclui a Task
PASS 25 o artifact chama reserva e traz a versao da politica
PASS 26 GetTask devolve id, contextId e estado corrente
PASS 27 SendMessage com sala ocupada pausa a Task
PASS 28 a Task pausada lista as alternativas na ordem certa
PASS 29 escolha fora do enum mantem a Task pausada
PASS 30 a continuacao conclui a Task na sala escolhida
PASS 31 SendMessage em Task terminal e recusado
PASS 32 a recusa termina a Task em CANCELED
PASS 33 duas Tasks pausadas ao mesmo tempo concluem cada uma com a sua reserva
PASS 34 nenhuma resposta A2A carrega o requestState
PASS 35 sala inexistente termina a Task em FAILED com a mensagem da tool
PASS 36 o agente e deterministico: o mesmo pedido produz a mesma pausa

resumo: 36 passaram, 0 falharam, de 36 verificacoes
```
