"""Comando `python -m hlbot lideres`: escolhe os 10 melhores líderes dos últimos 30 dias
no leaderboard público da Hyperliquid (mainnet) e reescreve os [[lideres]] do config.toml.

Filtro mecânico, não é recomendação de investimento:
- patrimônio acima de US$50 mil;
- PnL positivo em 7 e em 30 dias;
- entre 10 e 500 fills nos últimos 7 dias (acima disso, cara de robô/market maker);
- ordenado por PnL 30d em dólares e depois por patrimônio.
"""
from __future__ import annotations

import json
import logging
import re
import shutil
import time
import tomllib
import urllib.request
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Callable, Iterable

from hlbot.config import HTTP_TIMEOUT_S, MAX_LIDERES

log = logging.getLogger("hlbot.lideres")

LEADERBOARD_URL = "https://stats-data.hyperliquid.xyz/Mainnet/leaderboard"
PATRIMONIO_MIN = 50_000
FILLS_7D_MIN = 10
FILLS_7D_MAX = 500
MAX_CONSULTAS = 300
ESPERAS_S = (5, 10, 20, 40, 60)  # pausas entre tentativas quando a API recusa

CABECALHO = """\
# {n} líderes (máximo permitido pelo limite de WebSocket da API), escolhidos em {dia}
# por filtro mecânico do leaderboard público (`python -m hlbot lideres`) — NÃO é
# recomendação de investimento.
# Filtro: patrimônio > US$50 mil; PnL 7d > 0 e 30d > 0; entre 10 e 500 fills em 7 dias;
# ordenado por PnL 30d em dólares e depois por patrimônio.
"""


@dataclass(frozen=True)
class Candidato:
    endereco: str
    patrimonio: float
    pnl_30d: float
    volume_30d: float
    volume_7d: float

    @property
    def retorno(self) -> float:
        return self.pnl_30d / self.patrimonio


