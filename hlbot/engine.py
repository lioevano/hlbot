"""Engine: pernas (líder, moeda), alvos da conta e plano de ordem. Lógica pura, sem I/O."""
from __future__ import annotations

import math
from dataclasses import dataclass, replace
from decimal import ROUND_UP, Decimal
from typing import Sequence

from hlbot.config import Leader, RiskConfig
from hlbot.models import CoinInfo, Decision, Leg, LegState, OrderIntent, Source
from hlbot.risk import account_room_notional, coin_cap_notional
from hlbot.rounding import round_size

MIN_NOTIONAL = 10.0
EPS = 1e-12

Key = tuple[str, str]


@dataclass
class Ctx:
    """Contexto de uma mudança.

    coin_info=None: moeda indisponível na rede de execução.
    total_notional_now: Σ|alvo × px| de todas as moedas antes desta mudança.
    """
    account_equity: float
    leader_equity: float
    px: float
    coin_info: CoinInfo | None
    total_notional_now: float


def _is_zero(x: float) -> bool:
    return abs(x) < EPS


def _trunc(x: float, sz_decimals: int) -> float:
    """Trunca para sz_decimals depois de limpar ruído de float (0.7-0.4 = 0.2999...)."""
    return round_size(round(x, 9), sz_decimals)


def _sign(x: float) -> int:
    if _is_zero(x):
        return 0
    return 1 if x > 0 else -1


