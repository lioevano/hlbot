"""Comando `python -m hlbot lideres`: escolhe os 10 melhores líderes dos últimos 30 dias
no leaderboard público da Hyperliquid (mainnet) e reescreve os [[lideres]] do config.toml.

Filtro mecânico, não é recomendação de investimento:
- patrimônio entre US$100k e US$10M;
- PnL 30d > 0, PnL 7d >= 0 e PnL total > 0;
- volume 7d >= US$200k;
- giro 30d (volume 30d / patrimônio) entre 3x e 150x (exclui parados e market makers);
- ROI 30d entre 0 e 300% (ROI absurdo costuma ser distorção de depósito);
- no máximo 20 posições abertas;
- ordenado por PnL 30d / patrimônio (limitado a 100%) e depois por patrimônio.
"""
from __future__ import annotations

import json
import logging
import re
import shutil
import tomllib
import urllib.request
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Callable, Iterable

from hlbot.config import HTTP_TIMEOUT_S, MAX_LIDERES

log = logging.getLogger("hlbot.lideres")

LEADERBOARD_URL = "https://stats-data.hyperliquid.xyz/Mainnet/leaderboard"
PATRIMONIO_MIN = 100_000
PATRIMONIO_MAX = 10_000_000
VOLUME_7D_MIN = 200_000
GIRO_MIN, GIRO_MAX = 3, 150
ROI_30D_MAX = 3.0
MAX_POSICOES = 20
MAX_CONSULTAS = 120  # candidatos consultados no máximo para contar posições

CABECALHO = """\
# {n} líderes (máximo permitido pelo limite de WebSocket da API), escolhidos em {dia}
# por filtro mecânico do leaderboard público (`python -m hlbot lideres`) — NÃO é
# recomendação de investimento.
# Filtro: patrimônio US$100k–10M; PnL 30d > 0, 7d >= 0 e total > 0; volume 7d >= US$200k;
# giro 30d entre 3x e 150x (exclui parados e market makers); ROI 30d plausível (< 300%);
# até 20 posições; ordenado por PnL 30d / patrimônio e depois por patrimônio.
"""


@dataclass(frozen=True)
class Candidato:
    endereco: str
    patrimonio: float
    pnl_30d: float
    volume_30d: float
    volume_7d: float

    @property
    def score(self) -> float:
        return min(self.pnl_30d / self.patrimonio, 1.0)

    @property
    def giro(self) -> float:
        return self.volume_30d / self.patrimonio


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
            vol30, pnl30, roi30 = _janela(r, "month")
            _, pnl_total, _ = _janela(r, "allTime")
            endereco = str(r["ethAddress"]).lower()
        except (KeyError, TypeError, ValueError):
            continue
        if not re.fullmatch(r"0x[0-9a-f]{40}", endereco):
            continue
        if not PATRIMONIO_MIN <= pl <= PATRIMONIO_MAX:
            continue
        if pnl30 <= 0 or pnl7 < 0 or pnl_total <= 0 or vol7 < VOLUME_7D_MIN:
            continue
        if not GIRO_MIN <= vol30 / pl <= GIRO_MAX:
            continue
        if not 0 < roi30 < ROI_30D_MAX:
            continue
        out.append(Candidato(endereco, pl, pnl30, vol30, vol7))
    out.sort(key=lambda c: (c.score, c.patrimonio), reverse=True)
    return out


def escolher(cands: list[Candidato], num_posicoes: Callable[[str], int],
             n: int = MAX_LIDERES) -> list[tuple[Candidato, int]]:
    """Os n primeiros com até MAX_POSICOES posições (falha na consulta: pula)."""
    out = []
    for c in cands[:MAX_CONSULTAS]:
        try:
            k = num_posicoes(c.endereco)
        except Exception:  # noqa: BLE001 - rede/API: pula o candidato
            log.warning("Falha ao consultar %s; pulando", c.endereco)
            continue
        if k <= MAX_POSICOES:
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


def _num_posicoes_mainnet() -> Callable[[str], int]:
    from hyperliquid.info import Info
    from hyperliquid.utils.constants import MAINNET_API_URL

    info = Info(MAINNET_API_URL, skip_ws=True, timeout=HTTP_TIMEOUT_S)
    return lambda end: len(info.user_state(end).get("assetPositions", []))


def atualizar(config_path: Path = Path("config.toml"),
              baixar: Callable[[], list[dict]] = baixar_leaderboard,
              num_posicoes: Callable[[str], int] | None = None,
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
        escolhidos = escolher(cands, num_posicoes or _num_posicoes_mainnet())
    except Exception as e:  # noqa: BLE001 - rede/API
        print(f"Falha ao consultar o leaderboard: {e}")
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
              f"PnL 30d US$ {c.pnl_30d:>11,.0f} ({c.score * 100:.0f}%)  "
              f"giro {c.giro:.0f}x  posições {k}")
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
