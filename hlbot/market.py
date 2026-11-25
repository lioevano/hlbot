"""Dados de mercado (metadados, preços médios) e estado dos líderes."""
from __future__ import annotations

import logging
import time

from hlbot.models import CoinInfo, LeaderState

log = logging.getLogger("hlbot.market")

META_TTL_S = 600.0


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
        return LeaderState(float(data["marginSummary"]["accountValue"]), positions, leverage)

    def leverage(self, address: str, coin: str) -> tuple[int, bool] | None:
        try:
            data = self._info.post(
                "/info", {"type": "activeAssetData", "user": address, "coin": coin})
            lev = data["leverage"]
            return int(lev["value"]), lev["type"] == "cross"
        except Exception as e:  # noqa: BLE001 - rede/formato inesperado
            log.warning("Falha ao consultar alavancagem de %s: %s", coin, e)
            return None