class Engine:
    def __init__(
        self,
        risk: RiskConfig,
        leaders: Sequence[Leader],
        legs: dict[Key, Leg] | None = None,
    ) -> None:
        self._risk = risk
        self._leaders = {l.nome: l for l in leaders}
        self._legs: dict[Key, Leg] = {k: replace(v) for k, v in (legs or {}).items()}
        self._dirty: set[Key] = set()
        self._removed: set[Key] = set()
        # bancos antigos: "ignorada até zerar" passa a ser seguindo com tamanho 0
        for key, leg in self._legs.items():
            if leg.state == LegState.IGNORADA:
                leg.state = LegState.SEGUINDO
                leg.ratio = 0.0
                self._dirty.add(key)

    # ---------- consultas ----------

    def target(self, coin: str) -> float:
        total = sum(
            l.leader_pos * l.ratio
            for l in self._legs.values()
            if l.coin == coin and l.state == LegState.SEGUINDO
        )
        return 0.0 if _is_zero(total) else total

    def coins(self) -> set[str]:
        return {l.coin for l in self._legs.values() if l.state == LegState.SEGUINDO}

    def legs_for(self, coin: str) -> list[Leg]:
        return [replace(l) for l in self._legs.values() if l.coin == coin]

    def all_legs(self) -> list[Leg]:
        return [replace(l) for l in self._legs.values()]

    def dirty_legs(self) -> list[Leg]:
        out = [replace(self._legs[k]) for k in sorted(self._dirty) if k in self._legs]
        self._dirty.clear()
        return out

    def removed_legs(self) -> list[Key]:
        out = sorted(self._removed)
        self._removed.clear()
        return out

    # ---------- mutações internas (sempre registradas) ----------

    def _put(self, leg: Leg) -> None:
        key = (leg.leader, leg.coin)
        self._legs[key] = leg
        self._dirty.add(key)
        self._removed.discard(key)

    def _touch(self, leg: Leg) -> None:
        self._dirty.add((leg.leader, leg.coin))

    def _remove(self, key: Key) -> None:
        if self._legs.pop(key, None) is not None:
            self._removed.add(key)
            self._dirty.discard(key)

    # ---------- eventos ----------

    def on_leader_change(
        self, leader: str, coin: str, new_pos: float, source: Source, ctx: Ctx
    ) -> list[Decision]:
        if leader not in self._leaders:
            raise ValueError(f"Líder desconhecido: '{leader}'.")
        key = (leader, coin)
        leg = self._legs.get(key)
        new_side = _sign(new_pos)

        if leg is None:
            if new_side == 0:
                return []
            return [self._open(leader, coin, new_pos, source, ctx)]

        old = leg.leader_pos
        old_side = _sign(old) or leg.side

        if new_side == 0:
            self._remove(key)
            return [Decision(leader, coin, "zerar", "zeragem", "líder zerou")]

        if _is_zero(leg.ratio) and (new_pos != old or source == Source.STARTUP):
            # perna em 0 (stop, fechar, conflito, não executada...): entra na posição
            # atual do líder na próxima mudança dele ou na partida
            self._remove(key)
            return [self._open(leader, coin, new_pos, source, ctx)]

        if new_side != old_side:
            old_notional = abs(old * leg.ratio) * ctx.px
            self._remove(key)
            return [self._open(leader, coin, new_pos, source, ctx, freed_notional=old_notional)]

        if abs(new_pos) < abs(old):
            leg.leader_pos = new_pos
            self._touch(leg)
            return [Decision(leader, coin, "ajustar", "reducao", f"{old} -> {new_pos}")]

        if abs(new_pos) == abs(old):
            return []

        # aumento
        current = abs(old) * leg.ratio
        if source != Source.WS:
            leg.ratio = current / abs(new_pos)
            leg.leader_pos = new_pos
            self._touch(leg)
            return [Decision(leader, coin, "ajustar", "aumento_perdido", "aumento visto fora do WS; não persegue")]

        skip = self._skip_reason(coin, new_side, ctx)
        if skip is not None:
            leg.ratio = current / abs(new_pos)
            leg.leader_pos = new_pos
            self._touch(leg)
            return [Decision(leader, coin, "ajustar", "aumento_pulado", skip)]

        fatia = self._leaders[leader].fatia_pct
        fresh_ratio = fatia / 100 * ctx.account_equity / ctx.leader_equity
        desired = (abs(new_pos) - abs(old)) * fresh_ratio
        allowed, cut = desired, ""
        if ctx.px > 0:
            cap_units = coin_cap_notional(self._risk, fatia, ctx.account_equity) / ctx.px - current
            room_units = account_room_notional(
                self._risk, ctx.account_equity, ctx.total_notional_now
            ) / ctx.px
            if cap_units < allowed:
                allowed, cut = cap_units, "teto_moeda"
            if room_units < allowed:
                allowed, cut = room_units, "teto_conta"
        else:
            allowed, cut = 0.0, "preco_invalido"
        allowed = max(0.0, allowed)
        leg.ratio = (current + allowed) / abs(new_pos)
        leg.leader_pos = new_pos
        self._touch(leg)
        detail = f"acréscimo {allowed:g} de {desired:g}" + (f" (cortado: {cut})" if cut else "")
        return [Decision(leader, coin, "ajustar", "aumento", detail)]

    def _skip_reason(self, coin: str, side: int, ctx: Ctx) -> str | None:
        """Motivo para não copiar um acréscimo agora (None = pode copiar)."""
        if ctx.coin_info is None:
            return "moeda_indisponivel"
        if not self._risk.moeda_permitida(coin):
            return "moeda_bloqueada"
        if not (ctx.leader_equity > 0 and ctx.account_equity > 0):
            return "patrimonio_invalido"
        if not ctx.px > 0:
            return "preco_invalido"
        current_side = _sign(self.target(coin))
        if current_side != 0 and current_side != side:
            return "conflito"
        return None

    def _open(
        self,
        leader: str,
        coin: str,
        new_pos: float,
        source: Source,
        ctx: Ctx,
        freed_notional: float = 0.0,
    ) -> Decision:
        side = _sign(new_pos)

        def zero(reason: str) -> Decision:
            # abertura não copiada: a perna segue com tamanho 0 e copia os próximos aumentos
            self._put(Leg(leader, coin, LegState.SEGUINDO, side, 0.0, new_pos, reason))
            return Decision(leader, coin, "acompanhar", reason,
                            "tamanho 0; entra na posição atual na próxima mudança do líder")

        skip = self._skip_reason(coin, side, ctx)
        if skip is not None:
            return zero(skip)

        fatia = self._leaders[leader].fatia_pct
        ratio = fatia / 100 * ctx.account_equity / ctx.leader_equity
        desired = abs(new_pos) * ratio
        cap_units = coin_cap_notional(self._risk, fatia, ctx.account_equity) / ctx.px
        room_units = account_room_notional(
            self._risk, ctx.account_equity, max(0.0, ctx.total_notional_now - freed_notional)
        ) / ctx.px
        size, cut = desired, ""
        if cap_units < size:
            size, cut = cap_units, "teto_moeda"
        if room_units < size:
            size, cut = room_units, "teto_conta"
        # só o tamanho enviável (arredondado a szDecimals) conta; a perna é gravada com ele.
        # Abaixo do mínimo a perna guarda o tamanho e a ordem sai quando o acumulado passar.
        size = _trunc(max(0.0, size), ctx.coin_info.sz_decimals)
        self._put(Leg(leader, coin, LegState.SEGUINDO, side, size / abs(new_pos), new_pos))
        detail = f"tamanho {size:g} de {desired:g}" + (f" (cortado: {cut})" if cut else "")
        if size * ctx.px < MIN_NOTIONAL:
            detail += f"; abaixo de US${MIN_NOTIONAL:g}, acumula"
        motivo = "abertura" if source == Source.WS else "entrada_posicao_atual"
        return Decision(leader, coin, "seguir", motivo, detail)

    def shrink_to_actual(
        self, coin: str, actual: float, leader: str | None = None
    ) -> list[Decision]:
        """Reduz o alvo ao que existe (regra "nunca completar").

        Com `leader`, a falta sai só da perna desse líder (o aumento que falhou);
        sem ele (conferência), todas as pernas da moeda encolhem na mesma proporção.
        """
        tgt = self.target(coin)
        if _is_zero(tgt) or abs(actual) >= abs(tgt):
            return []
        if not _is_zero(actual) and _sign(actual) != _sign(tgt):
            return []
        out: list[Decision] = []
        if leader is not None:
            leg = self._legs.get((leader, coin))
            if (leg is not None and leg.state == LegState.SEGUINDO
                    and _sign(leg.leader_pos * leg.ratio) == _sign(tgt)):
                shortfall = abs(tgt) - abs(actual)
                leg_size = abs(leg.leader_pos) * leg.ratio
                new_size = leg_size - shortfall
                if new_size <= EPS:
                    leg.ratio = 0.0
                    leg.reason = "nao_executado"
                    out.append(Decision(leader, coin, "acompanhar", "nao_executado",
                                        "aumento não executado; tamanho 0"))
                else:
                    leg.ratio = new_size / abs(leg.leader_pos)
                    out.append(Decision(leader, coin, "ajustar", "execucao_parcial",
                                        f"perna {leg_size:g} -> {new_size:g}"))
                self._touch(leg)
                tgt = self.target(coin)
                if _is_zero(tgt) or abs(actual) >= abs(tgt) - EPS:
                    return out
            # falta maior que a perna do líder (ou perna ausente): resto proporcional
        factor = 0.0 if _is_zero(actual) else abs(actual) / abs(tgt)
        for leg in self._legs.values():
            if leg.coin != coin or leg.state != LegState.SEGUINDO:
                continue
            if _is_zero(leg.ratio):
                continue
            if factor == 0.0:
                leg.ratio = 0.0
                leg.reason = "nao_executado"
                out.append(Decision(leg.leader, coin, "acompanhar", "nao_executado",
                                    "aumento não executado; tamanho 0"))
            else:
                leg.ratio *= factor
                out.append(Decision(leg.leader, coin, "ajustar", "execucao_parcial", f"fator {factor:g}"))
            self._touch(leg)
        return out

    def drop_leg(self, leader: str, coin: str) -> None:
        """Remove a perna sem decisão (ex.: líder que saiu da configuração)."""
        self._remove((leader, coin))

    def zerar_pernas(self, reason: str) -> None:
        """Todas as pernas ficam com tamanho 0; voltam a entrar na posição atual do líder
        na próxima mudança dele ou na próxima partida."""
        for leg in self._legs.values():
            leg.ratio = 0.0
            leg.reason = reason
            self._touch(leg)


