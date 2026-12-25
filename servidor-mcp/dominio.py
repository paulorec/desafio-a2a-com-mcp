"""Regras de negocio das salas: politica de uso, conflitos, alternativas e reservas em memoria."""

import json
from dataclasses import dataclass
from datetime import datetime, time, timedelta, timezone
from pathlib import Path

DADOS = Path(__file__).resolve().parent.parent / "dados"

FUSO = timezone(timedelta(hours=-3))
ABERTURA = time(8, 0)
FECHAMENTO = time(20, 0)
DURACAO_MAXIMA = timedelta(hours=2)
MAXIMO_DE_ALTERNATIVAS = 3


class ErroDeDominio(Exception):
    """Pedido recusado por uma regra de negocio. A mensagem chega ao cliente como esta."""


@dataclass(frozen=True)
class Sala:
    id: str
    nome: str
    capacidade: int
    recursos: list[str]


@dataclass(frozen=True)
class Intervalo:
    inicio: datetime
    fim: datetime

    def sobrepoe(self, outro: "Intervalo") -> bool:
        # Intervalos semiabertos: uma reserva pode comecar no instante em que a outra termina.
        return self.inicio < outro.fim and outro.inicio < self.fim


@dataclass(frozen=True)
class Reserva:
    id: str
    sala: str
    intervalo: Intervalo
    responsavel: str


def _ler_instante(texto: str) -> datetime:
    try:
        instante = datetime.fromisoformat(texto)
    except ValueError:
        instante = None
    if instante is None or instante.tzinfo is None:
        raise ErroDeDominio(f"Data invalida: {texto} (use ISO 8601 com fuso, ex.: 2026-11-03T09:00:00-03:00)")
    try:
        return instante.astimezone(FUSO)
    except OverflowError:
        raise ErroDeDominio(f"Data invalida: {texto} (fora do intervalo suportado)") from None


def _dentro_da_janela(instante: datetime) -> bool:
    return ABERTURA <= instante.time() <= FECHAMENTO


class CentralDeSalas:
    def __init__(self, dados: Path = DADOS) -> None:
        # Bytes decodificados a mao: read_text() normalizaria as quebras de linha.
        self.politica = (dados / "politica-de-uso.md").read_bytes().decode("utf-8")
        self.versao_da_politica = self._extrair_versao(self.politica)
        self.salas = [Sala(**s) for s in json.loads((dados / "salas.json").read_text(encoding="utf-8"))]
        self._por_id = {s.id: s for s in self.salas}
        self.reservas = [
            Reserva(r["id"], r["sala"], Intervalo(_ler_instante(r["inicio"]), _ler_instante(r["fim"])), r["responsavel"])
            for r in json.loads((dados / "reservas.json").read_text(encoding="utf-8"))
        ]
        self._ultimo_numero = max((int(r.id.removeprefix("res-")) for r in self.reservas), default=0)

    @staticmethod
    def _extrair_versao(politica: str) -> str:
        chave, _, valor = politica.partition("\n")[0].partition(":")
        if chave.strip() != "versao" or not valor.strip():
            raise ValueError("a primeira linha da politica de uso deve ser 'versao: <valor>'")
        return valor.strip()

    def validar(self, sala: str, inicio: str, fim: str) -> Intervalo:
        """Aplica as validacoes na ordem do contrato e devolve o intervalo no fuso da politica."""
        if sala not in self._por_id:
            raise ErroDeDominio(f"Sala inexistente: {sala}")
        intervalo = Intervalo(_ler_instante(inicio), _ler_instante(fim))
        if intervalo.fim <= intervalo.inicio:
            raise ErroDeDominio("Intervalo invalido: fim deve ser posterior a inicio")
        if not (_dentro_da_janela(intervalo.inicio) and _dentro_da_janela(intervalo.fim)):
            raise ErroDeDominio("Fora da janela de uso: a politica permite reservas entre 08:00 e 20:00")
        if intervalo.fim - intervalo.inicio > DURACAO_MAXIMA:
            raise ErroDeDominio("Duracao acima do limite: a politica permite no maximo 2 horas")
        return intervalo

    def conflitos(self, sala: str, intervalo: Intervalo) -> list[Reserva]:
        return [r for r in self.reservas if r.sala == sala and r.intervalo.sobrepoe(intervalo)]

    def alternativas(self, sala: str, intervalo: Intervalo) -> list[str]:
        """Salas livres que comportam o pedido, da menor para a maior. Falha se nao houver nenhuma."""
        minimo = self._por_id[sala].capacidade
        livres = [
            s for s in self.salas
            if s.id != sala and s.capacidade >= minimo and not self.conflitos(s.id, intervalo)
        ]
        if not livres:
            raise ErroDeDominio("Sem alternativas disponiveis no intervalo")
        livres.sort(key=lambda s: (s.capacidade, s.id))
        return [s.id for s in livres[:MAXIMO_DE_ALTERNATIVAS]]

    def reservar(self, sala: str, intervalo: Intervalo, responsavel: str) -> Reserva:
        self._ultimo_numero += 1
        reserva = Reserva(f"res-{self._ultimo_numero:04d}", sala, intervalo, responsavel)
        self.reservas.append(reserva)
        return reserva
