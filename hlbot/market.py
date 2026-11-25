"""Dados de mercado (metadados, preços médios) e estado dos líderes."""
from __future__ import annotations

import logging
import time
from typing import Callable

from hlbot.models import CoinInfo, LeaderState

log = logging.getLogger("hlbot.market")

META_TTL_S = 600.0
ABSTRACTION_TTL_S = 600.0


def _unificada(abstraction: str | None) -> bool:
    a = (abstraction or "").lower()
    return "unified" in a or "portfolio" in a


def _spot_usdc(spot_state: dict | None) -> float:
    for b in (spot_state or {}).get("balances", []):
        if b.get("coin") == "USDC":
            return float(b.get("total", 0.0))
    return 0.0


def account_equity(perp_state: dict, spot_state: dict | None,
                   abstraction: str | None) -> float:
    """Patrimônio da conta.

    Conta comum: accountValue dos perps. Conta unificada/portfolio margin: o USDC spot
    é a garantia dos perps e já inclui a margem em uso, e o accountValue dos perps é
    margem + PnL aberto; então patrimônio = USDC spot + (accountValue − margem usada).
    Somar os dois inteiros contava a margem duas vezes (stop falso na mainnet em
    2026-11-25).
    """
    ms = perp_state["marginSummary"]
    perps = float(ms["accountValue"])
    if not _unificada(abstraction):
        return perps
    margem = float(ms.get("totalMarginUsed", 0.0))
    return _spot_usdc(spot_state) + perps - margem


class AbstractionUnavailable(Exception):
    """Abstração da conta ilegível e sem valor anterior: o patrimônio não é confiável."""


class EquityReader:
    """Calcula o patrimônio de um endereço, guardando a abstração da conta por 10 min.

    Falha na consulta da abstração: reusa o último valor conhecido (mesmo vencido);
    sem nenhum, levanta AbstractionUnavailable para quem chama pular o ciclo.
    """

    def __init__(self, info, clock: Callable[[], float] = time.monotonic):
        self._info = info
        self._clock = clock
        self._cache: dict[str, tuple[str, float]] = {}
        self._aviso: dict[str, float] = {}

    def _avisar(self, address: str, agora: float, msg: str, *args) -> None:
        ultimo = self._aviso.get(address)
        if ultimo is None or agora - ultimo > ABSTRACTION_TTL_S:
            self._aviso[address] = agora
            log.warning(msg, *args)
        else:
            log.debug(msg, *args)

    def abstraction(self, address: str) -> str:
        hit = self._cache.get(address)
        agora = self._clock()
        if hit is not None and agora - hit[1] <= ABSTRACTION_TTL_S:
            return hit[0]
        try:
            valor = str(self._info.query_user_abstraction_state(address))
        except Exception as e:  # noqa: BLE001 - rede/formato inesperado
            if hit is None:
                self._avisar(address, agora, "Falha ao consultar a abstração da conta %s: "
                             "%s; patrimônio não lido", address, e)
                raise AbstractionUnavailable(
                    f"abstração da conta {address} indisponível: {e}") from e
            self._avisar(address, agora, "Falha ao consultar a abstração da conta %s: %s; "
                         "usando a anterior (%s)", address, e, hit[0])
            return hit[0]
        self._cache[address] = (valor, agora)
        return valor

    def equity(self, address: str, perp_state: dict) -> float:
        abstraction = self.abstraction(address)
        spot = self._info.spot_user_state(address) if _unificada(abstraction) else None
        valor = account_equity(perp_state, spot, abstraction)
        if log.isEnabledFor(logging.DEBUG):
            ms = perp_state["marginSummary"]
            log.debug("Patrimônio de %s: USDC spot %s + perps %s - margem %s "
                      "(abstração %s) = %s", address,
                      _spot_usdc(spot) if spot is not None else "-", ms["accountValue"],
                      ms.get("totalMarginUsed", "-"), abstraction, valor)
        return valor


class MarketData:
    def __init__(self, info):
        self._info = info
        self._coins: dict[str, CoinInfo] = {}
        self._meta_ts: float | None = None
        self._mids: dict[str, float] = {}

    def _reload_meta(self) -> None:
        universe = self._info.meta()["universe"]
        coins = {}
        for u in universe:
            if u.get("isDelisted"):
                continue
            coins[u["name"]] = CoinInfo(
                u["name"], int(u["szDecimals"]), int(u["maxLeverage"]),
                bool(u.get("onlyIsolated", False)))
        self._coins = coins
        self._meta_ts = time.monotonic()

    def coin_info(self, coin: str) -> CoinInfo | None:
        if self._meta_ts is None or time.monotonic() - self._meta_ts > META_TTL_S:
            self._reload_meta()
        return self._coins.get(coin)

    def refresh_mids(self) -> None:
        self._mids = {c: float(p) for c, p in self._info.all_mids().items()}

    def mid(self, coin: str) -> float | None:
        return self._mids.get(coin)


class LeaderSource:
    def __init__(self, info):
        self._info = info
        self._equity = EquityReader(info)

    def state(self, address: str) -> LeaderState:
        data = self._info.user_state(address)
        positions: dict[str, float] = {}
        leverage: dict[str, tuple[int, bool]] = {}
        for ap in data.get("assetPositions", []):
            p = ap["position"]
            szi = float(p["szi"])
            if szi == 0:
                continue
            positions[p["coin"]] = szi
            lev = p.get("leverage")
            if lev:
                leverage[p["coin"]] = (int(lev["value"]), lev["type"] == "cross")
        return LeaderState(self._equity.equity(address, data), positions, leverage)

    def leverage(self, address: str, coin: str) -> tuple[int, bool] | None:
        try:
            data = self._info.post(
                "/info", {"type": "activeAssetData", "user": address, "coin": coin})
            lev = data["leverage"]
            return int(lev["value"]), lev["type"] == "cross"
        except Exception as e:  # noqa: BLE001 - rede/formato inesperado
            log.warning("Falha ao consultar alavancagem de %s: %s", coin, e)
            return None