def _ceil(x: float, sz_decimals: int) -> float:
    q = Decimal(1).scaleb(-sz_decimals)
    return float(Decimal(repr(round(x, 9))).quantize(q, rounding=ROUND_UP))


def plan_order(
    coin: str, target: float, actual: float, px: float, sz_decimals: int,
    arredondar_min: float = 0.0, max_notional: float = math.inf, slip: float = 0.0,
) -> OrderIntent | None:
    """Ordem para levar a posição real (`actual`) ao `target`.

    arredondar_min > 0: um aumento entre arredondar_min e US$10 sobe para o mínimo de
    US$10 (no preço-limite com `slip`), se a posição final couber em `max_notional`
    (tetos de moeda e conta). Só o colchão de slippage e um passo de tamanho podem
    passar do teto. Reduções nunca arredondam; a sobra fica até o líder mudar.
    """
    delta = _trunc(target - actual, sz_decimals)
    if delta == 0:
        return None
    if _is_zero(target):
        sz = _trunc(abs(actual), sz_decimals)
        if sz == 0:
            return None
        return OrderIntent(coin, actual < 0, sz, True, False)
    if not _is_zero(actual) and _sign(target) != _sign(actual):
        # lados opostos: primeiro fecha (mesmo abaixo do mínimo, é reduce-only);
        # o resto fica para a próxima sincronização
        close_sz = _trunc(abs(actual), sz_decimals)
        if close_sz > 0:
            return OrderIntent(coin, actual < 0, close_sz, True, False)
    increase = abs(target) > abs(actual)
    if abs(delta) * px < MIN_NOTIONAL:
        if not (increase and arredondar_min > 0 and px > 0
                and abs(delta) * px >= arredondar_min):
            return None
        sz = _ceil(MIN_NOTIONAL / (px * (1 - slip)), sz_decimals)
        passo = 10.0 ** -sz_decimals
        final = abs(actual) + sz
        if final * px > max_notional / (1 - slip) + passo * px + EPS:
            return None
        return OrderIntent(coin, delta > 0, sz, False, True)
    return OrderIntent(coin, delta > 0, abs(delta), not increase, increase)
