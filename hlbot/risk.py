"""Travas de risco: tetos de exposição e stop diário (dia em UTC)."""
from __future__ import annotations

import math
from datetime import date, datetime, timezone

from hlbot.config import RiskConfig


def coin_cap_notional(cfg: RiskConfig, fatia_pct: float, account_equity: float) -> float:
    """Teto de notional por moeda para a fatia de um líder."""
    return cfg.teto_alavancagem_moeda * fatia_pct / 100 * account_equity


def account_room_notional(cfg: RiskConfig, account_equity: float, total_notional_now: float) -> float:
    """Espaço restante de notional na conta (nunca negativo)."""
    return max(0.0, cfg.teto_alavancagem_conta * account_equity - total_notional_now)


def _dia_utc(now: datetime) -> date:
    return now.astimezone(timezone.utc).date()


class DailyStop:
    """Stop diário: dispara quando o patrimônio cai ao limite da referência do dia.

    `update` antes de `start` levanta RuntimeError; `start` com referência não
    positiva/não finita levanta ValueError; `update` com patrimônio não finito
    não dispara nem troca a referência.
    """

    def __init__(self, pct: float) -> None:
        self._pct = pct
        self._day: date | None = None
        self._ref: float | None = None

    def start(self, equity: float, now: datetime) -> None:
        if not math.isfinite(equity) or equity <= 0:
            raise ValueError(f"Referência do stop inválida: {equity!r}")
        self._day = _dia_utc(now)
        self._ref = equity

    def update(self, equity: float, now: datetime) -> bool:
        if self._day is None or self._ref is None:
            raise RuntimeError("DailyStop.update chamado antes de start.")
        if not math.isfinite(equity):
            return False
        hoje = _dia_utc(now)
        if hoje != self._day:
            self._day = hoje
            self._ref = equity
            return False
        return equity <= self._ref * (1 - self._pct / 100)

    @property
    def day(self) -> date:
        if self._day is None:
            raise RuntimeError("DailyStop não iniciado.")
        return self._day

    @property
    def ref_equity(self) -> float:
        if self._ref is None:
            raise RuntimeError("DailyStop não iniciado.")
        return self._ref