def baixar_leaderboard(timeout: float = 60) -> list[dict]:
    req = urllib.request.Request(LEADERBOARD_URL, headers={"User-Agent": "hlbot"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.load(resp)["leaderboardRows"]


def _janela(row: dict, nome: str) -> tuple[float, float, float]:
    for janela, d in row.get("windowPerformances", []):
        if janela == nome:
            return float(d["vlm"]), float(d["pnl"]), float(d["roi"])
    return 0.0, 0.0, 0.0


def ranquear(rows: Iterable[dict]) -> list[Candidato]:
    """Aplica o filtro e devolve os candidatos do melhor para o pior."""
    out = []
    for r in rows:
        try:
            pl = float(r["accountValue"])
            vol7, pnl7, _ = _janela(r, "week")
            vol30, pnl30, _ = _janela(r, "month")
            endereco = str(r["ethAddress"]).lower()
        except (KeyError, TypeError, ValueError):
            continue
        if not re.fullmatch(r"0x[0-9a-f]{40}", endereco):
            continue
        if pl <= PATRIMONIO_MIN or pnl7 <= 0 or pnl30 <= 0:
            continue
        out.append(Candidato(endereco, pl, pnl30, vol30, vol7))
    out.sort(key=lambda c: (c.pnl_30d, c.patrimonio), reverse=True)
    return out


class ConsultaFalhou(Exception):
    """Não deu para consultar um candidato nem depois de esperar."""


def escolher(cands: list[Candidato], fills_7d: Callable[[str], int],
             n: int = MAX_LIDERES,
             espera: Callable[[float], None] | None = None) -> list[tuple[Candidato, int]]:
    """Os n primeiros com FILLS_7D_MIN a FILLS_7D_MAX fills em 7 dias, com a contagem.

    Uma consulta que falha (a API limita requisições: erro 429) é repetida depois de
    esperar. Se continuar falhando, levanta ConsultaFalhou: pular o candidato deixaria
    a lista errada sem ninguém perceber."""
    espera = espera or time.sleep
    out = []
    for c in cands[:MAX_CONSULTAS]:
        for pausa in (*ESPERAS_S, None):
            try:
                k = fills_7d(c.endereco)
                break
            except Exception as e:  # noqa: BLE001 - rede/API
                if pausa is None:
                    raise ConsultaFalhou(f"{c.endereco}: {e}") from e
                log.debug("Consulta de %s falhou (%s); nova tentativa em %gs",
                          c.endereco, e, pausa)
                espera(pausa)
        if FILLS_7D_MIN <= k <= FILLS_7D_MAX:
            out.append((c, k))
            if len(out) == n:
                break
    return out


def ler_lideres_atuais(texto: str) -> dict[str, str]:
    """endereço (minúsculo) -> nome, dos blocos [[lideres]] do config."""
    dados = tomllib.loads(texto)
    return {str(l["endereco"]).lower(): str(l["nome"]) for l in dados.get("lideres", [])
            if isinstance(l, dict) and "endereco" in l and "nome" in l}


def nomes(escolhidos: list[str], atuais: dict[str, str]) -> list[str]:
    """Quem continua mantém o nome (as pernas no banco são por nome); quem entra
    recebe um nome novo tirado do endereço, para nunca herdar a perna de outro."""
    usados = set(atuais.values())
    out = []
    for end in escolhidos:
        if end in atuais:
            out.append(atuais[end])
            continue
        nome = end[2:10]
        i = 2
        while nome in usados:
            nome = f"{end[2:10]}_{i}"
            i += 1
        usados.add(nome)
        out.append(nome)
    return out


def reescrever(texto: str, lideres: list[tuple[str, str]], fatia: float, dia: date) -> str:
    """Troca o comentário de cabeçalho e todos os [[lideres]] por uma lista nova,
    no lugar do primeiro bloco; o resto do arquivo fica igual."""
    linhas = texto.splitlines(keepends=True)
    inicio = next((i for i, l in enumerate(linhas) if l.strip() == "[[lideres]]"), None)
    if inicio is None:
        raise ValueError("config sem [[lideres]]")
    primeiro = inicio
    # comentários (e linhas em branco) logo acima do primeiro bloco saem: são o
    # cabeçalho antigo
    while inicio > 0 and (linhas[inicio - 1].strip() == ""
                          or linhas[inicio - 1].lstrip().startswith("#")):
        inicio -= 1
    fim = inicio
    dentro = False
    for i in range(primeiro, len(linhas)):
        s = linhas[i].strip()
        if s == "[[lideres]]":
            dentro = True
        elif s.startswith("[") and dentro:
            break
        fim = i + 1
    # mantém a linha em branco antes da próxima seção
    while fim > inicio and linhas[fim - 1].strip() == "":
        fim -= 1
    novo = ("\n" if inicio > 0 else "") + CABECALHO.format(n=len(lideres), dia=dia.isoformat())
    for nome, end in lideres:
        novo += f'\n[[lideres]]\nnome = "{nome}"\nendereco = "{end}"\nfatia_pct = {fatia:g}\n'
    return "".join(linhas[:inicio]) + novo + "".join(linhas[fim:])


def _fills_7d_mainnet() -> Callable[[str], int]:
    from hyperliquid.info import Info
    from hyperliquid.utils.constants import MAINNET_API_URL

    info = Info(MAINNET_API_URL, skip_ws=True, timeout=HTTP_TIMEOUT_S)
    inicio = int((time.time() - 7 * 86400) * 1000)
    return lambda end: len(info.user_fills_by_time(end, inicio))


def atualizar(config_path: Path = Path("config.toml"),
              baixar: Callable[[], list[dict]] = baixar_leaderboard,
              fills_7d: Callable[[str], int] | None = None,
              input_fn: Callable[[str], str] = input,
              hoje: Callable[[], date] = date.today) -> int:
    """Mostra a lista nova, pede ATUALIZAR e grava (com cópia em config.toml.bak)."""
    try:
        texto = config_path.read_text(encoding="utf-8")
    except FileNotFoundError:
        print(f"Arquivo de configuração não encontrado: {config_path}")
        return 1
    try:
        atuais = ler_lideres_atuais(texto)
    except tomllib.TOMLDecodeError as e:
        print(f"Arquivo de configuração inválido: {e}")
        return 1
    print("Baixando o leaderboard da Hyperliquid (mainnet)...")
    try:
        cands = ranquear(baixar())
        escolhidos = escolher(cands, fills_7d or _fills_7d_mainnet())
    except Exception as e:  # noqa: BLE001 - rede/API
        print(f"Falha ao consultar a Hyperliquid ({e}); config.toml não foi alterado. "
              "Tente de novo em alguns minutos.")
        return 1
    if not escolhidos:
        print("Nenhum líder passou no filtro; config.toml não foi alterado.")
        return 1
    enderecos = [c.endereco for c, _ in escolhidos]
    lista = list(zip(nomes(enderecos, atuais), enderecos))
    fatia = int(100 / len(lista) * 100) / 100  # soma nunca passa de 100%

    print(f"{len(cands)} candidatos passaram no filtro. Top {len(lista)} dos últimos 30 dias:")
    for (nome, end), (c, k) in zip(lista, escolhidos):
        marca = "fica  " if end in atuais else "entra "
        print(f"  {marca}{nome:<10} {end}  patrimônio US$ {c.patrimonio:>12,.0f}  "
              f"PnL 30d US$ {c.pnl_30d:>11,.0f} ({c.retorno * 100:.0f}%)  "
              f"fills 7d {k:>5}")
    saem = [(n, e) for e, n in atuais.items() if e not in enderecos]
    for nome, end in saem:
        print(f"  sai   {nome:<10} {end}")
    if saem:
        print("Na próxima partida, o bot fecha as posições copiadas de quem sai.")
    print(f"Cada líder fica com fatia de {fatia:g}%. Isto não é recomendação de investimento.")
    resposta = input_fn("Digite ATUALIZAR para gravar no config.toml: ")
    if resposta.strip() != "ATUALIZAR":
        print("Cancelado; config.toml não foi alterado.")
        return 1
    novo = reescrever(texto, lista, fatia, hoje())
    backup = config_path.with_name(config_path.name + ".bak")
    shutil.copyfile(config_path, backup)
    config_path.write_text(novo, encoding="utf-8")
    print(f"config.toml atualizado (cópia do anterior em {backup.name}). "
          "Reinicie o bot para usar os líderes novos.")
    return 0
