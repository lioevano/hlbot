"""Executores de ordens: simulação (papel) e real (Hyperliquid)."""
from __future__ import annotations

import logging
from typing import Protocol

from hlbot.market import EquityReader
from hlbot.models import AccountState, CoinInfo, OrderIntent, OrderResult
from hlbot.rounding import round_price
from hlbot.store import Store

log = logging.getLogger("hlbot.executor")


class Executor(Protocol):
    def account(self) -> AccountState: ...
    def set_leverage(self, coin: str, leverage: int, is_cross: bool) -> bool: ...
    def send(self, intent: OrderIntent, mid: float, coin_info: CoinInfo) -> OrderResult: ...


class SimExecutor:
    def __init__(self, store: Store, capital: float, market, slippage_pct: float,
                 taxa_pct: float):
        self.store = store
        self.market = market
        self.slippage_pct = slippage_pct
        self.taxa_pct = taxa_pct
        cash, positions = store.load_sim()
        self.cash = capital if cash is None else cash
        self.positions: dict[str, tuple[float, float]] = dict(positions)

    def account(self) -> AccountState:
        equity = self.cash
        for coin, (size, entry) in self.positions.items():
            mid = self.market.mid(coin)
            equity += size * ((mid if mid is not None else entry) - entry)
        return AccountState(equity, {c: s for c, (s, _) in self.positions.items()})

    def set_leverage(self, coin: str, leverage: int, is_cross: bool) -> bool:
        log.info("[sim] alavancagem %s: %dx (%s)", coin, leverage,
                 "cross" if is_cross else "isolada")
        return True

    def send(self, intent: OrderIntent, mid: float, coin_info: CoinInfo) -> OrderResult:
        pos, entry = self.positions.get(intent.coin, (0.0, 0.0))
        sign = 1.0 if intent.is_buy else -1.0
        sz = intent.sz
        if intent.reduce_only:
            # só reduz: precisa haver posição de sinal oposto; nunca inverte
            sz = min(sz, abs(pos)) if pos * sign < 0 else 0.0
        if sz <= 0:
            return OrderResult(False, 0.0, None, "nada a reduzir")
        px = mid * (1 + sign * self.slippage_pct / 100)
        delta = sign * sz
        pnl = 0.0
        new = pos + delta
        if pos == 0 or pos * delta > 0:
            entry = (abs(pos) * entry + sz * px) / abs(new)
        else:
            closed = min(sz, abs(pos))
            pnl = closed * (px - entry) * (1 if pos > 0 else -1)
            if abs(new) < 1e-12:
                new = 0.0
            elif new * pos < 0:  # inverteu: o restante abre ao preço da execução
                entry = px
        self.cash += pnl - sz * px * self.taxa_pct / 100
        if new == 0.0:
            self.positions.pop(intent.coin, None)
        else:
            self.positions[intent.coin] = (new, entry)
        self.store.save_sim(self.cash, self.positions)
        return OrderResult(True, sz, px, None)


class LiveExecutor:
    def __init__(self, exchange, info, account_address: str, slippage_max_pct: float):
        self.exchange = exchange
        self.info = info
        self.account_address = account_address
        self.slippage_max_pct = slippage_max_pct
        self._equity = EquityReader(info)

    def account(self) -> AccountState:
        data = self.info.user_state(self.account_address)
        positions = {}
        for ap in data.get("assetPositions", []):
            p = ap["position"]
            szi = float(p["szi"])
            if szi != 0:
                positions[p["coin"]] = szi
        return AccountState(self._equity.equity(self.account_address, data), positions)

    def set_leverage(self, coin: str, leverage: int, is_cross: bool) -> bool:
        try:
            resp = self.exchange.update_leverage(leverage, coin, is_cross)
        except Exception as e:  # noqa: BLE001
            log.warning("Falha ao ajustar alavancagem de %s: %s", coin, e)
            return False
        ok = isinstance(resp, dict) and resp.get("status") == "ok"
        if not ok:
            log.warning("Alavancagem de %s recusada: %s", coin, resp)
        return ok

    def send(self, intent: OrderIntent, mid: float, coin_info: CoinInfo) -> OrderResult:
        sign = 1 if intent.is_buy else -1
        px = round_price(mid * (1 + sign * self.slippage_max_pct / 100), coin_info.sz_decimals)
        try:
            resp = self.exchange.order(intent.coin, intent.is_buy, intent.sz, px,
                                       {"limit": {"tif": "Ioc"}}, intent.reduce_only)
        except Exception as e:  # noqa: BLE001 - erros de rede/SDK
            log.warning("Exceção ao enviar ordem de %s: %s", intent.coin, e)
            return OrderResult(False, 0.0, None, str(e))
        return self._interpretar(resp)

    @staticmethod
    def _interpretar(resp) -> OrderResult:
        try:
            if resp.get("status") != "ok":
                return OrderResult(False, 0.0, None, f"resposta: {resp.get('response')}", resp)
            st = resp["response"]["data"]["statuses"][0]
            if "filled" in st:
                f = st["filled"]
                return OrderResult(True, float(f["totalSz"]), float(f["avgPx"]), None, resp)
            if "error" in st:
                return OrderResult(False, 0.0, None, str(st["error"]), resp)
            return OrderResult(False, 0.0, None, f"status inesperado: {st}", resp)
        except (KeyError, IndexError, TypeError, AttributeError, ValueError) as e:
            return OrderResult(False, 0.0, None, f"resposta inválida: {e}", resp)


def make_live_executor(settings) -> LiveExecutor:
    if settings.mode == "simulacao":
        raise RuntimeError("Executor real não pode ser criado em modo simulação.")
    from eth_account import Account
    from hyperliquid.exchange import Exchange
    from hyperliquid.info import Info

    from hlbot.config import HTTP_TIMEOUT_S

    wallet = Account.from_key(settings.secret_key)
    exchange = Exchange(wallet, settings.exec_url, account_address=settings.account_address,
                        timeout=HTTP_TIMEOUT_S)
    info = Info(settings.exec_url, skip_ws=True, timeout=HTTP_TIMEOUT_S)
    return LiveExecutor(exchange, info, settings.account_address,
                        settings.execucao.slippage_max_pct)


def make_executor(settings, store: Store, market) -> Executor:
    if settings.mode == "simulacao":
        ex = settings.execucao
        return SimExecutor(store, settings.capital_simulacao_usd, market,
                           ex.sim_slippage_pct, ex.sim_taxa_pct)
    return make_live_executor(settings)
