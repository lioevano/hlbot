"""Modelos de dados do bot."""
from dataclasses import dataclass
from enum import Enum


class LegState(str, Enum):
    SEGUINDO = "seguindo"
    IGNORADA = "ignorada_ate_zerar"


class Source(str, Enum):
    WS = "ws"
    RECONCILE = "reconcile"
    STARTUP = "startup"


@dataclass
class Leg:
    """Perna: um (líder, moeda). side é +1/-1; alvo = leader_pos * ratio (com sinal)."""
    leader: str
    coin: str
    state: LegState
    side: int
    ratio: float
    leader_pos: float
    reason: str | None = None


@dataclass(frozen=True)
class CoinInfo:
    coin: str
    sz_decimals: int
    max_leverage: int
    only_isolated: bool


@dataclass(frozen=True)
class Decision:
    leader: str
    coin: str
    action: str  # "seguir" | "ajustar" | "ignorar" | "zerar" | "remover"
    reason: str
    detail: str = ""


@dataclass(frozen=True)
class OrderIntent:
    coin: str
    is_buy: bool
    sz: float
    reduce_only: bool
    increase: bool


@dataclass(frozen=True)
class OrderResult:
    ok: bool
    filled_sz: float
    avg_px: float | None
    error: str | None
    raw: object = None


@dataclass
class AccountState:
    equity: float
    positions: dict[str, float]  # tamanho com sinal


@dataclass(frozen=True)
class LeaderState:
    equity: float
    positions: dict[str, float]
    leverage: dict[str, tuple[int, bool]]  # coin -> (valor, is_cross)
