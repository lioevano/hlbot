"""Carregamento e validação da configuração (config.toml + variáveis de ambiente)."""
from __future__ import annotations

import os
import re
import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal, Mapping

from dotenv import load_dotenv
from hyperliquid.utils.constants import MAINNET_API_URL, TESTNET_API_URL

Mode = Literal["simulacao", "testnet", "mainnet"]
MODOS = ("simulacao", "testnet", "mainnet")
MAX_LIDERES = 10
_RE_ENDERECO = re.compile(r"^0x[0-9a-fA-F]{40}$")


class ConfigError(Exception):
    """Erro de configuração (mensagem em português)."""


@dataclass(frozen=True)
class Leader:
    nome: str
    endereco: str
    fatia_pct: float


@dataclass(frozen=True)
class RiskConfig:
    teto_alavancagem_moeda: float
    teto_alavancagem_conta: float
    stop_diario_pct: float
    moedas_permitidas: frozenset[str]
    moedas_bloqueadas: frozenset[str]

    def moeda_permitida(self, coin: str) -> bool:
        if coin in self.moedas_bloqueadas:
            return False
        return not self.moedas_permitidas or coin in self.moedas_permitidas


@dataclass(frozen=True)
class ExecConfig:
    slippage_max_pct: float
    reconcile_s: float
    sim_slippage_pct: float
    sim_taxa_pct: float


@dataclass(frozen=True)
class Settings:
    mode: Mode
    account_address: str | None
    secret_key: str | None = field(repr=False)
    lideres: tuple[Leader, ...]
    risco: RiskConfig
    execucao: ExecConfig
    capital_simulacao_usd: float
    db_path: Path
    log_dir: Path

    @property
    def exec_url(self) -> str | None:
        if self.mode == "testnet":
            return TESTNET_API_URL
        if self.mode == "mainnet":
            return MAINNET_API_URL
        return None

    @property
    def leader_url(self) -> str:
        return MAINNET_API_URL


def _secao(dados: dict, nome: str) -> dict:
    valor = dados.get(nome)
    if not isinstance(valor, dict):
        raise ConfigError(f"Seção [{nome}] ausente no arquivo de configuração.")
    return valor


def _numero(secao: dict, chave: str, nome_secao: str) -> float:
    valor = secao.get(chave)
    if isinstance(valor, bool) or not isinstance(valor, (int, float)):
        raise ConfigError(f"[{nome_secao}] '{chave}' ausente ou não numérico.")
    return float(valor)


def _moedas(secao: dict, chave: str) -> frozenset[str]:
    valor = secao.get(chave, [])
    if not isinstance(valor, list) or not all(isinstance(m, str) for m in valor):
        raise ConfigError(f"[risco] '{chave}' deve ser uma lista de textos.")
    return frozenset(valor)


def _ler_lideres(dados: dict) -> tuple[Leader, ...]:
    brutos = dados.get("lideres", [])
    if not isinstance(brutos, list) or not brutos:
        raise ConfigError("Defina ao menos um líder em [[lideres]].")
    if len(brutos) > MAX_LIDERES:
        raise ConfigError(f"No máximo {MAX_LIDERES} líderes são permitidos.")
    lideres = []
    for i, item in enumerate(brutos, 1):
        nome = item.get("nome")
        endereco = item.get("endereco")
        fatia = item.get("fatia_pct")
        if not isinstance(nome, str) or not nome:
            raise ConfigError(f"Líder #{i}: 'nome' ausente.")
        if not isinstance(endereco, str) or not _RE_ENDERECO.match(endereco):
            raise ConfigError(f"Líder '{nome}': endereço inválido (esperado 0x + 40 hex).")
        if isinstance(fatia, bool) or not isinstance(fatia, (int, float)) or not 0 < fatia <= 100:
            raise ConfigError(f"Líder '{nome}': 'fatia_pct' deve estar entre 0 e 100.")
        lideres.append(Leader(nome, endereco, float(fatia)))
    if sum(l.fatia_pct for l in lideres) > 100 + 1e-9:
        raise ConfigError("A soma das fatias dos líderes passa de 100%.")
    return tuple(lideres)


def load_settings(
    config_path: Path = Path("config.toml"),
    env: Mapping[str, str] | None = None,
) -> Settings:
    if env is None:
        load_dotenv()
        env = os.environ

    mode = env.get("MODE") or "simulacao"
    if mode not in MODOS:
        raise ConfigError(f"MODE inválido: '{mode}'. Use simulacao, testnet ou mainnet.")

    rede = env.get("HL_NETWORK")
    if rede:
        rede = rede.strip().lower()
        if rede not in ("testnet", "mainnet"):
            raise ConfigError(f"HL_NETWORK inválido: '{rede}'. Use testnet ou mainnet.")
        if mode != "simulacao" and rede != mode:
            raise ConfigError(f"HL_NETWORK ('{rede}') diverge de MODE ('{mode}').")

    conta = env.get("HL_ACCOUNT_ADDRESS") or None
    segredo = env.get("HL_API_SECRET_KEY") or None
    if mode != "simulacao":
        if not conta or not segredo:
            raise ConfigError(
                f"O modo {mode} exige HL_ACCOUNT_ADDRESS e HL_API_SECRET_KEY."
            )
        if not _RE_ENDERECO.match(conta):
            raise ConfigError("HL_ACCOUNT_ADDRESS inválido (esperado 0x + 40 hex).")

    try:
        with open(config_path, "rb") as f:
            dados = tomllib.load(f)
    except FileNotFoundError:
        raise ConfigError(f"Arquivo de configuração não encontrado: {config_path}") from None
    except tomllib.TOMLDecodeError as e:
        raise ConfigError(f"Arquivo de configuração inválido: {e}") from None

    risco = _secao(dados, "risco")
    execucao = _secao(dados, "execucao")
    capital = _secao(dados, "capital")

    return Settings(
        mode=mode,  # type: ignore[arg-type]
        account_address=conta,
        secret_key=segredo,
        lideres=_ler_lideres(dados),
        risco=RiskConfig(
            teto_alavancagem_moeda=_numero(risco, "teto_alavancagem_moeda", "risco"),
            teto_alavancagem_conta=_numero(risco, "teto_alavancagem_conta", "risco"),
            stop_diario_pct=_numero(risco, "stop_diario_pct", "risco"),
            moedas_permitidas=_moedas(risco, "moedas_permitidas"),
            moedas_bloqueadas=_moedas(risco, "moedas_bloqueadas"),
        ),
        execucao=ExecConfig(
            slippage_max_pct=_numero(execucao, "slippage_max_pct", "execucao"),
            reconcile_s=float(execucao.get("reconcile_s", 10)),
            sim_slippage_pct=_numero(execucao, "sim_slippage_pct", "execucao"),
            sim_taxa_pct=_numero(execucao, "sim_taxa_pct", "execucao"),
        ),
        capital_simulacao_usd=_numero(capital, "simulacao_usd", "capital"),
        db_path=Path("data") / f"hlbot-{mode}.db",
        log_dir=Path("logs"),
    )
